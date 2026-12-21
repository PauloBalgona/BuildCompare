from datetime import date, datetime, timezone
from decimal import Decimal

from app.extensions import db
from app.models.commerce import Delivery, DeliveryItem, Driver, Order, OrderItem
from app.models.user import AccountStatus, User, UserRole
from app.services.delivery_routing import DeliveryRoutingError


def _create_owner(email):
    owner = User(
        first_name="Delivery",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _create_order(owner_id, order_id, *, status="preparing", fulfillment="delivery"):
    order = Order(
        order_id=order_id,
        owner_id=owner_id,
        customer_name="Ana Ramos",
        amount=Decimal("1250.00"),
        order_status=status,
        fulfillment_method=fulfillment,
    )
    db.session.add(order)
    db.session.flush()
    return order


def _create_delivery(owner_id, order, *, driver=None, status="scheduled"):
    delivery = Delivery(
        owner_id=owner_id,
        order_id=order.order_id,
        customer_name=order.customer_name,
        contact_number="09123456789",
        delivery_address="12 Sampaguita St., Quezon City",
        delivery_date=date.today(),
        time_slot="9:00 AM - 12:00 PM",
        driver_id=driver.driver_id if driver else None,
        delivery_fee=Decimal("150.00"),
        total_amount=order.amount,
        status=status,
    )
    db.session.add(delivery)
    db.session.flush()
    return delivery


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def test_deliveries_page_filters_owner_data_and_links_actions(app, client):
    with app.app_context():
        owner = _create_owner("delivery-page-owner@example.com")
        other_owner = _create_owner("delivery-page-other@example.com")
        order = _create_order(owner.id, "ORD-DLV-1001")
        private_order = _create_order(other_owner.id, "PRIVATE-DLV-1")
        driver = Driver(
            owner_id=owner.id,
            driver_name="Marco Santos",
            phone_number="09123456789",
            vehicle_info="Motorcycle",
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        delivery = _create_delivery(owner.id, order, driver=driver)
        _create_delivery(other_owner.id, private_order)
        delivery_id = delivery.delivery_id
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/deliveries")
    scheduled_response = client.get("/owner/deliveries?status=scheduled")

    assert response.status_code == 200
    assert b'href="/owner/deliveries" class="owner-nav-item is-active"' in response.data
    assert b"Delivery schedule" in response.data
    assert b"ORD-DLV-1001" in response.data
    assert b"Marco Santos" in response.data
    assert b"PRIVATE-DLV-1" not in response.data
    assert b"View" in response.data
    assert b"Edit" in response.data
    assert f'href="/owner/deliveries/{delivery_id}/view"'.encode() in response.data
    assert scheduled_response.status_code == 200
    assert b"ORD-DLV-1001" in scheduled_response.data


def test_delivery_schedule_shows_ten_rows_per_page(app, client):
    with app.app_context():
        owner = _create_owner("delivery-pagination-owner@example.com")
        delivery_id = None
        for index in range(11):
            order = _create_order(owner.id, f"PAGE-DLV-{index:02d}")
            delivery = _create_delivery(owner.id, order)
            if index == 0:
                delivery_id = delivery.delivery_id
                db.session.add_all(
                    [
                        DeliveryItem(
                            delivery_id=delivery.delivery_id,
                            item_name=f"Delivery item {item_index:02d}",
                            quantity=1,
                            unit="piece",
                            line_total=Decimal("100.00"),
                        )
                        for item_index in range(11)
                    ]
                )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    preview_response = client.get("/owner/deliveries")
    all_response = client.get("/owner/deliveries?view=all")
    second_page_response = client.get("/owner/deliveries?view=all&page=2")
    item_first_page_response = client.get(
        f"/owner/deliveries/{delivery_id}/view"
    )
    item_second_page_response = client.get(
        f"/owner/deliveries/{delivery_id}/view?items_page=2"
    )

    assert preview_response.status_code == 200
    assert preview_response.data.count(b'class="owner-delivery-reference"') == 10
    assert all_response.status_code == 200
    assert all_response.data.count(b'class="owner-delivery-reference"') == 10
    assert b'href="/owner/deliveries?status=all&amp;view=all&amp;page=2"' in all_response.data
    assert second_page_response.status_code == 200
    assert second_page_response.data.count(b'class="owner-delivery-reference"') == 1
    assert item_first_page_response.status_code == 200
    assert item_first_page_response.data.count(b"<td><strong>Delivery item ") == 10
    assert b"Delivery item 10" not in item_first_page_response.data
    assert item_second_page_response.status_code == 200
    assert item_second_page_response.data.count(b"<td><strong>Delivery item ") == 1
    assert b"Delivery item 10" in item_second_page_response.data


def test_driver_availability_hides_unactivated_and_deactivated_accounts(app, client):
    with app.app_context():
        owner = _create_owner("delivery-active-filter-owner@example.com")
        inactive_user = User(
            first_name="Pending",
            last_name="Driver",
            email="pending-driver@example.com",
            role=UserRole.DELIVERY.value,
            account_status=AccountStatus.PENDING.value,
            owner_id=owner.id,
            is_active=False,
        )
        inactive_user.set_password("Password123!")
        db.session.add(inactive_user)
        db.session.flush()
        db.session.add(
            Driver(
                owner_id=owner.id,
                user_id=inactive_user.id,
                driver_name="Pending Driver",
                availability_status="available",
            )
        )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/deliveries")
    assert response.status_code == 200
    assert b"Pending Driver" not in response.data


def test_scheduling_delivery_copies_order_items_and_owner_driver(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    monkeypatch.setattr(
        "app.routes.owner.geocode_address",
        lambda address: (14.5995, 120.9842),
    )
    with app.app_context():
        owner = _create_owner("delivery-create-owner@example.com")
        order = _create_order(owner.id, "ORD-DLV-2001")
        db.session.add(
            OrderItem(
                order_id=order.order_id,
                product_name="Cement bag",
                quantity=4,
                unit="bag",
                unit_price=Decimal("250.00"),
                line_total=Decimal("1000.00"),
            )
        )
        driver = Driver(
            owner_id=owner.id,
            driver_name="Liza Cruz",
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        driver_id = driver.driver_id
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.post(
        "/owner/deliveries/new",
        data={
            "csrf_token": csrf_token_for(client),
            "order_id": "ORD-DLV-2001",
            "customer_name": "Ana Ramos",
            "contact_number": "09123456789",
            "delivery_address": "12 Sampaguita St., Quezon City",
            "delivery_date": date.today().isoformat(),
            "time_slot": "9:00 AM - 12:00 PM",
            "delivery_fee": "150.00",
            "driver_id": str(driver_id),
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"Delivery scheduled successfully." in response.data
    with app.app_context():
        delivery = db.session.scalar(
            db.select(Delivery).where(Delivery.order_id == "ORD-DLV-2001")
        )
        assert delivery is not None
        assert delivery.status == "scheduled"
        assert delivery.total_amount == Decimal("1250.00")
        assert delivery.delivery_fee == Decimal("150.00")
        assert delivery.delivery_latitude == 14.5995
        assert delivery.delivery_longitude == 120.9842
        assert len(delivery.items) == 1
        assert isinstance(delivery.items[0], DeliveryItem)
        assert delivery.items[0].item_name == "Cement bag"
        assert delivery.items[0].quantity == 4
        driver = db.session.get(Driver, driver_id)
        assert driver.availability_status == "available"


def test_delivery_form_rejects_pickup_orders_and_duplicate_active_deliveries(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("delivery-validation-owner@example.com")
        pickup_order = _create_order(
            owner.id,
            "ORD-DLV-PICKUP",
            fulfillment="pickup",
        )
        pickup_order_id = pickup_order.order_id
        active_order = _create_order(owner.id, "ORD-DLV-ACTIVE")
        _create_delivery(owner.id, active_order)
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    base_data = {
        "csrf_token": csrf_token_for(client),
        "customer_name": "Ana Ramos",
        "contact_number": "",
        "delivery_address": "12 Sampaguita St.",
        "delivery_date": date.today().isoformat(),
        "time_slot": "9:00 AM - 12:00 PM",
        "delivery_fee": "0.00",
        "driver_id": "",
    }
    pickup_response = client.post(
        "/owner/deliveries/new",
        data={**base_data, "order_id": pickup_order_id},
    )
    duplicate_response = client.post(
        "/owner/deliveries/new",
        data={**base_data, "order_id": "ORD-DLV-ACTIVE"},
    )

    assert pickup_response.status_code == 200
    assert b"Only delivery orders can be scheduled here." in pickup_response.data
    assert duplicate_response.status_code == 200
    assert b"This order already has an active delivery." in duplicate_response.data


def test_edit_and_view_delivery_are_owner_scoped_and_update_details(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    monkeypatch.setattr(
        "app.routes.owner.geocode_address",
        lambda address: (14.5764, 121.0851),
    )
    with app.app_context():
        owner = _create_owner("delivery-edit-owner@example.com")
        other_owner = _create_owner("delivery-edit-other@example.com")
        order = _create_order(owner.id, "ORD-DLV-3001")
        driver = Driver(
            owner_id=owner.id,
            driver_name="Assigned Delivery Driver",
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        delivery = _create_delivery(owner.id, order, driver=driver)
        delivery.accepted_at = datetime.now(timezone.utc)
        delivery.delivery_latitude = 14.5000
        delivery.delivery_longitude = 120.9000
        delivery_id = delivery.delivery_id
        driver_id = driver.driver_id
        other_id = other_owner.id
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    assert client.get(f"/owner/deliveries/{delivery_id}/view").status_code == 200
    assert client.get(f"/owner/deliveries/{delivery_id}/edit").status_code == 200
    edit_response = client.post(
        f"/owner/deliveries/{delivery_id}/edit",
        data={
            "csrf_token": csrf_token_for(client),
            "customer_name": "Ana Ramos",
            "contact_number": "09998887777",
            "delivery_address": "99 Updated Road, Pasig",
            "delivery_date": date.today().isoformat(),
            "time_slot": "1:00 PM - 3:00 PM",
            "delivery_fee": "200.00",
            "driver_id": str(driver_id),
        },
        follow_redirects=True,
    )

    assert edit_response.status_code == 200
    assert b"Delivery details updated." in edit_response.data
    assert b"driver must confirm the updated assignment again" in edit_response.data
    with app.app_context():
        delivery = db.session.get(Delivery, delivery_id)
        assert delivery.delivery_address == "99 Updated Road, Pasig"
        assert delivery.contact_number == "09998887777"
        assert delivery.time_slot == "1:00 PM - 3:00 PM"
        assert delivery.delivery_fee == Decimal("200.00")
        assert delivery.delivery_latitude == 14.5764
        assert delivery.delivery_longitude == 121.0851
        assert delivery.driver_id == driver_id
        assert delivery.accepted_at is None

    _login_as(client, other_id)
    assert client.get(f"/owner/deliveries/{delivery_id}/view").status_code == 404
    assert client.get(f"/owner/deliveries/{delivery_id}/edit").status_code == 404


def test_contact_only_delivery_edit_preserves_driver_acceptance(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("delivery-contact-owner@example.com")
        order = _create_order(owner.id, "ORD-DLV-CONTACT")
        driver = Driver(
            owner_id=owner.id,
            driver_name="Assigned Delivery Driver",
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        delivery = _create_delivery(owner.id, order, driver=driver)
        delivery.accepted_at = datetime.now(timezone.utc)
        delivery.delivery_latitude = 15.0
        delivery.delivery_longitude = 120.0
        delivery_id = delivery.delivery_id
        driver_id = driver.driver_id
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.post(
        f"/owner/deliveries/{delivery_id}/edit",
        data={
            "csrf_token": csrf_token_for(client),
            "customer_name": "Ana Ramos",
            "contact_number": "09998887777",
            "delivery_address": "12 Sampaguita St., Quezon City",
            "delivery_date": date.today().isoformat(),
            "time_slot": "9:00 AM - 12:00 PM",
            "delivery_fee": "150.00",
            "driver_id": str(driver_id),
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"Delivery details updated." in response.data
    assert b"driver must confirm the updated assignment again" not in response.data
    with app.app_context():
        delivery = db.session.get(Delivery, delivery_id)
        assert delivery.contact_number == "09998887777"
        assert delivery.accepted_at is not None


def test_scheduling_delivery_keeps_record_and_warns_when_address_cannot_be_geocoded(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    def fail_geocoding(address):
        raise DeliveryRoutingError("The delivery address could not be located.")

    monkeypatch.setattr("app.routes.owner.geocode_address", fail_geocoding)
    with app.app_context():
        owner = _create_owner("delivery-geocode-failure@example.com")
        _create_order(owner.id, "ORD-DLV-GEOCODE-FAIL")
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.post(
        "/owner/deliveries/new",
        data={
            "csrf_token": csrf_token_for(client),
            "order_id": "ORD-DLV-GEOCODE-FAIL",
            "customer_name": "Ana Ramos",
            "contact_number": "",
            "delivery_address": "12 Sampaguita St., Quezon City",
            "delivery_date": date.today().isoformat(),
            "time_slot": "9:00 AM - 12:00 PM",
            "delivery_fee": "0.00",
            "driver_id": "",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"Delivery scheduled, but its address could not be mapped." in response.data
    with app.app_context():
        delivery = db.session.scalar(
            db.select(Delivery).where(Delivery.order_id == "ORD-DLV-GEOCODE-FAIL")
        )
        assert delivery is not None
        assert delivery.delivery_address == "12 Sampaguita St., Quezon City"
        assert delivery.delivery_latitude is None
        assert delivery.delivery_longitude is None


def test_delivery_workflow_updates_order_and_driver_availability(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("delivery-status-owner@example.com")
        order = _create_order(owner.id, "ORD-DLV-4001")
        order.order_status = "ready_for_delivery"
        order.payment_method = "cash"
        order.payment_status = "paid"
        driver = Driver(
            owner_id=owner.id,
            driver_name="Nico Reyes",
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        delivery = _create_delivery(owner.id, order, driver=driver)
        delivery_id = delivery.delivery_id
        owner_id = owner.id
        driver_id = driver.driver_id
        db.session.commit()

    _login_as(client, owner_id)
    detail_response = client.get(f"/owner/deliveries/{delivery_id}/view")
    assert detail_response.status_code == 200
    assert b"The order is ready." in detail_response.data
    assert b"must also be marked" not in detail_response.data

    blocked_dispatch = client.post(
        f"/owner/deliveries/{delivery_id}/view",
        data={"csrf_token": csrf_token_for(client), "action": "dispatch"},
        follow_redirects=True,
    )
    assert blocked_dispatch.status_code == 200
    assert b"Wait for the assigned driver to confirm receipt" in (
        blocked_dispatch.data
    )
    with app.app_context():
        delivery = db.session.get(Delivery, delivery_id)
        assert delivery.status == "scheduled"
        delivery.accepted_at = datetime.now(timezone.utc)
        db.session.commit()

    dispatch_response = client.post(
        f"/owner/deliveries/{delivery_id}/view",
        data={"csrf_token": csrf_token_for(client), "action": "dispatch"},
        follow_redirects=True,
    )
    assert dispatch_response.status_code == 200
    assert b"Delivery is now out for delivery." in dispatch_response.data
    with app.app_context():
        delivery = db.session.get(Delivery, delivery_id)
        order = db.session.get(Order, "ORD-DLV-4001")
        driver = db.session.get(Driver, driver_id)
        assert delivery.status == "out_for_delivery"
        assert order.order_status == "out_for_delivery"
        assert driver.availability_status == "on_delivery"
        assert driver.current_assignment == order.order_id

    complete_response = client.post(
        f"/owner/deliveries/{delivery_id}/view",
        data={"csrf_token": csrf_token_for(client), "action": "complete"},
        follow_redirects=True,
    )
    assert complete_response.status_code == 200
    assert b"Delivery marked as delivered." in complete_response.data
    with app.app_context():
        delivery = db.session.get(Delivery, delivery_id)
        order = db.session.get(Order, "ORD-DLV-4001")
        driver = db.session.get(Driver, driver_id)
        assert delivery.status == "delivered"
        assert order.order_status == "delivered"
        assert driver.availability_status == "available"
        assert driver.current_assignment is None


def test_unpaid_cod_cannot_be_completed_from_owner_delivery_or_order_page(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("delivery-cod-owner@example.com")
        order = _create_order(
            owner.id,
            "ORD-DLV-COD-GUARD",
            status="out_for_delivery",
        )
        order.payment_method = "cod"
        order.payment_status = "awaiting_payment"
        delivery = _create_delivery(owner.id, order, status="out_for_delivery")
        delivery_id = delivery.delivery_id
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    delivery_response = client.post(
        f"/owner/deliveries/{delivery_id}/view",
        data={"csrf_token": csrf_token_for(client), "action": "complete"},
        follow_redirects=True,
    )
    assert delivery_response.status_code == 200
    assert b"Record the COD payment before completing this delivery." in delivery_response.data

    order_response = client.post(
        "/owner/orders/ORD-DLV-COD-GUARD/view",
        data={"csrf_token": csrf_token_for(client), "action": "advance"},
        follow_redirects=True,
    )
    assert order_response.status_code == 200
    assert (
        b"Continue this delivery from Delivery coordination"
        in order_response.data
    )
    with app.app_context():
        saved_delivery = db.session.get(Delivery, delivery_id)
        saved_order = db.session.get(Order, "ORD-DLV-COD-GUARD")
        assert saved_delivery.status == "out_for_delivery"
        assert saved_order.order_status == "out_for_delivery"


def test_unpaid_paymongo_order_cannot_be_dispatched_or_completed(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("delivery-paymongo-owner@example.com")
        order = _create_order(
            owner.id,
            "ORD-DLV-PAYMONGO-GUARD",
            status="ready_for_delivery",
        )
        order.payment_method = "paymongo"
        order.payment_status = "awaiting_payment"
        driver = Driver(
            owner_id=owner.id,
            driver_name="PayMongo Driver",
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        delivery = _create_delivery(owner.id, order, driver=driver)
        delivery.accepted_at = datetime.now(timezone.utc)
        delivery_id = delivery.delivery_id
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    dispatch_response = client.post(
        f"/owner/deliveries/{delivery_id}/view",
        data={"csrf_token": csrf_token_for(client), "action": "dispatch"},
        follow_redirects=True,
    )
    assert dispatch_response.status_code == 200
    assert b"Confirm the PayMongo payment before dispatching this delivery." in (
        dispatch_response.data
    )
    with app.app_context():
        delivery = db.session.get(Delivery, delivery_id)
        order = db.session.get(Order, "ORD-DLV-PAYMONGO-GUARD")
        assert delivery.status == "scheduled"
        assert order.order_status == "ready_for_delivery"
        delivery.status = "out_for_delivery"
        order.order_status = "out_for_delivery"
        db.session.commit()

    complete_response = client.post(
        f"/owner/deliveries/{delivery_id}/view",
        data={"csrf_token": csrf_token_for(client), "action": "complete"},
        follow_redirects=True,
    )
    assert complete_response.status_code == 200
    assert (
        b"Confirm the PayMongo payment before completing this delivery."
        in complete_response.data
    )
    with app.app_context():
        delivery = db.session.get(Delivery, delivery_id)
        order = db.session.get(Order, "ORD-DLV-PAYMONGO-GUARD")
        assert delivery.status == "out_for_delivery"
        assert order.order_status == "out_for_delivery"


def test_order_progression_leaves_delivery_status_to_driver_workflow(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("delivery-order-sync-owner@example.com")
        order = _create_order(
            owner.id,
            "ORD-DLV-5001",
            status="preparing",
        )
        driver = Driver(
            owner_id=owner.id,
            driver_name="Mia Torres",
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        delivery = _create_delivery(owner.id, order, driver=driver)
        delivery_id = delivery.delivery_id
        owner_id = owner.id
        driver_id = driver.driver_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.post(
        "/owner/orders/ORD-DLV-5001/view",
        data={"csrf_token": csrf_token_for(client), "action": "advance"},
    )

    assert response.status_code == 302
    response = client.get("/owner/orders/ORD-DLV-5001/view")
    assert response.status_code == 200
    assert b"Waiting for Mia Torres to confirm receipt." in response.data
    with app.app_context():
        assert db.session.get(Delivery, delivery_id).status == "scheduled"
        assert db.session.get(Order, "ORD-DLV-5001").order_status == "ready_for_delivery"
        driver = db.session.get(Driver, driver_id)
        assert driver.availability_status == "available"
        assert driver.current_assignment is None
