from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from app.extensions import db
from app.models.catalog import StockMovement
from app.models.commerce import (
    Order,
    OrderItem,
    Payment,
    WalkInSale,
    WalkInSaleItem,
)
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email):
    owner = User(
        first_name="Report",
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


def test_reports_aggregate_sales_products_inventory_and_owner_scope(app, client):
    now = datetime.now(UTC)
    with app.app_context():
        owner = _create_owner("reports-owner@example.com")
        other_owner = _create_owner("reports-other-owner@example.com")
        product = Product(
            owner_id=owner.id,
            sku="CEMENT-40",
            product_name="Portland cement",
            specification="40kg bag",
            retail_price=Decimal("100.00"),
            stock_quantity=13,
        )
        private_product = Product(
            owner_id=other_owner.id,
            sku="PRIVATE-1",
            product_name="Private stock",
            specification="unit",
            retail_price=Decimal("1.00"),
            stock_quantity=999,
        )
        db.session.add_all([product, private_product])
        db.session.flush()

        walk_in = WalkInSale(
            owner_id=owner.id,
            transaction_code="TXN-REPORT-1",
            customer_label="Walk-in customer",
            total_amount=Decimal("300.00"),
            amount_received=Decimal("300.00"),
            change_due=Decimal("0.00"),
            payment_method="cash",
            status="completed",
            created_at=now,
        )
        walk_in.items.append(
            WalkInSaleItem(
                product_id=product.product_id,
                product_name="Portland cement",
                quantity=3,
                unit="bags",
                unit_price=Decimal("100.00"),
                line_total=Decimal("300.00"),
            )
        )
        completed_order = Order(
            order_id="ORD-REPORT-1",
            owner_id=owner.id,
            customer_name="Ana Ramos",
            amount=Decimal("500.00"),
            payment_status="partial",
            order_status="delivered",
            fulfillment_method="delivery",
            created_at=now,
        )
        completed_order.items.append(
            OrderItem(
                product_id=product.product_id,
                product_name="Portland cement",
                quantity=2,
                unit="bags",
                unit_price=Decimal("250.00"),
                line_total=Decimal("500.00"),
            )
        )
        pending_order = Order(
            order_id="ORD-REPORT-2",
            owner_id=owner.id,
            customer_name="Carlo Reyes",
            amount=Decimal("200.00"),
            order_status="preparing",
            fulfillment_method="delivery",
            created_at=now,
        )
        private_order = Order(
            order_id="PRIVATE-REPORT-1",
            owner_id=other_owner.id,
            customer_name="Private customer",
            amount=Decimal("90000.00"),
            order_status="delivered",
            created_at=now,
        )
        db.session.add_all([walk_in, completed_order, pending_order, private_order])
        db.session.flush()
        db.session.add_all(
            [
                Payment(
                    owner_id=owner.id,
                    reference_code="PAY-REPORT-1",
                    order_id=completed_order.order_id,
                    customer_name=completed_order.customer_name,
                    collection_method="gcash",
                    amount=Decimal("250.00"),
                    status="partial",
                    paid_at=now,
                    created_at=now,
                ),
                Payment(
                    owner_id=other_owner.id,
                    reference_code="PAY-PRIVATE-1",
                    order_id=private_order.order_id,
                    customer_name=private_order.customer_name,
                    collection_method="cash",
                    amount=Decimal("90000.00"),
                    status="paid",
                    paid_at=now,
                    created_at=now,
                ),
                WalkInSale(
                    owner_id=other_owner.id,
                    transaction_code="TXN-PRIVATE-1",
                    customer_label="Private customer",
                    total_amount=Decimal("50000.00"),
                    amount_received=Decimal("50000.00"),
                    change_due=Decimal("0.00"),
                    payment_method="cash",
                    status="completed",
                    created_at=now,
                ),
                StockMovement(
                    product_id=product.product_id,
                    quantity_change=15,
                    movement_reason="Supplier delivery",
                    created_at=now,
                ),
                StockMovement(
                    product_id=product.product_id,
                    quantity_change=-2,
                    movement_reason="Stock adjustment",
                    created_at=now,
                ),
                StockMovement(
                    product_id=private_product.product_id,
                    quantity_change=500,
                    movement_reason="Private stock",
                    created_at=now,
                ),
            ]
        )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/reports")

    assert response.status_code == 200
    assert b'href="/owner/reports" class="owner-nav-item is-active"' in response.data
    assert b"Sales revenue" in response.data
    assert b"550.00" in response.data
    assert b"Completed transactions" in response.data
    assert b">2<" in response.data
    assert b"Portland cement" in response.data
    assert b">5<" in response.data
    assert b"50.0%" in response.data
    assert b"Stock received" in response.data
    assert b"+15" in response.data
    assert chr(0x2212).encode("utf-8") + b"2" in response.data
    assert b"13" in response.data
    assert b"Private stock" not in response.data
    assert b"PRIVATE-REPORT-1" not in response.data
    assert b"90,000.00" not in response.data


def test_reports_support_custom_date_ranges_and_reject_invalid_ranges(app, client):
    now = datetime.now(UTC)
    owner_local_timezone = timezone(timedelta(hours=8))
    last_month_end = now.astimezone(owner_local_timezone).date().replace(day=1) - timedelta(
        days=1
    )
    last_month_at = datetime.combine(
        last_month_end,
        datetime.min.time(),
        tzinfo=owner_local_timezone,
    ).astimezone(UTC) + timedelta(hours=12)
    with app.app_context():
        owner = _create_owner("reports-range-owner@example.com")
        walk_in = WalkInSale(
            owner_id=owner.id,
            transaction_code="TXN-RANGE-1",
            customer_label="Walk-in customer",
            total_amount=Decimal("75.00"),
            amount_received=Decimal("75.00"),
            change_due=Decimal("0.00"),
            payment_method="cash",
            status="completed",
            created_at=now,
        )
        last_month_sale = WalkInSale(
            owner_id=owner.id,
            transaction_code="TXN-RANGE-2",
            customer_label="Last month customer",
            total_amount=Decimal("125.00"),
            amount_received=Decimal("125.00"),
            change_due=Decimal("0.00"),
            payment_method="cash",
            status="completed",
            created_at=last_month_at,
        )
        db.session.add_all([walk_in, last_month_sale])
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    today = now.astimezone(owner_local_timezone).date().isoformat()
    long_range_end = (
        now.astimezone(owner_local_timezone).date() + timedelta(days=30)
    ).isoformat()
    custom_response = client.get(
        f"/owner/reports?period=custom&from_date={today}&to_date={today}"
    )
    long_range_response = client.get(
        f"/owner/reports?period=custom&from_date={today}&to_date={long_range_end}"
    )
    last_month_response = client.get("/owner/reports?period=last_month")
    invalid_period_response = client.get("/owner/reports?period=year")
    invalid_dates_response = client.get(
        f"/owner/reports?period=custom&from_date={today}&to_date=not-a-date"
    )
    reversed_dates_response = client.get(
        f"/owner/reports?period=custom&from_date={today}&to_date=2020-01-01"
    )

    assert custom_response.status_code == 200
    assert b"75.00" in custom_response.data
    assert long_range_response.status_code == 200
    assert b"Week 5" in long_range_response.data
    assert last_month_response.status_code == 200
    assert b"125.00" in last_month_response.data
    assert b"75.00" not in last_month_response.data
    assert invalid_period_response.status_code == 400
    assert invalid_dates_response.status_code == 400
    assert reversed_dates_response.status_code == 400


def test_report_export_returns_csv_and_escapes_formula_like_product_names(
    app,
    client,
):
    now = datetime.now(UTC)
    with app.app_context():
        owner = _create_owner("reports-export-owner@example.com")
        sale = WalkInSale(
            owner_id=owner.id,
            transaction_code="TXN-EXPORT-1",
            customer_label="Walk-in customer",
            total_amount=Decimal("50.00"),
            amount_received=Decimal("50.00"),
            change_due=Decimal("0.00"),
            payment_method="cash",
            status="completed",
            created_at=now,
        )
        sale.items.append(
            WalkInSaleItem(
                product_name="=1+1",
                quantity=1,
                unit="piece",
                unit_price=Decimal("50.00"),
                line_total=Decimal("50.00"),
            )
        )
        db.session.add(sale)
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/reports/export")

    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    assert "attachment; filename=" in response.headers["Content-Disposition"]
    assert "'=1+1" in response.get_data(as_text=True)
    assert "Most demanded products" in response.get_data(as_text=True)
