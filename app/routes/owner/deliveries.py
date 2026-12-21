from app.routes import owner as owner_routes
from app.routes.owner import (
    DELIVERY_PAGE_SIZE,
    DELIVERY_PREVIEW_SIZE,
    DELIVERY_STATUS_LABELS,
    AccountStatus,
    Decimal,
    Delivery,
    DeliveryItem,
    DeliveryRoutingError,
    Driver,
    InvalidOperation,
    Order,
    SQLAlchemyError,
    User,
    UserRole,
    _cancel_order_and_restore_stock,
    _owner_layout_context,
    _require_approved_store_staff,
    abort,
    and_,
    case,
    ceil,
    current_app,
    current_user,
    date,
    datetime,
    db,
    flash,
    fresh_driver_location,
    func,
    joinedload,
    login_required,
    or_,
    owner_bp,
    publish_delivery_status,
    redirect,
    render_template,
    request,
    selectinload,
    timezone,
    url_for,
)
from app.services.order_workflow import (
    notify_customer_order_status,
    transition_order_status,
)


def _delivery_form_values(delivery=None):
    if delivery is None:
        return {
            "order_id": "",
            "customer_name": "",
            "contact_number": "",
            "delivery_address": "",
            "delivery_date": date.today().isoformat(),
            "time_slot": "",
            "delivery_fee": "0.00",
            "driver_id": "",
        }
    return {
        "order_id": delivery.order_id,
        "customer_name": delivery.customer_name,
        "contact_number": delivery.contact_number or "",
        "delivery_address": delivery.delivery_address,
        "delivery_date": delivery.delivery_date.isoformat(),
        "time_slot": delivery.time_slot,
        "delivery_fee": str(delivery.delivery_fee),
        "driver_id": str(delivery.driver_id or ""),
    }


def _eligible_delivery_orders(owner_id):
    active_delivery_orders = db.select(Delivery.order_id).where(
        Delivery.owner_id == owner_id,
        Delivery.status != "cancelled",
    )
    return db.session.scalars(
        db.select(Order)
        .options(selectinload(Order.items))
        .where(
            Order.owner_id == owner_id,
            or_(
                Order.fulfillment_method == "delivery",
                Order.fulfillment_method.is_(None),
            ),
            Order.order_status.in_(
                (
                    "to_process",
                    "paid",
                    "processing",
                    "preparing",
                    "ready_for_delivery",
                )
            ),
            ~Order.order_id.in_(active_delivery_orders),
        )
        .order_by(Order.created_at.desc(), Order.order_id.desc())
    ).all()


def _render_delivery_form(
    owner_id,
    *,
    is_edit,
    form_values,
    delivery=None,
    errors=None,
):
    drivers_query = (
        db.select(Driver)
        .outerjoin(User, Driver.user_id == User.id)
        .where(
            Driver.owner_id == owner_id,
            or_(
                Driver.user_id.is_(None),
                and_(
                    User.role == UserRole.DELIVERY.value,
                    User.account_status == AccountStatus.APPROVED.value,
                    User.is_active.is_(True),
                ),
            ),
        )
    )
    if delivery and delivery.driver_id:
        drivers_query = drivers_query.where(
            or_(
                Driver.availability_status == "available",
                Driver.driver_id == delivery.driver_id,
            )
        )
    else:
        drivers_query = drivers_query.where(Driver.availability_status == "available")
    drivers = db.session.scalars(
        drivers_query.order_by(Driver.driver_name.asc())
    ).all()
    return render_template(
        "delivery/delivery_form.html",
        **_owner_layout_context(owner_id),
        is_edit=is_edit,
        delivery=delivery,
        form_values=form_values,
        form_errors=errors or [],
        available_orders=[] if is_edit else _eligible_delivery_orders(owner_id),
        available_drivers=drivers,
        order_total=delivery.order.amount if delivery else None,
    )


