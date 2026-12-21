from datetime import datetime, timedelta, timezone
from math import ceil, isfinite

from flask import Blueprint, abort, current_app, jsonify, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import func, or_
from sqlalchemy.orm import joinedload

from app.extensions import db
from app.models.delivery import Delivery, Driver
from app.models.orders import Order
from app.models.payments import Payment
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.realtime import publish_delivery_location
from app.services.delivery_routing import (
    DeliveryRoutingError,
    calculate_route,
    geocode_address,
    optimize_stops,
)
from app.services.delivery_tracking import (
    MAX_LOCATION_ACCURACY_METERS,
    fresh_driver_location,
    valid_coordinate,
)
from app.utils.team_permissions import team_permissions_for

delivery_bp = Blueprint("delivery", __name__, url_prefix="/delivery")
REPORT_TIMEZONE = timezone(timedelta(hours=8))
DELIVERY_PAGE_SIZE = 10
DELIVERY_STATUS_LABELS = {
    "scheduled": "Scheduled",
    "out_for_delivery": "Out for delivery",
    "delivered": "Delivered",
    "cancelled": "Cancelled",
}


def _fresh_driver_origin(driver, now=None):
    if not fresh_driver_location(driver, now):
        return None
    return driver.current_latitude, driver.current_longitude


def _driver_location_payload(driver):
    origin = _fresh_driver_origin(driver)
    if origin is None:
        return None
    return {
        "latitude": origin[0],
        "longitude": origin[1],
        "updated_at": driver.location_updated_at.isoformat(),
    }


def _route_origin_from_request():
    latitude = request.args.get("latitude")
    longitude = request.args.get("longitude")
    if latitude is None and longitude is None:
        return None
    if latitude is None or longitude is None:
        abort(400, description="Both current GPS coordinates are required.")
    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except ValueError:
        abort(400, description="Current GPS coordinates are invalid.")
    if not valid_coordinate(latitude, longitude):
        abort(400, description="Current GPS coordinates are invalid.")
    return latitude, longitude


def _assigned_delivery_filters(owner_id, driver_id, search_term="", statuses=None):
    filters = [
        Delivery.owner_id == owner_id,
        Delivery.driver_id == driver_id,
    ]
    if statuses:
        filters.append(Delivery.status.in_(statuses))
    if search_term:
        escaped = (
            search_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        filters.append(
            or_(
                Delivery.order_id.ilike(pattern, escape="\\"),
                Delivery.customer_name.ilike(pattern, escape="\\"),
                Delivery.delivery_address.ilike(pattern, escape="\\"),
            )
        )
    return filters


def _assigned_deliveries(owner_id, driver_id, search_term=""):
    filters = _assigned_delivery_filters(owner_id, driver_id, search_term)
    return db.session.scalars(
        db.select(Delivery)
        .options(joinedload(Delivery.order), joinedload(Delivery.items))
        .where(*filters)
        .order_by(Delivery.delivery_date.asc(), Delivery.delivery_id.asc())
    ).unique().all()


def _assigned_delivery_page(
    owner_id,
    driver_id,
    *,
    search_term="",
    statuses=None,
    requested_page=1,
    newest_first=False,
):
    filters = _assigned_delivery_filters(
        owner_id,
        driver_id,
        search_term,
        statuses,
    )
    total_count = db.session.scalar(
        db.select(func.count(Delivery.delivery_id)).where(*filters)
    ) or 0
    total_pages = max(1, ceil(total_count / DELIVERY_PAGE_SIZE))
    page = min(max(1, requested_page), total_pages)
    ordering = (
        (Delivery.delivery_date.desc(), Delivery.delivery_id.desc())
        if newest_first
        else (Delivery.delivery_date.asc(), Delivery.delivery_id.asc())
    )
    deliveries = db.session.scalars(
        db.select(Delivery)
        .options(joinedload(Delivery.order), joinedload(Delivery.items))
        .where(*filters)
        .order_by(*ordering)
        .limit(DELIVERY_PAGE_SIZE)
        .offset((page - 1) * DELIVERY_PAGE_SIZE)
    ).unique().all()
    return deliveries, page, total_pages, total_count


def _delivery_context():
    if (
        not current_user.is_authenticated
        or current_user.role != UserRole.DELIVERY.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or current_user.owner_id is None
    ):
        abort(403)

    owner = db.session.scalar(
        db.select(User).where(
            User.id == current_user.owner_id,
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        )
    )
    driver = db.session.scalar(
        db.select(Driver).where(
            Driver.user_id == current_user.id,
            Driver.owner_id == current_user.owner_id,
        )
    )
    if owner is None or driver is None:
        abort(403)

    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner.id)
    )
    return owner, driver, store


