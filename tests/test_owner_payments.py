from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func

from app.extensions import db
from app.models.commerce import Order, Payment, WalkInSale
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email):
    owner = User(
        first_name="Payment",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def test_payments_page_combines_owner_records_and_hides_other_owners(
    app,
    client,
):
    now = datetime.now(timezone.utc)
    with app.app_context():
        owner = _create_owner("payments-page-owner@example.com")
        other_owner = _create_owner("payments-page-other@example.com")
        paid_order = Order(
            order_id="ORD-PAY-101",
            owner_id=owner.id,
            customer_name="Mia Santos",
            amount=Decimal("500.00"),
            payment_method="gcash",
            payment_status="paid",
        )
        pending_order = Order(
            order_id="ORD-PAY-102",
            owner_id=owner.id,
            customer_name="Carlo Reyes",
            amount=Decimal("300.00"),
            payment_method="cod",
            payment_status="awaiting_payment",
        )
        private_order = Order(
            order_id="PRIVATE-PAYMENT",
            owner_id=other_owner.id,
            customer_name="Private Customer",
            amount=Decimal("9000.00"),
        )
        db.session.add_all([paid_order, pending_order, private_order])
        db.session.flush()
        db.session.add_all(
            [
                Payment(
                    owner_id=owner.id,
                    reference_code="PAY-TEST-101",
                    order_id=paid_order.order_id,
                    customer_name=paid_order.customer_name,
                    collection_method="gcash",
                    amount=Decimal("500.00"),
                    status="paid",
                    recorded_by_id=owner.id,
                    paid_at=now,
                    created_at=now,
                ),
                WalkInSale(
                    owner_id=owner.id,
                    transaction_code="TXN-PAY-1",
                    customer_label="Walk-in customer",
                    total_amount=Decimal("250.00"),
                    amount_received=Decimal("250.00"),
                    payment_method="cash",
                    status="completed",
                    created_at=now,
                ),
                Payment(
                    owner_id=other_owner.id,
                    reference_code="PAY-PRIVATE-1",
                    order_id=private_order.order_id,
                    customer_name=private_order.customer_name,
                    collection_method="cash",
                    amount=Decimal("9000.00"),
                    status="paid",
                ),
            ]
        )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/payments")
    in_store_response = client.get("/owner/payments?status=in_store")
    paid_response = client.get("/owner/payments?status=paid")

    assert response.status_code == 200
    assert b'href="/owner/payments" class="owner-nav-item is-active"' in response.data
    assert b"ORD-PAY-101" in response.data
    assert b"ORD-PAY-102" in response.data
    assert b"TXN-PAY-1" in response.data
    assert b"Collected today" in response.data
    assert b"PRIVATE-PAYMENT" not in response.data
    assert b"Private Customer" not in response.data
    assert b"Close sidebar" not in response.data
    assert in_store_response.status_code == 200
    assert b"TXN-PAY-1" in in_store_response.data
    assert b"ORD-PAY-101" not in in_store_response.data
    assert paid_response.status_code == 200
    assert b"ORD-PAY-101" in paid_response.data
    assert b"ORD-PAY-102" not in paid_response.data


def test_recording_partial_and_final_payments_updates_order_balance(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("payments-record-owner@example.com")
        order = Order(
            order_id="ORD-PAY-201",
            owner_id=owner.id,
            customer_name="Ana Ramos",
            amount=Decimal("1000.00"),
            payment_method="cod",
            fulfillment_method="pickup",
        )
        db.session.add(order)
        db.session.commit()
        owner_id = owner.id

    csrf_token = csrf_token_for(client)
    _login_as(client, owner_id)
    partial_response = client.post(
        "/owner/payments",
        data={
            "csrf_token": csrf_token,
            "order_id": "ORD-PAY-201",
            "collection_method": "gcash",
            "amount": "400.00",
            "payment_reference": "GCASH-201",
        },
    )
    with app.app_context():
        order = db.session.get(Order, "ORD-PAY-201")
        first_payment = db.session.scalar(
            db.select(Payment).where(Payment.order_id == "ORD-PAY-201")
        )
        assert order.payment_status == "partial"
        assert first_payment.status == "partial"
        assert first_payment.recorded_by_id == owner_id
        assert first_payment.amount == Decimal("400.00")

    final_response = client.post(
        "/owner/payments",
        data={
            "csrf_token": csrf_token,
            "order_id": "ORD-PAY-201",
            "collection_method": "cash",
            "amount": "600.00",
            "payment_reference": "CASH-201",
        },
    )
    with app.app_context():
        order = db.session.get(Order, "ORD-PAY-201")
        payments = db.session.scalars(
            db.select(Payment)
            .where(Payment.order_id == "ORD-PAY-201")
            .order_by(Payment.payment_id)
        ).all()
        assert order.payment_status == "paid"
        assert [payment.amount for payment in payments] == [
            Decimal("400.00"),
            Decimal("600.00"),
        ]
        assert payments[-1].status == "paid"

    assert partial_response.status_code == 302
    assert final_response.status_code == 302


def test_manual_payment_cannot_bypass_delivery_cod_remittance(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("payments-cod-delivery-owner@example.com")
        order = Order(
            order_id="ORD-PAY-COD-DELIVERY",
            owner_id=owner.id,
            customer_name="Delivery Customer",
            amount=Decimal("725.00"),
            payment_method="cod",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.commit()
        owner_id = owner.id

    _login_as(client, owner_id)
    response = client.post(
        "/owner/payments",
        data={
            "csrf_token": csrf_token_for(client),
            "order_id": "ORD-PAY-COD-DELIVERY",
            "collection_method": "cash",
            "amount": "725.00",
        },
    )

    assert response.status_code == 200
    with app.app_context():
        assert db.session.scalar(
            db.select(func.count(Payment.payment_id)).where(
                Payment.order_id == "ORD-PAY-COD-DELIVERY"
            )
        ) == 0
        assert db.session.get(Order, "ORD-PAY-COD-DELIVERY").payment_status == "awaiting_payment"


def test_payment_recording_rejects_overpayment_and_foreign_orders(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("payments-validation-owner@example.com")
        other_owner = _create_owner("payments-validation-other@example.com")
        db.session.add_all(
            [
                Order(
                    order_id="ORD-PAY-301",
                    owner_id=owner.id,
                    customer_name="Owner Customer",
                    amount=Decimal("100.00"),
                    fulfillment_method="pickup",
                ),
                Order(
                    order_id="PRIVATE-PAY-301",
                    owner_id=other_owner.id,
                    customer_name="Other Customer",
                    amount=Decimal("100.00"),
                    fulfillment_method="pickup",
                ),
            ]
        )
        owner_id = owner.id
        db.session.commit()

    csrf_token = csrf_token_for(client)
    _login_as(client, owner_id)
    overpayment_response = client.post(
        "/owner/payments",
        data={
            "csrf_token": csrf_token,
            "order_id": "ORD-PAY-301",
            "collection_method": "cash",
            "amount": "100.01",
        },
    )
    foreign_order_response = client.post(
        "/owner/payments",
        data={
            "csrf_token": csrf_token,
            "order_id": "PRIVATE-PAY-301",
            "collection_method": "cash",
            "amount": "10.00",
        },
    )

    with app.app_context():
        assert db.session.scalar(db.select(func.count(Payment.payment_id))) == 0
        order = db.session.get(Order, "ORD-PAY-301")
        assert order.payment_status == "awaiting_payment"
    assert overpayment_response.status_code == 200
    assert b"cannot exceed the outstanding balance" in overpayment_response.data
    assert foreign_order_response.status_code == 404


def test_partial_collections_are_included_in_owner_sales_totals(app, client):
    with app.app_context():
        owner = _create_owner("payments-partial-sales@example.com")
        order = Order(
            order_id="ORD-PAY-401",
            owner_id=owner.id,
            customer_name="Partial Payment Customer",
            amount=Decimal("1000.00"),
            payment_status="partial",
        )
        db.session.add(order)
        db.session.flush()
        db.session.add(
            Payment(
                owner_id=owner.id,
                reference_code="PAY-PARTIAL-401",
                order_id=order.order_id,
                customer_name=order.customer_name,
                collection_method="gcash",
                amount=Decimal("250.00"),
                status="partial",
                paid_at=datetime.now(timezone.utc),
            )
        )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/dashboard")

    assert response.status_code == 200
    assert "₱250.00".encode("utf-8") in response.data