def _validate_delivery_form(owner_id, form, *, delivery=None):
    errors = []
    values = {
        "order_id": (delivery.order_id if delivery else form.get("order_id", "")).strip(),
        "customer_name": form.get("customer_name", "").strip(),
        "contact_number": form.get("contact_number", "").strip(),
        "delivery_address": form.get("delivery_address", "").strip(),
        "delivery_date": form.get("delivery_date", "").strip(),
        "time_slot": form.get("time_slot", "").strip(),
        "delivery_fee": form.get("delivery_fee", "").strip(),
        "driver_id": form.get("driver_id", "").strip(),
    }

    order = delivery.order if delivery else None
    if not delivery:
        if not values["order_id"]:
            errors.append("Choose an order to schedule for delivery.")
        else:
            order = db.session.scalar(
                db.select(Order)
                .options(selectinload(Order.items))
                .where(
                    Order.order_id == values["order_id"],
                    Order.owner_id == owner_id,
                )
            )
            if order is None:
                abort(404)
            if order.fulfillment_method not in (None, "delivery"):
                errors.append("Only delivery orders can be scheduled here.")
            if order.order_status not in {
                "to_process",
                "paid",
                "processing",
                "preparing",
                "ready_for_delivery",
            }:
                errors.append("This order is not eligible for delivery.")
            existing_delivery = db.session.scalar(
                db.select(Delivery.delivery_id).where(
                    Delivery.owner_id == owner_id,
                    Delivery.order_id == order.order_id,
                    Delivery.status != "cancelled",
                )
            )
            if existing_delivery:
                errors.append("This order already has an active delivery.")
            if not values["customer_name"]:
                values["customer_name"] = order.customer_name

    if not values["customer_name"] or len(values["customer_name"]) > 150:
        errors.append("Enter a customer name up to 150 characters.")
    if len(values["contact_number"]) > 50:
        errors.append("Contact number must be 50 characters or fewer.")
    if not values["delivery_address"] or len(values["delivery_address"]) > 1000:
        errors.append("Enter a delivery address up to 1,000 characters.")
    if not values["time_slot"] or len(values["time_slot"]) > 50:
        errors.append("Enter a delivery time slot up to 50 characters.")

    try:
        delivery_date = date.fromisoformat(values["delivery_date"])
    except ValueError:
        delivery_date = None
        errors.append("Choose a valid delivery date.")

    try:
        delivery_fee = Decimal(values["delivery_fee"])
        if (
            not delivery_fee.is_finite()
            or delivery_fee < 0
            or delivery_fee > Decimal("9999999999.99")
            or delivery_fee.quantize(Decimal("0.01")) != delivery_fee
        ):
            errors.append("Enter a valid delivery fee with up to two decimals.")
    except (InvalidOperation, ValueError):
        delivery_fee = Decimal("0.00")
        errors.append("Enter a valid delivery fee.")

    driver = None
    if values["driver_id"]:
        try:
            driver_id = int(values["driver_id"])
        except ValueError:
            driver_id = 0
        driver = db.session.scalar(
            db.select(Driver).where(
                Driver.driver_id == driver_id,
                Driver.owner_id == owner_id,
            )
        )
        if driver is None:
            errors.append("Choose an available driver from your team.")
        elif (
            driver.availability_status != "available"
            and (delivery is None or driver.driver_id != delivery.driver_id)
        ):
            errors.append("That driver is not currently available.")
    if (
        delivery
        and delivery.status == "out_for_delivery"
        and delivery.driver_id is not None
        and driver is None
    ):
        errors.append("An in-progress delivery must keep its assigned driver.")
    if (
        delivery
        and delivery.status == "out_for_delivery"
        and driver is not None
        and driver.driver_id != delivery.driver_id
    ):
        errors.append("An active delivery cannot be reassigned while it is on route.")

    return values, order, delivery_date, delivery_fee, driver, errors