def _route_stops(deliveries):
    stops = []
    for delivery in deliveries:
        latitude = delivery.delivery_latitude
        longitude = delivery.delivery_longitude
        if not valid_coordinate(latitude, longitude):
            latitude, longitude = geocode_address(delivery.delivery_address)
            delivery.delivery_latitude = latitude
            delivery.delivery_longitude = longitude
        stops.append(
            {
                "delivery_id": delivery.delivery_id,
                "order_id": delivery.order_id,
                "customer_name": delivery.customer_name,
                "address": delivery.delivery_address,
                "latitude": latitude,
                "longitude": longitude,
            }
        )
    db.session.commit()
    return stops


def _route_plan(owner, driver, store, deliveries, origin=None):
    if not deliveries:
        raise DeliveryRoutingError("No active deliveries are available.")
    if origin is None:
        origin = _fresh_driver_origin(driver)
        if origin is None and store and valid_coordinate(
            store.latitude,
            store.longitude,
        ):
            origin = (store.latitude, store.longitude)
        elif origin is None:
            origin = geocode_address(
                f"{store.store_name}, {store.city_municipality}, {store.province}"
                if store
                else owner.store_name or owner.store_location
            )
    stops = _route_stops(deliveries)
    ordered_stops = optimize_stops(origin, stops)
    route = calculate_route(
        origin,
        ordered_stops,
        access_token=current_app.config.get("MAPBOX_ACCESS_TOKEN"),
    )
    return {
        "origin": {"latitude": origin[0], "longitude": origin[1]},
        "stops": ordered_stops,
        "route": route,
    }


@delivery_bp.get("/dashboard")
@login_required
def dashboard():
    owner, driver, store = _delivery_context()
    permissions = team_permissions_for(current_user)
    assigned_deliveries = (
        _assigned_deliveries(owner.id, driver.driver_id)
        if permissions.get("assigned_deliveries", False)
        else []
    )

    today = datetime.now(REPORT_TIMEZONE).date()
    active_deliveries = [
        delivery
        for delivery in assigned_deliveries
        if delivery.status in {"scheduled", "out_for_delivery"}
    ]
    today_deliveries = [
        delivery
        for delivery in assigned_deliveries
        if delivery.delivery_date == today and delivery.status != "cancelled"
    ]
    history_deliveries = [
        delivery
        for delivery in assigned_deliveries
        if delivery.status in {"delivered", "cancelled"}
    ][-5:]
    history_deliveries.reverse()
    live_delivery = next(
        (
            delivery
            for delivery in active_deliveries
            if delivery.status == "out_for_delivery"
        ),
        None,
    )
    next_delivery = live_delivery or next(
        (
            delivery
            for delivery in active_deliveries
            if delivery.delivery_date >= today
        ),
        None,
    )

    scheduled_count = sum(
        delivery.status == "scheduled" for delivery in active_deliveries
    )
    out_for_delivery_count = sum(
        delivery.status == "out_for_delivery" for delivery in active_deliveries
    )
    completed_today = sum(
        delivery.status == "delivered" and delivery.delivery_date == today
        for delivery in assigned_deliveries
    )
    completed_this_week = sum(
        delivery.status == "delivered"
        and today - timedelta(days=6) <= delivery.delivery_date <= today
        for delivery in assigned_deliveries
    )
    progress = (
        round((completed_today / len(today_deliveries)) * 100)
        if today_deliveries
        else 0
    )

    notifications = []
    if next_delivery:
        notifications.append(
            {
                "icon": "truck",
                "title": (
                    "Delivery in progress"
                    if next_delivery.status == "out_for_delivery"
                    else "Next delivery"
                ),
                "message": (
                    f"{next_delivery.order_id} is on the road. "
                    "Continue from Active route."
                    if next_delivery.status == "out_for_delivery"
                    else f"{next_delivery.order_id} is scheduled for "
                    f"{next_delivery.time_slot}."
                ),
            }
        )
    if out_for_delivery_count and next_delivery and next_delivery.status == "out_for_delivery":
        if out_for_delivery_count > 1:
            notifications.append(
                {
                    "icon": "route",
                    "title": "Other active deliveries",
                    "message": (
                        f"{out_for_delivery_count - 1} other assignment"
                        f"{'' if out_for_delivery_count == 2 else 's'} on the road."
                    ),
                }
            )
    elif out_for_delivery_count:
        notifications.append(
            {
                "icon": "route",
                "title": "Delivery in progress",
                "message": f"{out_for_delivery_count} assignment"
                f"{'' if out_for_delivery_count == 1 else 's'} on the road.",
            }
        )
    if completed_this_week:
        notifications.append(
            {
                "icon": "circle-check",
                "title": "Weekly progress",
                "message": f"{completed_this_week} delivery"
                f"{'' if completed_this_week == 1 else 's'} completed this week.",
            }
        )

    return render_template(
        "delivery/dashboard.html",
        store=store,
        owner=owner,
        permissions=permissions,
        active_deliveries=active_deliveries,
        today_deliveries=today_deliveries,
        next_delivery=next_delivery,
        live_delivery=live_delivery,
        driver=driver,
        notifications=notifications,
        status_labels=DELIVERY_STATUS_LABELS,
        active_count=len(active_deliveries),
        scheduled_count=scheduled_count,
        out_for_delivery_count=out_for_delivery_count,
        completed_today=completed_today,
        completed_this_week=completed_this_week,
        progress=progress,
        dashboard_date=datetime.now(REPORT_TIMEZONE).strftime("%A, %d %B %Y"),
        dashboard_date_iso=today.isoformat(),
        current_year=datetime.now(timezone.utc).year,
        mapbox_public_token=current_app.config.get("MAPBOX_PUBLIC_TOKEN", ""),
    )


