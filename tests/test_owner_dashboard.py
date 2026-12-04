from datetime import date, datetime, timezone
from decimal import Decimal

from app.extensions import db
from app.models.category import Category
from app.models.commerce import (
    Delivery,
    Order,
    Payment,
    Quotation,
    WalkInSale,
)
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole


def _create_user(email, role, owner_id=None, account_status=AccountStatus.APPROVED.value):
    user = User(
        first_name=email.split("@")[0].title(),
        last_name="Test",
        email=email,
        role=role,
        account_status=account_status,
        owner_id=owner_id,
    )
    user.set_password("Password123!")
    db.session.add(user)
    db.session.flush()
    return user


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def test_owner_dashboard_renders_database_empty_states(app, client):
    with app.app_context():
        owner = _create_user("owner@example.com", UserRole.OWNER.value)
        db.session.commit()
        owner_id = owner.id

    _login_as(client, owner_id)
    response = client.get("/owner/dashboard?section=products")

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == (
        "no-store, no-cache, must-revalidate, max-age=0"
    )
    assert response.headers["Pragma"] == "no-cache"
    assert response.headers["Expires"] == "0"
    assert (
        b'class="owner-nav-item is-active" aria-current="page">\n'
        b'          <i data-lucide="package"></i><span>Products</span>'
    ) in response.data
    assert b'href="/owner/products"' in response.data
    assert (
        b'<form method="POST" action="/auth/logout" class="owner-logout-form">'
        in response.data
    )
    assert b'name="csrf_token"' in response.data
    assert b"No orders yet" in response.data
    assert b"No sales have been recorded in this period." in response.data
    assert b"Store name not set" in response.data


def test_owner_dashboard_metrics_are_scoped_to_owner(app, client):
    with app.app_context():
        owner = _create_user("owner@example.com", UserRole.OWNER.value)
        customer = _create_user("customer@example.com", UserRole.CUSTOMER.value)
        _create_user("staff@example.com", UserRole.STAFF.value, owner_id=owner.id)
        other_owner = _create_user("other@example.com", UserRole.OWNER.value)

        category = Category(owner_id=owner.id, category_name="Lumber")
        db.session.add(category)
        db.session.flush()
        db.session.add(
            Product(
                owner_id=owner.id,
                sku="PLY-18",
                product_name="Low stock plywood",
                category_id=category.category_id,
                specification="18mm",
                retail_price=Decimal("125.00"),
                stock_quantity=2,
                low_stock_threshold=5,
            )
        )

        order = Order(
            order_id="#ORD-1001",
            owner_id=owner.id,
            customer_id=customer.id,
            customer_name="Customer Test",
            amount=Decimal("1000.00"),
            payment_method="cod",
            payment_status="paid",
            order_status="to_process",
        )
        db.session.add_all(
            [
                order,
                Order(
                    order_id="#PRIVATE-1",
                    owner_id=other_owner.id,
                    customer_name="Other Customer",
                    amount=Decimal("50000.00"),
                ),
                WalkInSale(
                    owner_id=owner.id,
                    transaction_code="TXN-1",
                    total_amount=Decimal("250.00"),
                    amount_received=Decimal("250.00"),
                    status="completed",
                ),
                WalkInSale(
                    owner_id=other_owner.id,
                    transaction_code="TXN-OTHER",
                    total_amount=Decimal("9000.00"),
                    amount_received=Decimal("9000.00"),
                    status="completed",
                ),
                Quotation(
                    owner_id=owner.id,
                    quotation_number="QTN-1",
                    customer_name="Customer Test",
                    status="to_review",
                ),
            ]
        )
        db.session.flush()
        now = datetime.now(timezone.utc)
        db.session.add_all(
            [
                Payment(
                    owner_id=owner.id,
                    reference_code="#ORD-1001",
                    order_id=order.order_id,
                    customer_name="Customer Test",
                    collection_method="COD",
                    amount=Decimal("1000.00"),
                    status="paid",
                    paid_at=now,
                ),
                Payment(
                    owner_id=other_owner.id,
                    reference_code="#PRIVATE-1",
                    order_id="#PRIVATE-1",
                    customer_name="Other Customer",
                    collection_method="COD",
                    amount=Decimal("50000.00"),
                    status="paid",
                    paid_at=now,
                ),
                Delivery(
                    owner_id=owner.id,
                    order_id=order.order_id,
                    customer_name="Customer Test",
                    delivery_address="Test address",
                    delivery_date=date.today(),
                    time_slot="1:00 PM - 3:00 PM",
                    status="scheduled",
                ),
            ]
        )
        db.session.commit()
        owner_id = owner.id

    _login_as(client, owner_id)
    response = client.get("/owner/dashboard")

    assert response.status_code == 200
    assert b"#ORD-1001" in response.data
    assert b"Customer Test" in response.data
    assert b"#PRIVATE-1" not in response.data
    assert b"50,000.00" not in response.data
    assert b"1,250.00" in response.data
    assert b"Active products" in response.data
    assert b"Active team members" in response.data


def test_owner_dashboard_requires_approved_owner(app, client):
    with app.app_context():
        customer = _create_user("customer@example.com", UserRole.CUSTOMER.value)
        pending_owner = _create_user(
            "pending@example.com",
            UserRole.OWNER.value,
            account_status=AccountStatus.PENDING.value,
        )
        db.session.commit()
        customer_id = customer.id
        pending_owner_id = pending_owner.id

    _login_as(client, customer_id)
    assert client.get("/owner/dashboard").status_code == 403

    _login_as(client, pending_owner_id)
    response = client.get("/owner/dashboard")
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]


def test_approved_owner_login_redirects_to_dashboard(client, csrf_token_for):
    with client.application.app_context():
        owner = _create_user("approved@example.com", UserRole.OWNER.value)
        db.session.commit()

    response = client.post(
        "/auth/login",
        data={
            "email": "approved@example.com",
            "password": "Password123!",
            "csrf_token": csrf_token_for(client),
        },
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/owner/dashboard")