def _refresh_delivery_driver(owner_id, driver_id):
    if driver_id is None:
        return
    driver = db.session.scalar(
        db.select(Driver).where(
            Driver.driver_id == driver_id,
            Driver.owner_id == owner_id,
        )
    )
    if driver is None:
        return
    active_delivery = db.session.scalar(
        db.select(Delivery)
        .where(
            Delivery.owner_id == owner_id,
            Delivery.driver_id == driver_id,
            Delivery.status == "out_for_delivery",
        )
        .order_by(Delivery.delivery_date.asc(), Delivery.delivery_id.asc())
        .limit(1)
    )
    if active_delivery:
        driver.availability_status = "on_delivery"
        driver.current_assignment = active_delivery.order_id
    elif driver.availability_status == "on_delivery":
        driver.availability_status = "available"
        driver.current_assignment = None
    if active_delivery is None:
        driver.location_updated_at = None


def _resolve_delivery_coordinates(delivery_address):
    try:
        latitude, longitude = owner_routes.geocode_address(delivery_address)
        return latitude, longitude, None
    except DeliveryRoutingError as exc:
        current_app.logger.warning(
            "Delivery address could not be geocoded | error=%s",
            exc,
        )
        return None, None, str(exc)


@owner_bp.get("/deliveries")
@login_required
def deliveries():
    owner_id = _require_approved_store_staff("delivery_coordinations")
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "all").strip().lower()
    valid_status_filters = {"all", *DELIVERY_STATUS_LABELS}
    if status_filter not in valid_status_filters:
        abort(400)

    show_all = request.args.get("view") == "all" or bool(search_term)
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    status_counts = {
        status: count
        for status, count in db.session.execute(
            db.select(Delivery.status, func.count(Delivery.delivery_id))
            .where(Delivery.owner_id == owner_id)
            .group_by(Delivery.status)
        )
    }
    status_counts = {
        status: status_counts.get(status, 0) for status in DELIVERY_STATUS_LABELS
    }
    status_counts["all"] = sum(status_counts.values())

    filtered_query = (
        db.select(Delivery.delivery_id)
        .outerjoin(Delivery.order)
        .outerjoin(Delivery.driver)
        .where(Delivery.owner_id == owner_id)
    )
    if status_filter != "all":
        filtered_query = filtered_query.where(Delivery.status == status_filter)
    if search_term:
        pattern = f"%{search_term}%"
        filtered_query = filtered_query.where(
            or_(
                Delivery.order_id.ilike(pattern),
                Delivery.customer_name.ilike(pattern),
                Delivery.delivery_address.ilike(pattern),
                Order.customer_name.ilike(pattern),
                Driver.driver_name.ilike(pattern),
            )
        )
    filtered_count = db.session.scalar(
        db.select(func.count()).select_from(filtered_query.subquery())
    ) or 0

    page_size = DELIVERY_PAGE_SIZE if show_all else DELIVERY_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    delivery_query = (
        db.select(Delivery)
        .options(
            joinedload(Delivery.order),
            joinedload(Delivery.driver),
            selectinload(Delivery.items),
        )
        .where(Delivery.owner_id == owner_id)
    )
    if status_filter != "all":
        delivery_query = delivery_query.where(Delivery.status == status_filter)
    if search_term:
        pattern = f"%{search_term}%"
        delivery_query = (
            delivery_query.outerjoin(Delivery.order)
            .outerjoin(Delivery.driver)
            .where(
                or_(
                    Delivery.order_id.ilike(pattern),
                    Delivery.customer_name.ilike(pattern),
                    Delivery.delivery_address.ilike(pattern),
                    Order.customer_name.ilike(pattern),
                    Driver.driver_name.ilike(pattern),
                )
            )
        )
    delivery_query = delivery_query.order_by(
        case(
            (Delivery.status == "scheduled", 0),
            (Delivery.status == "out_for_delivery", 1),
            (Delivery.status == "delivered", 2),
            else_=3,
        ),
        Delivery.delivery_date.asc(),
        Delivery.delivery_id.desc(),
    )
    if show_all:
        delivery_query = delivery_query.offset((page - 1) * page_size)
    delivery_rows = db.session.scalars(
        delivery_query.limit(page_size)
    ).unique().all()

    active_driver_filter = or_(
        Driver.user_id.is_(None),
        and_(
            User.role == UserRole.DELIVERY.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        ),
    )
    driver_counts = {
        status: count
        for status, count in db.session.execute(
            db.select(Driver.availability_status, func.count(Driver.driver_id))
            .outerjoin(User, Driver.user_id == User.id)
            .where(Driver.owner_id == owner_id)
            .where(active_driver_filter)
            .group_by(Driver.availability_status)
        )
    }
    driver_rows = db.session.scalars(
        db.select(Driver)
        .outerjoin(User, Driver.user_id == User.id)
        .where(Driver.owner_id == owner_id, active_driver_filter)
        .order_by(
            case(
                (Driver.availability_status == "available", 0),
                (Driver.availability_status == "on_delivery", 1),
                else_=2,
            ),
            Driver.driver_name.asc(),
        )
        .limit(6)
    ).all()

    return render_template(
        "delivery/deliveries.html",
        **_owner_layout_context(owner_id),
        search_term=search_term,
        status_filter=status_filter,
        status_tabs=[("all", "All deliveries")]
        + [(status, label) for status, label in DELIVERY_STATUS_LABELS.items()],
        status_labels=DELIVERY_STATUS_LABELS,
        status_counts=status_counts,
        delivery_rows=delivery_rows,
        filtered_count=filtered_count,
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=range(max(1, page - 2), min(total_pages, page + 2) + 1),
        driver_rows=driver_rows,
        driver_counts=driver_counts,
        available_driver_count=driver_counts.get("available", 0),
        unassigned_count=db.session.scalar(
            db.select(func.count(Delivery.delivery_id)).where(
                Delivery.owner_id == owner_id,
                Delivery.status == "scheduled",
                Delivery.driver_id.is_(None),
            )
        )
        or 0,
    )