@delivery_bp.get("/deliveries")
@login_required
def assigned_deliveries():
    owner, driver, store = _delivery_context()
    permissions = team_permissions_for(current_user)
    if not permissions.get("assigned_deliveries", False):
        abort(403)
    search_term = request.args.get("q", "").strip()[:100]
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    pending, page, total_pages, total_count = _assigned_delivery_page(
        owner.id,
        driver.driver_id,
        search_term=search_term,
        statuses=("scheduled",),
        requested_page=requested_page,
    )
    today = datetime.now(REPORT_TIMEZONE).date()
    return render_template(
        "delivery/assigned_deliveries.html",
        store=store,
        owner=owner,
        permissions=permissions,
        deliveries=pending,
        search_term=search_term,
        page=page,
        total_pages=total_pages,
        total_count=total_count,
        page_start=(page - 1) * DELIVERY_PAGE_SIZE + 1 if total_count else 0,
        page_end=min(page * DELIVERY_PAGE_SIZE, total_count),
        page_numbers=range(
            max(1, page - 2),
            min(total_pages, page + 2) + 1,
        ),
        today=today,
        status_labels=DELIVERY_STATUS_LABELS,
        current_year=datetime.now(timezone.utc).year,
        mapbox_public_token=current_app.config.get("MAPBOX_PUBLIC_TOKEN", ""),
    )


@delivery_bp.get("/route")
@login_required
def active_route():
    owner, driver, store = _delivery_context()
    permissions = team_permissions_for(current_user)
    if not permissions.get("assigned_deliveries", False):
        abort(403)
    deliveries = _assigned_deliveries(owner.id, driver.driver_id)
    active_deliveries = [
        delivery
        for delivery in deliveries
        if delivery.status == "out_for_delivery"
    ]
    active_delivery = active_deliveries[0] if active_deliveries else None
    active_deliveries = [active_delivery] if active_delivery else []
    cod_expected_amount = None
    if (
        active_delivery is not None
        and active_delivery.order.payment_method == "cod"
        and active_delivery.order.payment_status != "paid"
    ):
        amount_paid = db.session.scalar(
            db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.owner_id == owner.id,
                Payment.order_id == active_delivery.order.order_id,
                Payment.status.in_(("paid", "partial")),
            )
        ) or 0
        cod_expected_amount = max(
            active_delivery.order.amount - amount_paid,
            0,
        )
    return render_template(
        "delivery/active_route.html",
        store=store,
        owner=owner,
        permissions=permissions,
        delivery=active_delivery,
        cod_expected_amount=cod_expected_amount,
        route_deliveries=active_deliveries,
        driver=driver,
        driver_location_fresh=_fresh_driver_origin(driver) is not None,
        status_labels=DELIVERY_STATUS_LABELS,
        current_year=datetime.now(timezone.utc).year,
        mapbox_public_token=current_app.config.get("MAPBOX_PUBLIC_TOKEN", ""),
    )


