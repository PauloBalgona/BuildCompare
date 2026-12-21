from datetime import datetime, timedelta, timezone
from decimal import Decimal

from flask import render_template

from app.extensions import db
from app.models.commerce import Delivery, Order, OrderItem, Payment
from app.models.order_cases import CODCollection, OrderDispute
from app.models.orders import OrderActivity
from app.models.product import Product
from app.models.store import StoreDetails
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
        first_order = _create_order(
            owner.id,
            "ORD-1001",
            "Mia Ramos",
            "to_process",
            "delivery",
            created_at,
        )
        product = Product(
            owner_id=owner.id,
            sku="ORDER-LIST-CEMENT",
            product_name="List cement",
            specification="40 kg",
            retail_price=Decimal("265.00"),
            stock_quantity=20,
            low_stock_threshold=5,
            image_url="https://images.example.test/order-list-cement.png",
        )
        db.session.add(product)
        db.session.flush()
        db.session.add(
            OrderItem(
                order=first_order,
                product=product,
                product_name=product.product_name,
                specification=product.specification,
                quantity=1,
                unit="bag",
                unit_price=Decimal("265.00"),
                line_total=Decimal("265.00"),
            )
        )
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
    assert b"https://images.example.test/order-list-cement.png" in response.data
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


def test_order_dashboard_focus_filters_match_real_delivery_and_case_records(
    app,
    client,
):
    with app.app_context():
        owner = _create_owner("orders-focus-owner@example.com")
        awaiting_order = _create_order(
            owner.id,
            "ORD-FOCUS-CONFIRM",
            "Confirmation Customer",
            "delivered",
            "delivery",
        )
        awaiting_order.payment_method = "paymongo"
        awaiting_order.payment_status = "paid"
        cod_order = _create_order(
            owner.id,
            "ORD-FOCUS-COD",
            "COD Customer",
            "delivered",
            "delivery",
        )
        cod_order.payment_method = "cod"
        cod_order.payment_status = "awaiting_payment"
        dispute_order = _create_order(
            owner.id,
            "ORD-FOCUS-DISPUTE",
            "Dispute Customer",
            "completed",
            "pickup",
        )
        db.session.flush()
        delivery = Delivery(
            owner_id=owner.id,
            order_id=cod_order.order_id,
            customer_name=cod_order.customer_name,
            delivery_address="1 Owner Road",
            delivery_date=datetime.now(timezone.utc).date(),
            time_slot="9:00 AM - 12:00 PM",
            total_amount=cod_order.amount,
            status="delivered",
            customer_confirmed_at=datetime.now(timezone.utc),
        )
        awaiting_delivery = Delivery(
            owner_id=owner.id,
            order_id=awaiting_order.order_id,
            customer_name=awaiting_order.customer_name,
            delivery_address="2 Owner Road",
            delivery_date=datetime.now(timezone.utc).date(),
            time_slot="9:00 AM - 12:00 PM",
            total_amount=awaiting_order.amount,
            status="delivered",
        )
        db.session.add_all([delivery, awaiting_delivery])
        db.session.flush()
        db.session.add_all(
            [
                CODCollection(
                    owner_id=owner.id,
                    order_id=cod_order.order_id,
                    delivery_id=delivery.delivery_id,
                    expected_amount=cod_order.amount,
                    collected_amount=cod_order.amount,
                    collected_at=datetime.now(timezone.utc),
                    status="pending_remittance",
                ),
                OrderDispute(
                    owner_id=owner.id,
                    order_id=dispute_order.order_id,
                    issue_type="other",
                    description="Needs store response.",
                    status="open",
                ),
            ]
        )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    confirmation = client.get("/owner/orders?focus=awaiting_confirmation")
    remittance = client.get("/owner/orders?focus=cod_remittance")
    dispute = client.get("/owner/orders?focus=disputed")

    assert confirmation.status_code == 200
    assert b"ORD-FOCUS-CONFIRM" in confirmation.data
    assert confirmation.data.count(b'class="owner-order-customer"') == 1
    assert remittance.status_code == 200
    assert b"ORD-FOCUS-COD" in remittance.data
    assert remittance.data.count(b'class="owner-order-customer"') == 1
    assert dispute.status_code == 200
    assert b"ORD-FOCUS-DISPUTE" in dispute.data
    assert dispute.data.count(b'class="owner-order-customer"') == 1
    assert client.get("/owner/orders?date_from=invalid").status_code == 400
    assert client.get("/owner/orders?sort=unsafe").status_code == 400


