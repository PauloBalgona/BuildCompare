from datetime import datetime, timedelta, timezone
from decimal import Decimal
from importlib import import_module
from io import BytesIO

import pytest
from PIL import Image

from app.extensions import db
from app.models.commerce import Delivery, DeliveryItem, Driver, Order
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.routes.delivery import REPORT_TIMEZONE
from app.services.delivery_routing import (
    DeliveryRoutingError,
    calculate_route,
    optimize_stops,
)
from app.services.delivery_tracking import fresh_driver_location


def _proof_upload():
    stream = BytesIO()
    Image.new("RGB", (4, 4), color="blue").save(stream, format="PNG")
    stream.seek(0)
    return stream, "delivery-proof.png"


def _create_user(email, role, owner_id=None):
    user = User(
        first_name="Dana",
        last_name="Driver",
        email=email,
        role=role,
        account_status=AccountStatus.APPROVED.value,
        owner_id=owner_id,
    )
    user.set_password("Password123!")
    db.session.add(user)
    db.session.flush()
    return user


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = f"{user_id}:0"
        session["_fresh"] = True
        session["_auth_version"] = 0


def test_delivery_dashboard_uses_dedicated_layout_and_real_assignments(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("delivery-dashboard-owner@example.com", UserRole.OWNER.value)
        owner.store_name = "Juan Hardware"
        owner.store_location = "San Fernando, Pampanga"
        driver_user = _create_user(
            "delivery-dashboard-driver@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        db.session.add(
            StoreDetails(
                owner_id=owner.id,
                store_name="Juan Hardware",
                business_type="Hardware & Construction Supply",
                street_address="123 Main Street",
                city_municipality="San Fernando",
                province="Pampanga",
                phone_number="09170000000",
                email_address="store@example.com",
            )
        )
        driver = Driver(
            owner_id=owner.id,
            user_id=driver_user.id,
            driver_name=driver_user.full_name,
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()

        order = Order(
            order_id="DELIVERY-DASH-01",
            owner_id=owner.id,
            customer_name="Carlo Reyes",
            amount=Decimal("1250.00"),
            payment_method="cod",
            payment_status="awaiting_payment",
            order_status="preparing",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.flush()
        history_order = Order(
            order_id="DELIVERY-DASH-02",
            owner_id=owner.id,
            customer_name="Mina Santos",
            amount=Decimal("900.00"),
            payment_method="cash",
            payment_status="paid",
            order_status="delivered",
            fulfillment_method="delivery",
        )
        db.session.add(history_order)
        db.session.flush()
        db.session.add(
            Delivery(
                owner_id=owner.id,
                order_id=order.order_id,
                customer_name=order.customer_name,
                delivery_address="12 Sampaguita Street",
                delivery_date=datetime.now(REPORT_TIMEZONE).date(),
                time_slot="9:00 AM - 12:00 PM",
                driver_id=driver.driver_id,
                total_amount=order.amount,
                status="scheduled",
            )
        )
        db.session.add(
            Delivery(
                owner_id=owner.id,
                order_id=history_order.order_id,
                customer_name=history_order.customer_name,
                delivery_address="18 Rose Street",
                delivery_date=datetime.now(REPORT_TIMEZONE).date()
                - timedelta(days=1),
                time_slot="1:00 PM - 3:00 PM",
                driver_id=driver.driver_id,
                total_amount=Decimal("900.00"),
                status="delivered",
            )
        )
        db.session.commit()
        driver_user_id = driver_user.id

    login_response = client.post(
        "/auth/login",
        data={
            "email": "delivery-dashboard-driver@example.com",
            "password": "Password123!",
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )
    assert login_response.status_code == 302
    assert login_response.headers["Location"].endswith("/delivery/dashboard")

    response = client.get("/delivery/dashboard")

    assert response.status_code == 200
    assert b"Delivery portal" in response.data
    assert b"DELIVERY-DASH-01" in response.data
    assert b"Daily summary" in response.data
    assert b"deliveries" in response.data
    assert b"Delivery history" in response.data
    assert b"deliverybase.css" in response.data
    assert b"dashboard.css" in response.data


def test_empty_assignment_tracker_does_not_show_completed_steps(app, client):
    with app.app_context():
        owner = _create_user("empty-assignment-owner@example.com", UserRole.OWNER.value)
        driver_user = _create_user(
            "empty-assignment-driver@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        db.session.add(
            Driver(
                owner_id=owner.id,
                user_id=driver_user.id,
                driver_name=driver_user.full_name,
                availability_status="available",
            )
        )
        db.session.commit()
        driver_user_id = driver_user.id

    _login_as(client, driver_user_id)
    response = client.get("/delivery/deliveries")

    assert response.status_code == 200
    assert b"No deliveries waiting" in response.data
    assert (
        b'<li class="is-complete"><span><i data-lucide="clipboard-check">'
        not in response.data
    )
    assert (
        b'<li class="is-complete"><span><i data-lucide="package-check">'
        not in response.data
    )


def test_dashboard_prioritizes_active_route_without_completion_shortcut(
    app,
    client,
):
    with app.app_context():
        owner = _create_user("active-dashboard-owner@example.com", UserRole.OWNER.value)
        owner.store_name = "Route Hardware"
        driver_user = _create_user(
            "active-dashboard-driver@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        driver = Driver(
            owner_id=owner.id,
            user_id=driver_user.id,
            driver_name=driver_user.full_name,
            availability_status="on_delivery",
        )
        db.session.add(driver)
        db.session.flush()
        active_order = Order(
            order_id="DASH-ACTIVE-01",
            owner_id=owner.id,
            customer_name="Active Customer",
            amount=Decimal("1250.00"),
            payment_method="cash",
            payment_status="paid",
            order_status="out_for_delivery",
            fulfillment_method="delivery",
        )
        scheduled_order = Order(
            order_id="DASH-SCHEDULED-02",
            owner_id=owner.id,
            customer_name="Scheduled Customer",
            amount=Decimal("900.00"),
            payment_method="cash",
            payment_status="paid",
            order_status="preparing",
            fulfillment_method="delivery",
        )
        db.session.add_all([active_order, scheduled_order])
        db.session.flush()
        db.session.add_all(
            [
                Delivery(
                    owner_id=owner.id,
                    order_id=active_order.order_id,
                    customer_name=active_order.customer_name,
                    delivery_address="12 Current Route Street",
                    delivery_date=datetime.now(REPORT_TIMEZONE).date()
                    - timedelta(days=1),
                    time_slot="9:00 AM - 12:00 PM",
                    driver_id=driver.driver_id,
                    total_amount=active_order.amount,
                    status="out_for_delivery",
                ),
                Delivery(
                    owner_id=owner.id,
                    order_id=scheduled_order.order_id,
                    customer_name=scheduled_order.customer_name,
                    delivery_address="22 Next Route Street",
                    delivery_date=datetime.now(REPORT_TIMEZONE).date(),
                    time_slot="1:00 PM - 3:00 PM",
                    driver_id=driver.driver_id,
                    total_amount=scheduled_order.amount,
                    status="scheduled",
                ),
            ]
        )
        db.session.commit()
        driver_user_id = driver_user.id

    _login_as(client, driver_user_id)
    response = client.get("/delivery/dashboard")

    assert response.status_code == 200
    assert b"Delivery in progress" in response.data
    assert b"DASH-ACTIVE-01" in response.data
    assert b"Continue navigation" in response.data
    assert b"DASH-SCHEDULED-02" not in response.data
    assert b"Mark delivered" not in response.data
    assert b'action="complete"' not in response.data


def test_delivery_location_requires_active_assigned_delivery(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_user("gps-owner@example.com", UserRole.OWNER.value)
        customer = _create_user("gps-customer@example.com", UserRole.CUSTOMER.value)
        driver_user = _create_user(
            "gps-driver@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        driver = Driver(
            owner_id=owner.id,
            user_id=driver_user.id,
            driver_name=driver_user.full_name,
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        order = Order(
            order_id="GPS-DELIVERY-01",
            owner_id=owner.id,
            customer_id=customer.id,
            customer_name="GPS Customer",
            amount=Decimal("500.00"),
            payment_method="cash",
            payment_status="paid",
            order_status="out_for_delivery",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.flush()
        delivery = Delivery(
            owner_id=owner.id,
            order_id=order.order_id,
            customer_name=order.customer_name,
            delivery_address="22 GPS Street",
            delivery_date=datetime.now(REPORT_TIMEZONE).date(),
            time_slot="9:00 AM - 12:00 PM",
            driver_id=driver.driver_id,
            total_amount=order.amount,
            status="out_for_delivery",
        )
        db.session.add(delivery)
        next_order = Order(
            order_id="GPS-DELIVERY-02",
            owner_id=owner.id,
            customer_name="Next GPS Customer",
            amount=Decimal("650.00"),
            payment_method="cash",
            payment_status="paid",
            order_status="out_for_delivery",
            fulfillment_method="delivery",
        )
        db.session.add(next_order)
        db.session.flush()
        db.session.add(
            Delivery(
                owner_id=owner.id,
                order_id=next_order.order_id,
                customer_name=next_order.customer_name,
                delivery_address="23 GPS Street",
                delivery_date=datetime.now(REPORT_TIMEZONE).date(),
                time_slot="9:00 AM - 12:00 PM",
                driver_id=driver.driver_id,
                total_amount=next_order.amount,
                status="out_for_delivery",
            )
        )
        db.session.commit()
        driver_user_id = driver_user.id
        customer_id = customer.id
        delivery_id = delivery.delivery_id

    location_events = []
    delivery_routes = import_module("app.routes.delivery")
    monkeypatch.setattr(
        delivery_routes,
        "publish_delivery_location",
        lambda **payload: location_events.append(payload),
    )
    _login_as(client, driver_user_id)
    response = client.post(
        "/delivery/location",
        json={
            "delivery_id": delivery_id,
            "latitude": 15.0289,
            "longitude": 120.6895,
            "accuracy": 12,
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "updated"
    with app.app_context():
        saved_driver = db.session.scalar(
            db.select(Driver).where(Driver.user_id == driver_user_id)
        )
        assert saved_driver.current_latitude == 15.0289
        assert saved_driver.current_longitude == 120.6895
        assert saved_driver.location_updated_at is not None
    assert location_events[0]["delivery_id"] == delivery_id
    assert location_events[0]["customer_id"] == customer_id
    assert location_events[0]["latitude"] == 15.0289
    assert location_events[0]["status"] == "out_for_delivery"

    invalid_response = client.post(
        "/delivery/location",
        json={
            "delivery_id": delivery_id,
            "latitude": 91,
            "longitude": 120,
            "accuracy": 12,
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )
    assert invalid_response.status_code == 400
    poor_accuracy_response = client.post(
        "/delivery/location",
        json={
            "delivery_id": delivery_id,
            "latitude": 15.0289,
            "longitude": 120.6895,
            "accuracy": 151,
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )
    assert poor_accuracy_response.status_code == 400

    route_origins = []
    route_delivery_ids = []

    def fake_route_plan(owner, driver, store, deliveries, origin=None):
        route_origins.append(origin)
        route_delivery_ids.append([item.delivery_id for item in deliveries])
        return {
            "origin": {"latitude": origin[0], "longitude": origin[1]},
        }

    monkeypatch.setattr(
        delivery_routes,
        "_route_plan",
        fake_route_plan,
    )
    route_response = client.get(
        "/delivery/route-plan?latitude=15.0312&longitude=120.6811"
    )
    assert route_response.status_code == 200
    assert route_origins == [(15.0312, 120.6811)]
    assert route_delivery_ids == [[delivery_id]]
    assert client.get("/delivery/route-plan?latitude=15.0312").status_code == 400


def test_delivery_pages_follow_receive_start_and_complete_process(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("process-owner@example.com", UserRole.OWNER.value)
        driver_user = _create_user(
            "process-driver@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        driver = Driver(
            owner_id=owner.id,
            user_id=driver_user.id,
            driver_name=driver_user.full_name,
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        order = Order(
            order_id="PROCESS-DELIVERY-01",
            owner_id=owner.id,
            customer_name="Process Customer",
            amount=Decimal("2400.00"),
            payment_method="paymongo",
            payment_status="awaiting_payment",
            order_status="ready_for_delivery",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.flush()
        delivery = Delivery(
            owner_id=owner.id,
            order_id=order.order_id,
            customer_name=order.customer_name,
            delivery_address="45 Route Street",
            delivery_date=datetime.now(REPORT_TIMEZONE).date(),
            time_slot="9:00 AM - 12:00 PM",
            driver_id=driver.driver_id,
            total_amount=order.amount,
            status="scheduled",
        )
        db.session.add(delivery)
        db.session.flush()
        db.session.add(
            DeliveryItem(
                delivery_id=delivery.delivery_id,
                item_name="Cement",
                quantity=10,
                unit="bags",
                line_total=Decimal("2400.00"),
            )
        )
        db.session.commit()
        driver_user_id = driver_user.id
        delivery_id = delivery.delivery_id
        delivery_item_id = delivery.items[0].delivery_item_id

    _login_as(client, driver_user_id)
    assigned_response = client.get("/delivery/deliveries")
    assert assigned_response.status_code == 200
    assert b"Confirm the products you received" in assigned_response.data
    assert b"Cement" in assigned_response.data

    csrf_token = csrf_token_for(client)
    early_start_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "start", "csrf_token": csrf_token},
    )
    assert early_start_response.status_code == 302
    accept_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "accept", "csrf_token": csrf_token},
    )
    assert accept_response.status_code == 302
    assert accept_response.headers["Location"].endswith("/delivery/deliveries")

    ready_assigned_response = client.get("/delivery/deliveries")
    assert ready_assigned_response.status_code == 200
    assert b"Ready to start" in ready_assigned_response.data
    assert b"Start route" in ready_assigned_response.data
    assert b"Waiting for store readiness" not in ready_assigned_response.data
    workspace_response = client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b"Start delivery" in workspace_response.data
    assert b"Waiting for the store to prepare this order." not in workspace_response.data

    start_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "start", "csrf_token": csrf_token},
    )
    assert start_response.status_code == 302
    with app.app_context():
        assert db.session.get(Delivery, delivery_id).status == "scheduled"
        assert (
            db.session.get(Order, "PROCESS-DELIVERY-01").order_status
            == "ready_for_delivery"
        )
        db.session.get(Order, "PROCESS-DELIVERY-01").payment_status = "paid"
        db.session.commit()

    start_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "start", "csrf_token": csrf_token},
    )
    assert start_response.status_code == 302
    assert start_response.headers["Location"].endswith("/delivery/route")

    route_response = client.get("/delivery/route")
    assert route_response.status_code == 200
    assert b"Live route" in route_response.data
    assert b"Complete delivery" in route_response.data
    assert b"/static/vendor/leaflet/leaflet.js?v=1.9.4" in route_response.data
    assert b"/static/js/common/openstreetmap_tiles.js" in route_response.data

    with app.app_context():
        db.session.get(Order, "PROCESS-DELIVERY-01").payment_status = "awaiting_payment"
        db.session.commit()

    blocked_complete_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "complete", "csrf_token": csrf_token},
    )
    assert blocked_complete_response.status_code == 302
    assert blocked_complete_response.headers["Location"].endswith(
        "/delivery/deliveries"
    )
    with app.app_context():
        assert db.session.get(Delivery, delivery_id).status == "out_for_delivery"
        db.session.get(Order, "PROCESS-DELIVERY-01").payment_status = "paid"
        db.session.commit()

    complete_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={
            "action": "complete",
            "csrf_token": csrf_token,
            "receiver_name": "Process Customer",
            f"delivered_quantity_{delivery_item_id}": "10",
            "proof_of_delivery": _proof_upload(),
        },
        content_type="multipart/form-data",
    )
    assert complete_response.status_code == 302
    assert complete_response.headers["Location"].endswith("/delivery/history")

    history_response = client.get("/delivery/history")
    assert history_response.status_code == 200
    assert b"PROCESS-DELIVERY-01" in history_response.data

    with app.app_context():
        saved_delivery = db.session.get(Delivery, delivery_id)
        assert saved_delivery.accepted_at is not None
        assert saved_delivery.started_at is not None
        assert saved_delivery.delivered_at is not None
        assert saved_delivery.receiver_name == "Process Customer"
        assert saved_delivery.proof_of_delivery_key
        assert saved_delivery.items[0].delivered_quantity == 10


def test_customer_dashboard_keeps_delivery_tracking_out_of_materials(
    app,
    client,
    monkeypatch,
):
    with app.app_context():
        owner = _create_user("customer-track-owner@example.com", UserRole.OWNER.value)
        owner.store_name = "Track Hardware"
        owner.store_location = "San Fernando, Pampanga"
        db.session.add(
            StoreDetails(
                owner_id=owner.id,
                store_name="Track Hardware",
                business_type="Hardware & Construction Supply",
                street_address="123 Main Street",
                city_municipality="San Fernando",
                province="Pampanga",
                phone_number="09170000000",
                email_address="track-store@example.com",
                latitude=15.0289,
                longitude=120.6895,
            )
        )
        customer = _create_user(
            "customer-track@example.com",
            UserRole.CUSTOMER.value,
        )
        driver = Driver(
            owner_id=owner.id,
            user_id=None,
            driver_name="Track Driver",
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        order = Order(
            order_id="CUSTOMER-TRACK-01",
            owner_id=owner.id,
            customer_id=customer.id,
            customer_name=customer.full_name,
            amount=Decimal("1800.00"),
            payment_method="cash",
            payment_status="paid",
            order_status="out_for_delivery",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.flush()
        db.session.add(
            Delivery(
                owner_id=owner.id,
                order_id=order.order_id,
                customer_name=customer.full_name,
                delivery_address="21 Customer Street",
                delivery_date=datetime.now(REPORT_TIMEZONE).date(),
                time_slot="1:00 PM - 3:00 PM",
                driver_id=driver.driver_id,
                total_amount=order.amount,
                status="out_for_delivery",
            )
        )
        db.session.commit()
        customer_id = customer.id

    _login_as(client, customer_id)
    response = client.get("/customer/dashboard")

    assert response.status_code == 200
    assert b"Your deliveries" not in response.data
    assert b"Loading live route" not in response.data

    deliveries_response = client.get("/customer/deliveries")
    assert deliveries_response.status_code == 200
    assert b"CUSTOMER-TRACK-01" in deliveries_response.data
    assert b"Track order" in deliveries_response.data

    plan = {
        "origin": {"latitude": 15.0289, "longitude": 120.6895},
        "stops": [
            {
                "delivery_id": 1,
                "order_id": "CUSTOMER-TRACK-01",
                "customer_name": customer.full_name,
                "address": "21 Customer Street",
                "latitude": 15.0342,
                "longitude": 120.6851,
            }
        ],
        "route": {
            "geometry": [[15.0289, 120.6895], [15.0342, 120.6851]],
            "distance_meters": 1300,
            "duration_seconds": 120,
            "instructions": [],
        },
    }
    delivery_routes = import_module("app.routes.delivery")
    monkeypatch.setattr(delivery_routes, "_route_plan", lambda *args, **kwargs: plan)
    route_response = client.get("/delivery/customer-route/CUSTOMER-TRACK-01")
    assert route_response.status_code == 200
    assert route_response.get_json()["route"]["distance_meters"] == 1300


def test_owner_and_staff_can_monitor_assigned_delivery_route(
    app,
    client,
    monkeypatch,
):
    with app.app_context():
        owner = _create_user("monitor-owner@example.com", UserRole.OWNER.value)
        owner.store_name = "Monitor Hardware"
        owner.store_location = "San Fernando, Pampanga"
        staff = _create_user(
            "monitor-staff@example.com",
            UserRole.STAFF.value,
            owner.id,
        )
        staff.team_permissions = {"delivery_coordinations": True}
        driver = Driver(
            owner_id=owner.id,
            user_id=None,
            driver_name="Monitor Driver",
            availability_status="on_delivery",
            current_latitude=15.0289,
            current_longitude=120.6895,
            location_updated_at=datetime.now(timezone.utc),
        )
        db.session.add(driver)
        db.session.flush()
        order = Order(
            order_id="MONITOR-DELIVERY-01",
            owner_id=owner.id,
            customer_name="Monitor Customer",
            amount=Decimal("1500.00"),
            payment_method="cash",
            payment_status="paid",
            order_status="out_for_delivery",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.flush()
        delivery = Delivery(
            owner_id=owner.id,
            order_id=order.order_id,
            customer_name=order.customer_name,
            delivery_address="30 Monitor Street",
            delivery_latitude=15.0342,
            delivery_longitude=120.6851,
            delivery_date=datetime.now(REPORT_TIMEZONE).date(),
            time_slot="9:00 AM - 12:00 PM",
            driver_id=driver.driver_id,
            total_amount=order.amount,
            status="out_for_delivery",
        )
        db.session.add(delivery)
        db.session.commit()
        owner_id = owner.id
        staff_id = staff.id
        delivery_id = delivery.delivery_id

    plan = {
        "origin": {"latitude": 15.0289, "longitude": 120.6895},
        "stops": [
            {
                "delivery_id": delivery_id,
                "order_id": "MONITOR-DELIVERY-01",
                "customer_name": "Monitor Customer",
                "address": "30 Monitor Street",
                "latitude": 15.0342,
                "longitude": 120.6851,
            }
        ],
        "route": {
            "geometry": [[15.0289, 120.6895], [15.0342, 120.6851]],
            "distance_meters": 1300,
            "duration_seconds": 120,
            "instructions": [],
        },
    }
    delivery_routes = import_module("app.routes.delivery")
    monkeypatch.setattr(delivery_routes, "_route_plan", lambda *args, **kwargs: plan)

    _login_as(client, owner_id)
    owner_response = client.get(
        f"/delivery/monitor/{delivery_id}/route-plan"
    )
    assert owner_response.status_code == 200
    assert owner_response.get_json()["driver_location"]["latitude"] == 15.0289

    staff_client = app.test_client()
    _login_as(staff_client, staff_id)
    staff_response = staff_client.get(
        f"/delivery/monitor/{delivery_id}/route-plan"
    )
    assert staff_response.status_code == 200

    customer = app.test_client()
    with app.app_context():
        customer_id = _create_user(
            "monitor-customer@example.com",
            UserRole.CUSTOMER.value,
        )
    _login_as(customer, customer_id)
    unauthorized_response = customer.get(
        f"/delivery/monitor/{delivery_id}/route-plan"
    )
    assert unauthorized_response.status_code in {302, 403}


def test_driver_delivery_lists_are_paginated_by_ten(app, client):
    with app.app_context():
        owner = _create_user("delivery-pages-owner@example.com", UserRole.OWNER.value)
        driver_user = _create_user(
            "delivery-pages-driver@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        driver = Driver(
            owner_id=owner.id,
            user_id=driver_user.id,
            driver_name=driver_user.full_name,
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()

        for index in range(11):
            for status, suffix, order_status in (
                ("scheduled", "S", "preparing"),
                ("delivered", "H", "delivered"),
            ):
                order_id = f"PAGE-{suffix}-{index:02d}"
                order = Order(
                    order_id=order_id,
                    owner_id=owner.id,
                    customer_name=f"Customer {suffix} {index}",
                    amount=Decimal("100.00"),
                    payment_method="cash",
                    payment_status="paid",
                    order_status=order_status,
                    fulfillment_method="delivery",
                )
                db.session.add(order)
                db.session.flush()
                db.session.add(
                    Delivery(
                        owner_id=owner.id,
                        order_id=order_id,
                        customer_name=order.customer_name,
                        delivery_address="1 Delivery Street",
                        delivery_date=datetime.now(REPORT_TIMEZONE).date(),
                        time_slot="9:00 AM - 12:00 PM",
                        driver_id=driver.driver_id,
                        total_amount=order.amount,
                        status=status,
                    )
                )
        db.session.commit()
        driver_user_id = driver_user.id

    _login_as(client, driver_user_id)
    assignments_first_page = client.get("/delivery/deliveries")
    assignments_second_page = client.get("/delivery/deliveries?page=2")
    history_first_page = client.get("/delivery/history")
    history_second_page = client.get("/delivery/history?page=2")
    notifications_second_page = client.get("/delivery/notifications?page=2")
    workspace_second_page = client.get("/owner/team/workspace?page=2")

    assert assignments_first_page.status_code == 200
    assert assignments_first_page.data.count(b'class="delivery-assignment-card"') == 10
    assert b"11 active" in assignments_first_page.data
    assert b'href="/delivery/deliveries?page=2"' in assignments_first_page.data
    assert assignments_second_page.status_code == 200
    assert assignments_second_page.data.count(b'class="delivery-assignment-card"') == 1

    assert history_first_page.status_code == 200
    assert history_first_page.data.count(b'<article>') == 10
    assert b"11 records" in history_first_page.data
    assert history_second_page.status_code == 200
    assert history_second_page.data.count(b'<article>') == 1

    assert notifications_second_page.status_code == 200
    assert notifications_second_page.data.count(b'<article>') == 10
    assert b"22 updates" in notifications_second_page.data

    assert workspace_second_page.status_code == 200
    assert workspace_second_page.data.count(b'class="owner-team-delivery-copy"') == 1


def test_route_optimizer_orders_stops_nearest_to_origin():
    origin = (15.0, 120.0)
    stops = [
        {"delivery_id": 1, "latitude": 15.9, "longitude": 120.9},
        {"delivery_id": 2, "latitude": 15.1, "longitude": 120.1},
        {"delivery_id": 3, "latitude": 15.5, "longitude": 120.5},
    ]

    optimized = optimize_stops(origin, stops)

    assert [stop["delivery_id"] for stop in optimized] == [2, 3, 1]


def test_mapbox_route_uses_server_token(monkeypatch):
    captured = {}

    def fake_request_json(url, params, timeout=None):
        captured["url"] = url
        captured["params"] = params
        captured["timeout"] = timeout
        return {
            "code": "Ok",
            "routes": [
                {
                    "distance": 1300,
                    "duration": 120,
                    "geometry": {
                        "coordinates": [[120.6895, 15.0289], [120.6851, 15.0342]],
                    },
                    "legs": [],
                }
            ],
        }

    delivery_routing = import_module("app.services.delivery_routing")
    monkeypatch.setattr(delivery_routing, "_request_json", fake_request_json)
    route = calculate_route(
        (15.0289, 120.6895),
        [{"latitude": 15.0342, "longitude": 120.6851}],
        access_token="server-only-token",
    )

    assert captured["url"].startswith(
        "https://api.mapbox.com/directions/v5/mapbox/driving/"
    )
    assert captured["params"]["access_token"] == "server-only-token"
    assert route["provider"] == "mapbox"
    assert captured["timeout"] == 8


def test_route_falls_back_when_mapbox_is_unavailable(monkeypatch):
    requests = []

    def fake_request_json(url, params, timeout=None):
        requests.append((url, params, timeout))
        if "api.mapbox.com" in url:
            raise DeliveryRoutingError("Routing service returned HTTP 422.")
        if "router.project-osrm.org" in url:
            raise DeliveryRoutingError("Routing service is unavailable.")
        return {
            "code": "Ok",
            "routes": [
                {
                    "distance": 1300,
                    "duration": 120,
                    "geometry": {
                        "coordinates": [[120.6895, 15.0289], [120.6851, 15.0342]],
                    },
                    "legs": [],
                }
            ],
        }

    delivery_routing = import_module("app.services.delivery_routing")
    monkeypatch.setattr(delivery_routing, "_request_json", fake_request_json)
    route = calculate_route(
        (15.0289, 120.6895),
        [{"latitude": 15.0342, "longitude": 120.6851}],
        access_token="server-only-token",
    )

    assert route["provider"] == "openstreetmap"
    assert len(requests) == 3
    assert requests[0][1]["access_token"] == "server-only-token"
    assert "access_token" not in requests[1][1]


def test_route_reports_clear_error_when_all_providers_fail(monkeypatch):
    def fail_request(*args, **kwargs):
        raise DeliveryRoutingError("Routing service is unavailable.")

    delivery_routing = import_module("app.services.delivery_routing")
    monkeypatch.setattr(
        delivery_routing,
        "_request_json",
        fail_request,
    )

    with pytest.raises(DeliveryRoutingError, match="GPS tracking continues"):
        calculate_route(
            (15.0289, 120.6895),
            [{"latitude": 15.0342, "longitude": 120.6851}],
        )


def test_route_instructions_use_valid_arrival_text_and_route_offsets(monkeypatch):
    delivery_routing = import_module("app.services.delivery_routing")
    monkeypatch.setattr(
        delivery_routing,
        "_request_json",
        lambda *args, **kwargs: {
            "code": "Ok",
            "routes": [
                {
                    "distance": 400,
                    "duration": 80,
                    "geometry": {
                        "coordinates": [
                            [120.6895, 15.0289],
                            [120.6851, 15.0342],
                        ]
                    },
                    "legs": [
                        {
                            "steps": [
                                {
                                    "name": "Sampaguita Street",
                                    "distance": 100,
                                    "duration": 20,
                                    "maneuver": {
                                        "type": "depart",
                                        "modifier": "right",
                                    },
                                },
                                {
                                    "name": "Sampaguita Street",
                                    "distance": 300,
                                    "duration": 60,
                                    "maneuver": {
                                        "type": "arrive",
                                        "modifier": "left",
                                    },
                                },
                            ]
                        }
                    ],
                }
            ],
        },
    )

    route = calculate_route(
        (15.0289, 120.6895),
        [{"latitude": 15.0342, "longitude": 120.6851}],
    )

    assert [item["instruction"] for item in route["instructions"]] == [
        "Start the route onto Sampaguita Street",
        "Arrive at your destination",
    ]
    assert [item["distance_from_start"] for item in route["instructions"]] == [
        0,
        100,
    ]


def test_driver_gps_location_expires_when_stale_or_future_dated():
    now = datetime.now(timezone.utc)
    driver = Driver(
        current_latitude=15.0289,
        current_longitude=120.6895,
        location_updated_at=now - timedelta(minutes=1),
    )

    assert fresh_driver_location(driver, now)

    driver.location_updated_at = now - timedelta(minutes=3)
    assert not fresh_driver_location(driver, now)
    driver.location_updated_at = now + timedelta(seconds=1)
    assert not fresh_driver_location(driver, now)