@delivery_bp.get("/route-plan")
@login_required
def route_plan():
    owner, driver, store = _delivery_context()
    permissions = team_permissions_for(current_user)
    if not permissions.get("assigned_deliveries"):
        abort(403)
    active_deliveries = [
        delivery
        for delivery in _assigned_deliveries(owner.id, driver.driver_id)
        if delivery.status == "out_for_delivery"
    ]
    active_delivery = active_deliveries[0] if active_deliveries else None
    deliveries = [active_delivery] if active_delivery else []
    try:
        plan = _route_plan(
            owner,
            driver,
            store,
            deliveries,
            origin=_route_origin_from_request(),
        )
    except DeliveryRoutingError as exc:
        return jsonify({"error": str(exc)}), 502
    return jsonify(plan)


@delivery_bp.get("/customer-route/<string:order_id>")
@login_required
def customer_route(order_id):
    if current_user.role != UserRole.CUSTOMER.value:
        abort(403)
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(joinedload(Delivery.order), joinedload(Delivery.driver))
        .where(
            Delivery.order_id == order_id,
            Delivery.order.has(Order.customer_id == current_user.id),
        )
    )
    if delivery is None:
        abort(404)
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == delivery.owner_id)
    )
    owner = db.session.get(User, delivery.owner_id)
    if owner is None:
        abort(404)
    try:
        current_origin = _fresh_driver_origin(delivery.driver)
        if current_origin is None:
            current_origin = (
                (store.latitude, store.longitude)
                if store
                and valid_coordinate(store.latitude, store.longitude)
                else geocode_address(
                    f"{store.store_name}, {store.city_municipality}, {store.province}"
                    if store
                    else owner.store_name or owner.store_location
                )
            )
        plan = _route_plan(
            owner,
            delivery.driver,
            store,
            [delivery],
            origin=current_origin,
        )
    except DeliveryRoutingError as exc:
        return jsonify({"error": str(exc)}), 502
    plan["driver_location"] = _driver_location_payload(delivery.driver)
    return jsonify(plan)


@delivery_bp.get("/monitor/<int:delivery_id>/route-plan")
@login_required
def monitor_route_plan(delivery_id):
    if current_user.role == UserRole.OWNER.value:
        owner_id = current_user.id
    elif current_user.role == UserRole.STAFF.value:
        owner_id = current_user.owner_id
        if not team_permissions_for(current_user).get("delivery_coordinations"):
            abort(403)
    else:
        abort(403)
    if owner_id is None:
        abort(403)
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(joinedload(Delivery.order), joinedload(Delivery.driver))
        .where(
            Delivery.delivery_id == delivery_id,
            Delivery.owner_id == owner_id,
        )
    )
    if delivery is None:
        abort(404)
    owner = db.session.get(User, owner_id)
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    if owner is None:
        abort(404)
    try:
        current_origin = _fresh_driver_origin(delivery.driver)
        if current_origin is None:
            current_origin = (
                (store.latitude, store.longitude)
                if store
                and valid_coordinate(store.latitude, store.longitude)
                else geocode_address(
                    f"{store.store_name}, {store.city_municipality}, {store.province}"
                    if store
                    else owner.store_name or owner.store_location
                )
            )
        plan = _route_plan(
            owner,
            delivery.driver,
            store,
            [delivery],
            origin=current_origin,
        )
    except DeliveryRoutingError as exc:
        return jsonify({"error": str(exc)}), 502
    plan["driver_location"] = _driver_location_payload(delivery.driver)
    return jsonify(plan)


@delivery_bp.get("/history")
@login_required
def history():
    owner, driver, store = _delivery_context()
    permissions = team_permissions_for(current_user)
    if not permissions.get("assigned_deliveries", False):
        abort(403)
    search_term = request.args.get("q", "").strip()[:100]
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    history_deliveries, page, total_pages, total_count = _assigned_delivery_page(
        owner.id,
        driver.driver_id,
        search_term=search_term,
        statuses=("delivered", "cancelled"),
        requested_page=requested_page,
        newest_first=True,
    )
    return render_template(
        "delivery/history.html",
        store=store,
        owner=owner,
        permissions=permissions,
        deliveries=history_deliveries,
        search_term=search_term,
        page=page,
        total_pages=total_pages,
        total_count=total_count,
        page_start=(page - 1) * DELIVERY_PAGE_SIZE + 1 if total_count else 0,
        page_end=min(page * DELIVERY_PAGE_SIZE, total_count),
        page_numbers=range(
            max(1, page - 2),
            min(total_pages, page + 2) + 1,
        ),
        status_labels=DELIVERY_STATUS_LABELS,
        current_year=datetime.now(timezone.utc).year,
    )


