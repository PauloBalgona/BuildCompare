from decimal import Decimal

import pytest

from app.extensions import db
from app.models.orders import Order, OrderActivity
from app.models.payments import Payment
from app.models.user import AccountStatus, User, UserRole
from app.services.order_workflow import apply_verified_paymongo_refund


def _create_user(email, role, *, owner_id=None, permissions=None):
    user = User(
        first_name=email.split("@")[0],
        last_name="Test",
        email=email,
        role=role,
        account_status=AccountStatus.APPROVED.value,
        is_active=True,
        owner_id=owner_id,
        team_permissions=permissions,
    )
    user.set_password("Password123!")
    db.session.add(user)
    db.session.flush()
    return user


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def test_admin_assigns_paid_order_and_staff_only_sees_assigned_orders(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        admin = _create_user("orders-admin@example.com", UserRole.ADMIN.value)
        owner = _create_user("orders-store@example.com", UserRole.OWNER.value)
        staff = _create_user(
            "orders-staff@example.com",
            UserRole.STAFF.value,
            owner_id=owner.id,
            permissions={"orders": True},
        )
        assigned_order = Order(
            order_id="ADMIN-ORDER-001",
            owner_id=owner.id,
            customer_name="Ana Ramos",
            customer_email="ana@example.com",
            amount=Decimal("1250.00"),
            payment_method="gcash",
            payment_status="paid",
            order_status="paid",
        )
        unassigned_order = Order(
            order_id="ADMIN-ORDER-002",
            owner_id=owner.id,
            customer_name="Mia Torres",
            amount=Decimal("500.00"),
            order_status="to_process",
        )
        db.session.add_all([assigned_order, unassigned_order])
        db.session.commit()
        admin_id = admin.id
        staff_id = staff.id

    _login_as(client, admin_id)
    dashboard = client.get("/admin/orders?q=Ana")
    assert dashboard.status_code == 200
    assert b"ADMIN-ORDER-001" in dashboard.data
    assert b"ADMIN-ORDER-002" not in dashboard.data

    assigned = client.post(
        "/admin/orders/ADMIN-ORDER-001",
        data={
            "action": "assign",
            "staff_id": str(staff_id),
            "csrf_token": csrf_token_for(client),
        },
    )
    assert assigned.status_code == 302
    moved = client.post(
        "/admin/orders/ADMIN-ORDER-001",
        data={
            "action": "status",
            "status": "processing",
            "csrf_token": csrf_token_for(client),
        },
    )
    assert moved.status_code == 302

    cannot_manually_mark_paid = client.post(
        "/admin/orders/ADMIN-ORDER-002",
        data={
            "action": "status",
            "status": "paid",
            "csrf_token": csrf_token_for(client),
        },
    )
    assert cannot_manually_mark_paid.status_code == 400

    with app.app_context():
        order = db.session.get(Order, "ADMIN-ORDER-001")
        assert order.assigned_staff_id == staff_id
        assert order.order_status == "processing"
        activities = db.session.scalars(
            db.select(OrderActivity)
            .where(OrderActivity.order_id == order.order_id)
            .order_by(OrderActivity.activity_id)
        ).all()
        assert [activity.event_type for activity in activities] == [
            "assignment",
            "status",
        ]
        assert all(activity.actor_id == admin_id for activity in activities)
        assert activities[1].from_status == "paid"
        assert activities[1].to_status == "processing"
        assert activities[1].created_at is not None

    staff_client = app.test_client()
    _login_as(staff_client, staff_id)
    staff_orders = staff_client.get("/owner/orders")
    assert staff_orders.status_code == 200
    assert b"ADMIN-ORDER-001" in staff_orders.data
    assert b"ADMIN-ORDER-002" not in staff_orders.data
    assert staff_client.get("/admin/orders").status_code == 403


def test_paymongo_refund_is_applied_only_after_verified_success(app):
    with app.app_context():
        owner = _create_user("refund-store@example.com", UserRole.OWNER.value)
        order = Order(
            order_id="ADMIN-REFUND-001",
            owner_id=owner.id,
            customer_name="Refund Customer",
            amount=Decimal("800.00"),
            payment_method="paymongo",
            payment_status="paid",
            order_status="cancelled",
        )
        db.session.add(order)
        db.session.flush()
        payment = Payment(
            owner_id=owner.id,
            reference_code="PAY-REFUND-001",
            order=order,
            customer_name=order.customer_name,
            collection_method="paymongo",
            provider_payment_id="pay_provider_001",
            provider_livemode=False,
            amount=Decimal("800.00"),
            status="paid",
        )
        db.session.add(payment)
        db.session.flush()

        pending_refund = {
            "id": "ref_provider_001",
            "payment_id": "pay_provider_001",
            "amount": 80000,
            "livemode": False,
            "status": "pending",
        }
        assert apply_verified_paymongo_refund(payment, pending_refund) is True
        assert payment.status == "paid"
        assert order.order_status == "cancelled"

        succeeded_refund = {**pending_refund, "status": "succeeded"}
        assert apply_verified_paymongo_refund(payment, succeeded_refund) is True
        assert apply_verified_paymongo_refund(payment, succeeded_refund) is False
        assert payment.status == "refunded"
        assert order.payment_status == "refunded"
        assert order.order_status == "refunded"
        refund_activity = db.session.scalar(
            db.select(OrderActivity)
            .where(
                OrderActivity.order_id == order.order_id,
                OrderActivity.event_type == "refund",
            )
            .order_by(OrderActivity.activity_id.desc())
        )
        assert refund_activity is not None
        assert refund_activity.to_status == "refunded"

        with pytest.raises(ValueError, match="does not match"):
            apply_verified_paymongo_refund(
                payment,
                {**succeeded_refund, "amount": 1},
            )