@owner_bp.route("/deliveries/new", methods=["GET", "POST"])
@login_required
def delivery_create():
    owner_id = _require_approved_store_staff("delivery_coordinations")
    form_values = _delivery_form_values()
    if request.method == "POST":
        values, order, delivery_date, delivery_fee, driver, errors = (
            _validate_delivery_form(owner_id, request.form)
        )
        if errors:
            return _render_delivery_form(
                owner_id,
                is_edit=False,
                form_values=values,
                errors=errors,
            )
        if order is None or delivery_date is None:
            abort(400)

        latitude, longitude, geocoding_error = _resolve_delivery_coordinates(
            values["delivery_address"]
        )
        delivery = Delivery(
            owner_id=owner_id,
            order_id=order.order_id,
            customer_name=values["customer_name"],
            contact_number=values["contact_number"] or None,
            delivery_address=values["delivery_address"],
            delivery_latitude=latitude,
            delivery_longitude=longitude,
            delivery_date=delivery_date,
            time_slot=values["time_slot"],
            driver_id=driver.driver_id if driver else None,
            delivery_fee=delivery_fee,
            total_amount=order.amount,
            status=(
                "out_for_delivery"
                if order.order_status == "out_for_delivery"
                else "scheduled"
            ),
            items=[
                DeliveryItem(
                    product_id=item.product_id,
                    item_name=item.product_name,
                    quantity=item.quantity,
                    unit=item.unit,
                    line_total=item.line_total,
                )
                for item in order.items
            ],
        )
        db.session.add(delivery)
        db.session.flush()
        if delivery.status == "out_for_delivery" and driver:
            _refresh_delivery_driver(owner_id, driver.driver_id)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Delivery creation failed | owner_id=%s order_id=%s",
                owner_id,
                order.order_id,
            )
            raise
        flash(
            "Delivery scheduled successfully."
            if not geocoding_error
            else "Delivery scheduled, but its address could not be mapped. Verify the address before dispatch.",
            "warning" if geocoding_error else "success",
        )
        return redirect(
            url_for("owner.delivery_view", delivery_id=delivery.delivery_id)
        )

    selected_order_id = request.args.get("order_id", "").strip()
    if selected_order_id:
        form_values["order_id"] = selected_order_id
        selected_order = next(
            (
                order
                for order in _eligible_delivery_orders(owner_id)
                if order.order_id == selected_order_id
            ),
            None,
        )
        if selected_order:
            form_values["customer_name"] = selected_order.customer_name
    return _render_delivery_form(
        owner_id,
        is_edit=False,
        form_values=form_values,
    )