@delivery_bp.get("/notifications")
@login_required
def notifications():
    owner, driver, store = _delivery_context()
    permissions = team_permissions_for(current_user)
    deliveries = (
        _assigned_deliveries(owner.id, driver.driver_id)
        if permissions.get("assigned_deliveries", False)
        else []
    )
    today = datetime.now(REPORT_TIMEZONE).date()
    notifications = []
    for delivery in deliveries:
        if delivery.status == "scheduled":
            notifications.append(
                {
                    "icon": "package-check",
                    "title": "New delivery assignment",
                    "message": f"{delivery.order_id} for {delivery.customer_name} is ready for acceptance.",
                    "date": delivery.delivery_date,
                    "status": "New",
                }
            )
        elif delivery.status == "out_for_delivery":
            notifications.append(
                {
                    "icon": "route",
                    "title": "Delivery in progress",
                    "message": f"{delivery.order_id} is currently on the route.",
                    "date": delivery.delivery_date,
                    "status": "Live",
                }
            )
        elif delivery.status == "delivered":
            notifications.append(
                {
                    "icon": "circle-check",
                    "title": "Delivery completed",
                    "message": f"{delivery.order_id} was delivered to {delivery.customer_name}.",
                    "date": delivery.delivered_at.date() if delivery.delivered_at else delivery.delivery_date,
                    "status": "Completed",
                }
            )
    notifications.sort(key=lambda item: item["date"], reverse=True)
    total_count = len(notifications)
    total_pages = max(1, ceil(total_count / DELIVERY_PAGE_SIZE))
    page = min(
        max(1, request.args.get("page", 1, type=int) or 1),
        total_pages,
    )
    start_index = (page - 1) * DELIVERY_PAGE_SIZE
    notifications = notifications[start_index : start_index + DELIVERY_PAGE_SIZE]
    return render_template(
        "delivery/notifications.html",
        store=store,
        owner=owner,
        permissions=permissions,
        notifications=notifications,
        page=page,
        total_pages=total_pages,
        total_count=total_count,
        page_start=(page - 1) * DELIVERY_PAGE_SIZE + 1 if total_count else 0,
        page_end=min(page * DELIVERY_PAGE_SIZE, total_count),
        page_numbers=range(
            max(1, page - 2),
            min(total_pages, page + 2) + 1,
        ),
        today=today,
        current_year=datetime.now(timezone.utc).year,
    )


@delivery_bp.post("/location")
@login_required
def update_location():
    _, driver, _ = _delivery_context()
    permissions = team_permissions_for(current_user)
    if not permissions.get("assigned_deliveries") or not permissions.get(
        "delivery_status"
    ):
        abort(403)

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A JSON location payload is required."}), 400

    try:
        delivery_id = int(payload.get("delivery_id"))
        latitude = float(payload.get("latitude"))
        longitude = float(payload.get("longitude"))
        accuracy = float(payload.get("accuracy", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Location coordinates are invalid."}), 400

    if (
        not isfinite(latitude)
        or not isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
        or not isfinite(accuracy)
        or not 0 <= accuracy <= MAX_LOCATION_ACCURACY_METERS
    ):
        return jsonify(
            {
                "error": (
                    "Location coordinates are invalid or GPS accuracy is too low."
                )
            }
        ), 400

    delivery = db.session.scalar(
        db.select(Delivery)
        .options(joinedload(Delivery.order))
        .where(
            Delivery.delivery_id == delivery_id,
            Delivery.owner_id == current_user.owner_id,
            Delivery.driver_id == driver.driver_id,
            Delivery.status == "out_for_delivery",
        )
    )
    if delivery is None:
        return jsonify({"error": "This delivery is not currently in progress."}), 409

    now = datetime.now(timezone.utc)
    driver.current_latitude = latitude
    driver.current_longitude = longitude
    driver.location_updated_at = now
    db.session.commit()
    publish_delivery_location(
        owner_id=current_user.owner_id,
        customer_id=delivery.order.customer_id,
        delivery_id=delivery_id,
        latitude=latitude,
        longitude=longitude,
        accuracy=accuracy,
        status=delivery.status,
        updated_at=now,
    )

    return jsonify(
        {
            "status": "updated",
            "latitude": latitude,
            "longitude": longitude,
            "accuracy": accuracy,
            "updated_at": now.isoformat(),
        }
    )