def test_owner_can_assign_order_to_authorized_staff(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_owner("orders-assignment-owner@example.com")
        staff = User(
            first_name="Assigned",
            last_name="Staff",
            email="orders-assignment-staff@example.com",
            role=UserRole.STAFF.value,
            owner_id=owner.id,
            account_status=AccountStatus.APPROVED.value,
            is_active=True,
            team_permissions={"orders": True},
        )
        staff.set_password("Password123!")
        db.session.add(staff)
        order = _create_order(
            owner.id,
            "ORD-ASSIGN-001",
            "Assignment Customer",
            "paid",
            "pickup",
        )
        owner_id = owner.id
        staff_id = staff.id
        db.session.commit()

    _login_as(client, owner_id)
    detail = client.get("/owner/orders/ORD-ASSIGN-001/view")
    response = client.post(
        "/owner/orders/ORD-ASSIGN-001/view",
        data={
            "csrf_token": csrf_token_for(client),
            "action": "assign_staff",
            "staff_id": str(staff_id),
        },
    )

    assert detail.status_code == 200
    assert b"Assign order to Staff" in detail.data
    assert response.status_code == 302
    with app.app_context():
        order = db.session.get(Order, "ORD-ASSIGN-001")
        assert order.assigned_staff_id == staff_id
        activity = db.session.scalar(
            db.select(OrderActivity).where(
                OrderActivity.order_id == order.order_id,
                OrderActivity.event_type == "assignment",
            )
        )
        assert activity.actor_id == owner_id

    _login_as(client, staff_id)
    staff_detail = client.get("/owner/orders/ORD-ASSIGN-001/view")
    assert staff_detail.status_code == 200
    assert b"Cancel order" not in staff_detail.data
    staff_cancel = client.post(
        "/owner/orders/ORD-ASSIGN-001/view",
        data={
            "csrf_token": csrf_token_for(client),
            "action": "cancel",
        },
    )
    assert staff_cancel.status_code == 403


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
        order.payment_method = "cash"
        order.payment_status = "paid"
        product = Product(
            owner_id=owner.id,
            sku="ORDER-CEMENT",
            product_name="Portland cement",
            specification="40 kg · Type 1",
            retail_price=Decimal("265.00"),
            stock_quantity=20,
            low_stock_threshold=5,
            image_url="https://images.example.test/order-cement.png",
        )
        db.session.add(product)
        db.session.flush()
        db.session.add(
            OrderItem(
                order=order,
                product=product,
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
    assert b"https://images.example.test/order-cement.png" in page_response.data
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
        assert order.order_status == "processing"

    response = client.post(
        f"/owner/orders/{delivery_order_id}/view",
        data={"csrf_token": token, "action": "advance"},
    )
    assert response.status_code == 302
    with app.app_context():
        order = db.session.get(Order, delivery_order_id)
        assert order.order_status == "preparing"

    response = client.post(
        f"/owner/orders/{delivery_order_id}/view",
        data={"csrf_token": token, "action": "advance"},
    )
    assert response.status_code == 302

    response = client.get(f"/owner/orders/{delivery_order_id}/view")
    assert b"Delivery coordination" in response.data
    assert b"Open delivery" in response.data
    assert b"Mark out for delivery" not in response.data
    response = client.post(
        f"/owner/orders/{delivery_order_id}/view",
        data={"csrf_token": token, "action": "advance"},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert b"Continue this delivery from Delivery coordination" in response.data
    with app.app_context():
        order = db.session.get(Order, delivery_order_id)
        delivery = db.session.scalar(
            db.select(Delivery).where(Delivery.order_id == delivery_order_id)
        )
        assert order.order_status == "ready_for_delivery"
        assert delivery.status == "scheduled"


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
            "ready_for_delivery",
            "pickup",
        )
        pickup_order.payment_method = "cash"
        pickup_order.payment_status = "paid"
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


def test_order_source_receipt_tracking_and_payment_confirmer_are_linked(app):
    with app.app_context():
        owner = _create_owner("orders-schema-owner@example.com")
        customer = User(
            first_name="Online",
            last_name="Customer",
            email="online-customer@example.com",
            role=UserRole.CUSTOMER.value,
            account_status=AccountStatus.APPROVED.value,
        )
        customer.set_password("Password123!")
        db.session.add(customer)
        db.session.flush()
        staff = User(
            first_name="Store",
            last_name="Staff",
            email="orders-schema-staff@example.com",
            role=UserRole.STAFF.value,
            account_status=AccountStatus.APPROVED.value,
            owner_id=owner.id,
        )
        staff.set_password("Password123!")
        db.session.add(staff)
        db.session.flush()

        order = Order(
            order_id="ORD-SCHEMA-001",
            owner_id=owner.id,
            customer_id=customer.id,
            customer_name="Online Customer",
            customer_email=customer.email,
            created_by_id=customer.id,
            order_source="online",
            amount=Decimal("950.00"),
        )
        order.items.append(
            OrderItem(
                product_name="Portland cement",
                specification="40 kg",
                quantity=2,
                unit="bag",
                unit_price=Decimal("475.00"),
                line_total=Decimal("950.00"),
            )
        )
        manual_order = Order(
            order_id="ORD-SCHEMA-002",
            owner_id=owner.id,
            customer_name="Manual Customer",
            amount=Decimal("300.00"),
        )
        db.session.add_all([order, manual_order])
        db.session.flush()
        payment = Payment(
            owner_id=owner.id,
            reference_code="PAY-SCHEMA-001",
            order_id=order.order_id,
            customer_id=customer.id,
            customer_name=order.customer_name,
            collection_method="gcash",
            amount=order.amount,
            status="paid",
            recorded_by_id=staff.id,
        )
        store_details = StoreDetails(
            owner_id=owner.id,
            store_name="San Fernando Builders Supply",
            business_type="Hardware & Construction Supply",
            street_address="12 MacArthur Highway",
            city_municipality="San Fernando",
            province="Pampanga",
            phone_number="045-123-4567",
            email_address="receipts@example.com",
        )
        db.session.add_all([payment, store_details])
        db.session.commit()

        saved_order = db.session.get(Order, order.order_id)
        saved_manual_order = db.session.get(Order, manual_order.order_id)
        saved_payment = db.session.get(Payment, payment.payment_id)
        assert saved_order.order_source == "online"
        assert saved_order.customer_email == customer.email
        assert saved_order.created_by.id == customer.id
        assert saved_order.receipt_email_status == "not_sent"
        assert saved_order.receipt_sent_to is None
        assert saved_order.receipt_sent_at is None
        assert saved_manual_order.order_source == "manual"
        assert saved_manual_order.receipt_email_status == "not_sent"
        assert saved_payment.recorded_by.id == staff.id
        assert saved_payment.recorded_by.role == UserRole.STAFF.value
        email_context = {
            "order": saved_order,
            "payment": saved_payment,
            "store_details": store_details,
        }
        with app.test_request_context("/"):
            html_receipt = render_template(
                "emails/order_receipt.html",
                **email_context,
            )
            text_receipt = render_template(
                "emails/order_receipt.txt",
                **email_context,
            )
        assert "San Fernando Builders Supply" in html_receipt
        assert "Payment confirmed by" in html_receipt
        assert "Store Staff" in html_receipt
        assert "Portland cement" in html_receipt
        assert "receipts@example.com" in text_receipt
        assert "Store staff" in text_receipt
