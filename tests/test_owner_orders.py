from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.extensions import db
from app.models.commerce import Delivery, Order, OrderItem
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email):
    owner = User(
        first_name="Orders",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _create_order(owner_id, order_id, customer, status, fulfillment, created_at=None):
    order = Order(
        order_id=order_id,
        owner_id=owner_id,
        customer_name=customer,
        amount=Decimal("1250.00"),
        order_status=status,
        fulfillment_method=fulfillment,
        created_at=created_at or datetime.now(timezone.utc),
    )
    db.session.add(order)
    db.session.flush()
    return order


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def test_orders_page_shows_owner_orders_and_status_counts(app, client):
    with app.app_context():
        owner = _create_owner("orders-page-owner@example.com")
        other_owner = _create_owner("other-orders-page-owner@example.com")
        created_at = datetime.now(timezone.utc)
        _create_order(owner.id, "ORD-1001", "Mia Ramos", "to_process", "delivery", created_at)
        _create_order(
            owner.id,
            "ORD-1002",
            "Sofia Garcia",
            "preparing",
            "pickup",
            created_at - timedelta(minutes=1),
        )
        _create_order(
            owner.id,
            "ORD-1003",
            "Mark Torres",
            "out_for_delivery",
            "delivery",
            created_at - timedelta(minutes=2),
        )
        _create_order(
            owner.id,
            "ORD-1004",
            "Luis Cruz",
            "delivered",
            "pickup",
            created_at - timedelta(minutes=3),
        )
        _create_order(
            owner.id,
            "ORD-1005",
            "Ben Mendoza",
            "cancelled",
            "delivery",
            created_at - timedelta(minutes=4),
        )
        _create_order(
            other_owner.id,
            "PRIVATE-ORDER",
            "Private customer",
            "to_process",
            "delivery",
        )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/orders")

    assert response.status_code == 200
    assert b'href="/owner/orders" class="owner-nav-item is-active"' in response.data
    assert b"All orders" in response.data
    assert b"To process" in response.data
    assert b"Preparing" in response.data
    assert b"Out for delivery" in response.data
    assert b"Completed" in response.data
    assert b"Cancelled" in response.data
    assert b"ORD-1001" in response.data
    assert b'href="/owner/orders/ORD-1001/view"' in response.data
    assert b"Delivery" in response.data
    assert b"Pickup" in response.data
    assert b"Private customer" not in response.data
    assert b"PRIVATE-ORDER" not in response.data
    assert b"Recent order activity" in response.data


def test_orders_page_filters_searches_and_paginates(app, client):
    with app.app_context():
        owner = _create_owner("orders-filter-owner@example.com")
        base_time = datetime.now(timezone.utc)
        for index in range(12):
            _create_order(
                owner.id,
                f"ORD-{2000 + index}",
                f"Customer {index}",
                "to_process",
                "pickup",
                base_time - timedelta(minutes=index),
            )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    preview_response = client.get("/owner/orders")
    all_response = client.get("/owner/orders?view=all")
    second_page_response = client.get("/owner/orders?view=all&page=2")
    filtered_response = client.get("/owner/orders?status=to_process&q=Customer%2011")

    assert preview_response.status_code == 200
    assert preview_response.data.count(b'class="owner-order-customer"') == 5
    assert b"ORD-2000" in preview_response.data
    assert b"ORD-2005" not in preview_response.data
    assert all_response.status_code == 200
    assert all_response.data.count(b'class="owner-order-customer"') == 10
    assert second_page_response.status_code == 200
    assert second_page_response.data.count(b'class="owner-order-customer"') == 2
    assert b"ORD-2011" in second_page_response.data
    assert filtered_response.status_code == 200
    assert b"ORD-2011" in filtered_response.data
    assert b"ORD-2000" not in filtered_response.data
    assert client.get("/owner/orders?status=unknown").status_code == 400


def test_orders_without_fulfillment_show_unassigned_and_default_delivery(app, client):
    with app.app_context():
        owner = _create_owner("orders-fulfillment-owner@example.com")
        unset_order = _create_order(
            owner.id,
            "ORD-3001",
            "Legacy customer",
            "to_process",
            None,
        )
        default_order = Order(
            order_id="ORD-3002",
            owner_id=owner.id,
            customer_name="New customer",
            amount=Decimal("500.00"),
        )
        db.session.add(default_order)
        db.session.flush()
        owner_id = owner.id
        default_fulfillment = default_order.fulfillment_method
        unset_order.fulfillment_method = None
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/orders")

    assert response.status_code == 200
    assert default_fulfillment == "delivery"
    assert b"Not set" in response.data
    assert b"Delivery" in response.data


def test_delivery_order_view_advances_through_delivery_statuses(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("orders-view-owner@example.com")
        other_owner = _create_owner("orders-view-other@example.com")
        order = _create_order(
            owner.id,
            "ORD-4001",
            "Mia Ramos",
            "to_process",
            "delivery",
        )
        db.session.add(
            OrderItem(
                order=order,
                product_name="Portland cement",
                specification="40 kg · Type 1",
                quantity=10,
                unit="bag",
                unit_price=Decimal("265.00"),
                line_total=Decimal("2650.00"),
            )
        )
        delivery = Delivery(
            owner_id=owner.id,
            order_id=order.order_id,
            customer_name=order.customer_name,
            contact_number="09171234567",
            delivery_address="24 Sampaguita Street, Antipolo City",
            delivery_date=datetime.now(timezone.utc).date() + timedelta(days=1),
            time_slot="1:00 PM - 3:00 PM",
            status="scheduled",
        )
        db.session.add(delivery)
        foreign_order = _create_order(
            other_owner.id,
            "PRIVATE-4001",
            "Private customer",
            "to_process",
            "delivery",
        )
        owner_id = owner.id
        delivery_order_id = order.order_id
        foreign_order_id = foreign_order.order_id
        db.session.commit()

    _login_as(client, owner_id)
    page_response = client.get(
        f"/owner/orders/{delivery_order_id}/view",
        follow_redirects=True,
    )
    assert page_response.status_code == 200
    assert b"Order progress" in page_response.data
    assert b"Portland cement" in page_response.data
    assert b"Delivery" in page_response.data
    assert b"Start processing" in page_response.data
    assert client.get(f"/owner/orders/{foreign_order_id}/view").status_code == 404

    token = csrf_token_for(client)
    response = client.post(
        f"/owner/orders/{delivery_order_id}/view",
        data={"csrf_token": token, "action": "advance"},
    )
    assert response.status_code == 302
    with app.app_context():
        order = db.session.get(Order, delivery_order_id)
        assert order.order_status == "preparing"

    response = client.get(f"/owner/orders/{delivery_order_id}/view")
    assert b"Mark out for delivery" in response.data
    response = client.post(
        f"/owner/orders/{delivery_order_id}/view",
        data={"csrf_token": token, "action": "advance"},
    )
    assert response.status_code == 302
    with app.app_context():
        order = db.session.get(Order, delivery_order_id)
        delivery = db.session.scalar(
            db.select(Delivery).where(Delivery.order_id == delivery_order_id)
        )
        assert order.order_status == "out_for_delivery"
        assert delivery.status == "out_for_delivery"

    response = client.get(f"/owner/orders/{delivery_order_id}/view")
    assert b"Mark as delivered" in response.data
    response = client.post(
        f"/owner/orders/{delivery_order_id}/view",
        data={"csrf_token": token, "action": "advance"},
    )
    assert response.status_code == 302
    with app.app_context():
        order = db.session.get(Order, delivery_order_id)
        delivery = db.session.scalar(
            db.select(Delivery).where(Delivery.order_id == delivery_order_id)
        )
        assert order.order_status == "delivered"
        assert delivery.status == "delivered"


def test_pickup_order_has_complete_action_and_cannot_be_cancelled_after_dispatch(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("orders-pickup-owner@example.com")
        pickup_order = _create_order(
            owner.id,
            "ORD-5001",
            "Sofia Garcia",
            "preparing",
            "pickup",
        )
        delivery_order = _create_order(
            owner.id,
            "ORD-5002",
            "Mark Torres",
            "out_for_delivery",
            "delivery",
        )
        owner_id = owner.id
        pickup_order_id = pickup_order.order_id
        delivery_order_id = delivery_order.order_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get(f"/owner/orders/{pickup_order_id}/view")
    assert b"Complete pickup" in response.data
    response = client.post(
        f"/owner/orders/{pickup_order_id}/view",
        data={
            "csrf_token": csrf_token_for(client),
            "action": "advance",
        },
    )
    assert response.status_code == 302
    with app.app_context():
        pickup_order = db.session.get(Order, pickup_order_id)
        assert pickup_order.order_status == "delivered"

    response = client.post(
        f"/owner/orders/{delivery_order_id}/view",
        data={
            "csrf_token": csrf_token_for(client),
            "action": "cancel",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert b"Only orders that are to process or preparing can be cancelled." in response.data
    with app.app_context():
        delivery_order = db.session.get(Order, delivery_order_id)
        assert delivery_order.order_status == "out_for_delivery"