@owner_bp.route("/deliveries/<int:delivery_id>/edit", methods=["GET", "POST"])
@login_required
def delivery_edit(delivery_id):
    owner_id = _require_approved_store_staff("delivery_coordinations")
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

    if request.method == "POST":
        values, _, delivery_date, delivery_fee, driver, errors = (
            _validate_delivery_form(owner_id, request.form, delivery=delivery)
        )
        if errors:
            return _render_delivery_form(
                owner_id,
                is_edit=True,
                delivery=delivery,
                form_values=values,
                errors=errors,
            )
        if delivery_date is None:
            abort(400)

        previous_driver_id = delivery.driver_id
        address_changed = delivery.delivery_address != values["delivery_address"]
        driver_confirmation_reset = (
            delivery.status == "scheduled"
            and delivery.accepted_at is not None
            and (
                previous_driver_id != (driver.driver_id if driver else None)
                or address_changed
                or delivery.delivery_date != delivery_date
                or delivery.time_slot != values["time_slot"]
            )
        )
        delivery.customer_name = values["customer_name"]
        delivery.contact_number = values["contact_number"] or None
        delivery.delivery_address = values["delivery_address"]
        if (
            address_changed
            or delivery.delivery_latitude is None
            or delivery.delivery_longitude is None
        ):
            latitude, longitude, geocoding_error = _resolve_delivery_coordinates(
                values["delivery_address"]
            )
            delivery.delivery_latitude = latitude
            delivery.delivery_longitude = longitude
        else:
            geocoding_error = None
        delivery.delivery_date = delivery_date
        delivery.time_slot = values["time_slot"]
        delivery.delivery_fee = delivery_fee
        delivery.driver_id = driver.driver_id if driver else None
        if driver_confirmation_reset:
            delivery.accepted_at = None
        if delivery.status == "out_for_delivery":
            _refresh_delivery_driver(owner_id, previous_driver_id)
            _refresh_delivery_driver(owner_id, delivery.driver_id)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Delivery update failed | owner_id=%s delivery_id=%s",
                owner_id,
                delivery_id,
            )
            raise
        if geocoding_error:
            flash(
                "Delivery updated, but its address could not be mapped. Verify the address before dispatch.",
                "warning",
            )
        elif driver_confirmation_reset:
            flash(
                "Delivery details updated. The driver must confirm the updated assignment again before dispatch.",
                "success",
            )
        else:
            flash("Delivery details updated.", "success")
        return redirect(
            url_for("owner.delivery_view", delivery_id=delivery.delivery_id)
        )

    return _render_delivery_form(
        owner_id,
        is_edit=True,
        delivery=delivery,
        form_values=_delivery_form_values(delivery),
    )


@owner_bp.route("/deliveries/<int:delivery_id>/view", methods=["GET", "POST"])
@login_required
def delivery_view(delivery_id):
    owner_id = _require_approved_store_staff("delivery_coordinations")
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(
            joinedload(Delivery.order),
            joinedload(Delivery.driver),
        )
        .where(
            Delivery.delivery_id == delivery_id,
            Delivery.owner_id == owner_id,
        )
    )
    if delivery is None:
        abort(404)

    if request.method == "POST":
        action = request.form.get("action", "")
        success_message = ""
        if action == "dispatch":
            if delivery.status != "scheduled":
                flash("Only scheduled deliveries can be dispatched.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if delivery.order.order_status != "ready_for_delivery":
                flash("The order must be ready for delivery before it can be dispatched.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if delivery.accepted_at is None:
                flash(
                    "Wait for the assigned driver to confirm receipt before dispatching.",
                    "warning",
                )
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if (
                delivery.order.payment_method == "paymongo"
                and delivery.order.payment_status != "paid"
            ):
                flash(
                    "Confirm the PayMongo payment before dispatching this delivery.",
                    "warning",
                )
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if delivery.driver_id is None:
                flash("Assign an available driver before dispatching.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            delivery.status = "out_for_delivery"
            transition_order_status(
                delivery.order,
                "out_for_delivery",
                actor_id=current_user.id,
            )
            dispatch_time = datetime.now(timezone.utc)
            delivery.accepted_at = delivery.accepted_at or dispatch_time
            delivery.started_at = dispatch_time
            _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = "Delivery is now out for delivery."
        elif action == "complete":
            if delivery.status != "out_for_delivery":
                flash("Only active deliveries can be marked delivered.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if (
                delivery.order.payment_method in {"cod", "paymongo"}
                and delivery.order.payment_status != "paid"
            ):
                flash(
                    (
                        "Record the COD payment before completing this delivery."
                        if delivery.order.payment_method == "cod"
                        else "Confirm the PayMongo payment before completing this delivery."
                    ),
                    "warning",
                )
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            delivery.status = "delivered"
            transition_order_status(
                delivery.order,
                "delivered",
                actor_id=current_user.id,
            )
            delivery.delivered_at = datetime.now(timezone.utc)
            _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = "Delivery marked as delivered."
        elif action == "cancel":
            if (
                delivery.status != "scheduled"
                or delivery.order.order_status not in {"to_process", "preparing"}
            ):
                flash("Only scheduled deliveries for open orders can be cancelled.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if not _cancel_order_and_restore_stock(delivery.order):
                flash(
                    "This order could not be safely cancelled. A PayMongo payment may still be active, or the order may already have changed.",
                    "warning",
                )
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            delivery.status = "cancelled"
            _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = "Delivery and its order have been cancelled."
        else:
            abort(400)

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Delivery status update failed | owner_id=%s delivery_id=%s action=%s",
                owner_id,
                delivery_id,
                action,
            )
            raise
        publish_delivery_status(
            customer_id=delivery.order.customer_id,
            delivery_id=delivery.delivery_id,
            status=delivery.status,
            accepted=delivery.accepted_at is not None,
            updated_at=datetime.now(timezone.utc),
        )
        if action in {"dispatch", "complete", "cancel"}:
            notify_customer_order_status(delivery.order)
        flash(success_message, "success")
        return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))

    item_count = db.session.scalar(
        db.select(func.count(DeliveryItem.delivery_item_id)).where(
            DeliveryItem.delivery_id == delivery.delivery_id
        )
    ) or 0
    requested_items_page = max(
        1,
        request.args.get("items_page", 1, type=int) or 1,
    )
    items_total_pages = max(1, ceil(item_count / DELIVERY_PAGE_SIZE))
    items_page = min(requested_items_page, items_total_pages)
    delivery_items = db.session.scalars(
        db.select(DeliveryItem)
        .options(joinedload(DeliveryItem.product))
        .where(DeliveryItem.delivery_id == delivery.delivery_id)
        .order_by(DeliveryItem.delivery_item_id)
        .limit(DELIVERY_PAGE_SIZE)
        .offset((items_page - 1) * DELIVERY_PAGE_SIZE)
    ).unique().all()

    return render_template(
        "delivery/delivery_view.html",
        **_owner_layout_context(owner_id),
        delivery=delivery,
        delivery_items=delivery_items,
        item_count=item_count,
        items_page=items_page,
        items_total_pages=items_total_pages,
        items_page_numbers=range(
            max(1, items_page - 2),
            min(items_total_pages, items_page + 2) + 1,
        ),
        driver_location_fresh=fresh_driver_location(delivery.driver),
        status_label=DELIVERY_STATUS_LABELS.get(delivery.status, "Unknown"),
        can_dispatch=(
            delivery.status == "scheduled"
            and delivery.order.order_status == "ready_for_delivery"
            and delivery.driver_id is not None
            and delivery.accepted_at is not None
        ),
        can_cancel=(
            delivery.status == "scheduled"
            and delivery.order.order_status in {"to_process", "preparing"}
        ),
        delivery_monitor_url=url_for(
            "delivery.monitor_route_plan",
            delivery_id=delivery.delivery_id,
        ),
        mapbox_public_token=current_app.config.get("MAPBOX_PUBLIC_TOKEN", ""),
    )
