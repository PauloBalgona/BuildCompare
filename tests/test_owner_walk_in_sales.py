from decimal import Decimal
from urllib.parse import parse_qs, urlparse

from app.extensions import db
from app.models.catalog import MeasurementUnit, StockMovement
from app.models.commerce import WalkInSale, WalkInSaleItem
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email):
    owner = User(
        first_name="Walk-in",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _create_product(owner_id, sku, name, stock, price="100.00", status="active"):
    product = Product(
        owner_id=owner_id,
        sku=sku,
        product_name=name,
        specification="Standard",
        retail_price=Decimal(price),
        stock_quantity=stock,
        product_status=status,
    )
    db.session.add(product)
    db.session.flush()
    return product


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def _sale_id_from_location(location):
    return int(parse_qs(urlparse(location).query)["sale_id"][0])


def test_walk_in_sales_lists_only_available_products_for_owner(app, client):
    with app.app_context():
        owner = _create_owner("walk-in-products-owner@example.com")
        other_owner = _create_owner("walk-in-products-other@example.com")
        product = _create_product(owner.id, "CEM-01", "Portland cement", 12, "265.00")
        product.image_url = "https://images.example.test/walk-in-cement.png"
        _create_product(owner.id, "OUT-01", "Out of stock", 0)
        _create_product(owner.id, "OFF-01", "Inactive product", 4, status="inactive")
        _create_product(other_owner.id, "OTHER-01", "Other owner's product", 5)
        owner_id = owner.id
        product_id = product.product_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/walk-in-sales")
    search_response = client.get("/owner/walk-in-sales?q=CEM-01")

    assert response.status_code == 200
    assert b"Walk-in sales" in response.data
    assert b"New transaction" in response.data
    assert b"Available products" in response.data
    assert b"Portland cement" in response.data
    assert b"https://images.example.test/walk-in-cement.png" in response.data
    assert b"Add to sale" in response.data
    assert b"Out of stock" not in response.data
    assert b"Inactive product" not in response.data
    assert b"Other owner's product" not in response.data
    assert b'href="/owner/walk-in-sales" class="owner-nav-item is-active"' in response.data
    assert str(product_id).encode() in response.data
    assert search_response.status_code == 200
    assert b"Portland cement" in search_response.data
    assert b"Other owner's product" not in search_response.data


def test_walk_in_sales_hides_zero_measurement_abbreviation(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("walk-in-zero-unit-owner@example.com")
        unit = MeasurementUnit(
            unit_name="Zero abbreviation unit",
            abbreviation="0",
            measurement_type="count",
        )
        db.session.add(unit)
        db.session.flush()
        product = _create_product(owner.id, "ZERO-UNIT", "Test product", 2)
        product.measurement_unit_id = unit.unit_id
        owner_id = owner.id
        product_id = product.product_id
        db.session.commit()

    _login_as(client, owner_id)
    token = csrf_token_for(client)
    products_response = client.get("/owner/walk-in-sales")
    assert products_response.status_code == 200
    assert b"per 0" not in products_response.data
    assert b"<td>2 0</td>" not in products_response.data

    add_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "add_item",
            "product_id": str(product_id),
        },
    )
    sale_id = _sale_id_from_location(add_response.location)
    cart_response = client.get(f"/owner/walk-in-sales?sale_id={sale_id}")
    assert cart_response.status_code == 200
    assert b"per 0" not in cart_response.data

    complete_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "complete",
            "sale_id": str(sale_id),
            "payment_method": "cash",
            "amount_received": "100.00",
        },
    )
    assert complete_response.status_code == 302
    receipt_response = client.get(f"/owner/walk-in-sales?sale_id={sale_id}")
    assert receipt_response.status_code == 200
    assert b"<td>1 0</td>" not in receipt_response.data


def test_walk_in_quantity_can_increase_up_to_available_stock(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_owner("walk-in-quantity-owner@example.com")
        product = _create_product(owner.id, "CEM-998", "Cement", 998, "500.00")
        owner_id = owner.id
        product_id = product.product_id
        db.session.commit()

    _login_as(client, owner_id)
    token = csrf_token_for(client)
    sale_id = None
    for _ in range(3):
        data = {
            "csrf_token": token,
            "action": "add_item",
            "product_id": str(product_id),
        }
        if sale_id is not None:
            data["sale_id"] = str(sale_id)
        response = client.post("/owner/walk-in-sales", data=data)
        assert response.status_code == 302
        sale_id = _sale_id_from_location(response.location)

    with app.app_context():
        item_id = db.session.scalar(
            db.select(WalkInSaleItem.sale_item_id).where(
                WalkInSaleItem.sale_id == sale_id
            )
        )

    update_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "update_quantity",
            "sale_id": str(sale_id),
            "item_id": str(item_id),
            "quantity": "998",
        },
    )
    assert update_response.status_code == 302
    cart_response = client.get(f"/owner/walk-in-sales?sale_id={sale_id}")

    assert b'value="998" min="1" max="998"' in cart_response.data
    assert f'data-item-id="{item_id}"'.encode() in cart_response.data
    assert b"998 available" in cart_response.data
    assert b"per unit" in cart_response.data
    assert b"Save" in cart_response.data
    assert b"\xe2\x82\xb1499,000.00" in cart_response.data
    with app.app_context():
        product = db.session.get(Product, product_id)
        sale = db.session.get(WalkInSale, sale_id)
        item = db.session.scalar(
            db.select(WalkInSaleItem).where(WalkInSaleItem.sale_id == sale_id)
        )
        assert product.stock_quantity == 998
        assert sale.total_amount == Decimal("499000.00")
        assert item.quantity == 998


def test_walk_in_checkout_uses_current_quantity_and_enforces_stock(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("walk-in-current-quantity-owner@example.com")
        product = _create_product(owner.id, "CEM-CHECKOUT", "Cement", 5, "100.00")
        owner_id = owner.id
        product_id = product.product_id
        db.session.commit()

    _login_as(client, owner_id)
    token = csrf_token_for(client)
    add_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "add_item",
            "product_id": str(product_id),
        },
    )
    sale_id = _sale_id_from_location(add_response.location)

    with app.app_context():
        item_id = db.session.scalar(
            db.select(WalkInSaleItem.sale_item_id).where(
                WalkInSaleItem.sale_id == sale_id
            )
        )

    for quantity in ("0", "6"):
        invalid_response = client.post(
            "/owner/walk-in-sales",
            data={
                "csrf_token": token,
                "action": "complete",
                "sale_id": str(sale_id),
                "payment_method": "cash",
                "amount_received": "500.00",
                "cart_item_id": str(item_id),
                "cart_quantity": quantity,
            },
        )
        assert invalid_response.status_code == 302
        with app.app_context():
            sale = db.session.get(WalkInSale, sale_id)
            product = db.session.get(Product, product_id)
            item = db.session.get(WalkInSaleItem, item_id)
            assert sale.status == "unsaved"
            assert product.stock_quantity == 5
            assert item.quantity == 1

    complete_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "complete",
            "sale_id": str(sale_id),
            "payment_method": "cash",
            "amount_received": "500.00",
            "cart_item_id": str(item_id),
            "cart_quantity": "5",
        },
    )
    assert complete_response.status_code == 302

    with app.app_context():
        sale = db.session.get(WalkInSale, sale_id)
        product = db.session.get(Product, product_id)
        item = db.session.get(WalkInSaleItem, item_id)
        assert sale.status == "completed"
        assert sale.total_amount == Decimal("500.00")
        assert item.quantity == 5
        assert product.stock_quantity == 0


def test_walk_in_checkout_records_sale_and_deducts_stock_on_completion(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("walk-in-checkout-owner@example.com")
        product = _create_product(owner.id, "BOLT-01", "Bolt pack", 5, "500.00")
        owner_id = owner.id
        product_id = product.product_id
        db.session.commit()

    _login_as(client, owner_id)
    token = csrf_token_for(client)
    start_response = client.post(
        "/owner/walk-in-sales",
        data={"csrf_token": token, "action": "start"},
    )
    assert start_response.status_code == 302
    sale_id = _sale_id_from_location(start_response.location)

    with app.app_context():
        sale = db.session.get(WalkInSale, sale_id)
        product = db.session.get(Product, product_id)
        assert sale.status == "unsaved"
        assert sale.total_amount == Decimal("0.00")
        assert product.stock_quantity == 5

    add_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "add_item",
            "sale_id": str(sale_id),
            "product_id": str(product_id),
        },
    )
    assert add_response.status_code == 302
    cart_response = client.get(f"/owner/walk-in-sales?sale_id={sale_id}")
    assert b"Current transaction" in cart_response.data
    assert b"Bolt pack" in cart_response.data
    assert b"Complete sale" in cart_response.data
    assert b'data-unit-price="500.00"' in cart_response.data

    with app.app_context():
        item_id = db.session.scalar(
            db.select(WalkInSaleItem.sale_item_id).where(
                WalkInSaleItem.sale_id == sale_id
            )
        )
    update_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "update_quantity",
            "sale_id": str(sale_id),
            "item_id": str(item_id),
            "quantity": "2",
        },
    )
    assert update_response.status_code == 302
    with app.app_context():
        product = db.session.get(Product, product_id)
        sale = db.session.get(WalkInSale, sale_id)
        assert product.stock_quantity == 5
        assert sale.total_amount == Decimal("1000.00")

    updated_cart_response = client.get(f"/owner/walk-in-sales?sale_id={sale_id}")
    assert (
        'data-walk-in-total aria-live="polite">₱1,000.00'.encode()
        in updated_cart_response.data
    )
    complete_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "complete",
            "sale_id": str(sale_id),
            "customer_label": "Mia Ramos",
            "payment_method": "cash",
            "amount_received": "1250.00",
        },
    )
    assert complete_response.status_code == 302
    receipt_response = client.get(f"/owner/walk-in-sales?sale_id={sale_id}")
    assert receipt_response.status_code == 200
    assert b"Sale completed" in receipt_response.data
    assert b"Print receipt" in receipt_response.data
    assert b"Mia Ramos" in receipt_response.data
    reloaded_receipt_response = client.get(f"/owner/walk-in-sales?sale_id={sale_id}")
    assert reloaded_receipt_response.status_code == 200
    assert b"Receipt" in reloaded_receipt_response.data
    assert b"Mia Ramos" in reloaded_receipt_response.data

    with app.app_context():
        sale = db.session.get(WalkInSale, sale_id)
        product = db.session.get(Product, product_id)
        item = db.session.scalar(
            db.select(WalkInSaleItem).where(WalkInSaleItem.sale_id == sale_id)
        )
        movement = db.session.scalar(
            db.select(StockMovement).where(
                StockMovement.product_id == product_id,
                StockMovement.movement_reason == "Walk-in sale",
            )
        )
        assert sale.status == "completed"
        assert sale.customer_label == "Mia Ramos"
        assert sale.total_amount == Decimal("1000.00")
        assert sale.payment_method == "cash"
        assert sale.amount_received == Decimal("1250.00")
        assert sale.change_due == Decimal("250.00")
        assert item.quantity == 2
        assert product.stock_quantity == 3
        assert movement.quantity_change == -2
        assert sale.transaction_code in movement.reference_notes


def test_walk_in_non_cash_completion_and_cancelled_draft_preserve_stock(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("walk-in-noncash-owner@example.com")
        sold_product = _create_product(
            owner.id,
            "PIPE-01",
            "PVC pipe",
            3,
            "65.00",
        )
        cancelled_product = _create_product(
            owner.id,
            "WIRE-01",
            "Electrical wire",
            4,
            "125.00",
        )
        owner_id = owner.id
        sold_product_id = sold_product.product_id
        cancelled_product_id = cancelled_product.product_id
        db.session.commit()

    _login_as(client, owner_id)
    token = csrf_token_for(client)
    add_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "add_item",
            "product_id": str(sold_product_id),
        },
    )
    sale_id = _sale_id_from_location(add_response.location)
    complete_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "complete",
            "sale_id": str(sale_id),
            "payment_method": "gcash",
        },
    )
    assert complete_response.status_code == 302

    cancelled_add_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "add_item",
            "product_id": str(cancelled_product_id),
        },
    )
    cancelled_sale_id = _sale_id_from_location(cancelled_add_response.location)
    cancel_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "cancel",
            "sale_id": str(cancelled_sale_id),
        },
    )
    assert cancel_response.status_code == 302

    with app.app_context():
        sale = db.session.get(WalkInSale, sale_id)
        cancelled_sale = db.session.get(WalkInSale, cancelled_sale_id)
        sold_product = db.session.get(Product, sold_product_id)
        cancelled_product = db.session.get(Product, cancelled_product_id)
        assert sale.status == "completed"
        assert sale.payment_method == "gcash"
        assert sale.amount_received == Decimal("65.00")
        assert sale.change_due == Decimal("0.00")
        assert sold_product.stock_quantity == 2
        assert cancelled_sale.status == "cancelled"
        assert cancelled_product.stock_quantity == 4


def test_walk_in_sale_rejects_insufficient_payment_and_foreign_records(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("walk-in-validation-owner@example.com")
        other_owner = _create_owner("walk-in-validation-other@example.com")
        product = _create_product(owner.id, "NAIL-01", "Nail box", 4, "80.00")
        foreign_product = _create_product(
            other_owner.id,
            "FOREIGN-01",
            "Foreign product",
            4,
        )
        foreign_sale = WalkInSale(
            owner_id=other_owner.id,
            transaction_code="WIS-FOREIGN-001",
            status="unsaved",
        )
        db.session.add(foreign_sale)
        db.session.flush()
        owner_id = owner.id
        product_id = product.product_id
        foreign_product_id = foreign_product.product_id
        foreign_sale_id = foreign_sale.sale_id
        db.session.commit()

    _login_as(client, owner_id)
    token = csrf_token_for(client)
    assert client.get(
        f"/owner/walk-in-sales?sale_id={foreign_sale_id}"
    ).status_code == 404

    foreign_product_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "add_item",
            "product_id": str(foreign_product_id),
        },
    )
    assert foreign_product_response.status_code == 404

    add_response = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "add_item",
            "product_id": str(product_id),
        },
    )
    sale_id = _sale_id_from_location(add_response.location)
    insufficient_payment = client.post(
        "/owner/walk-in-sales",
        data={
            "csrf_token": token,
            "action": "complete",
            "sale_id": str(sale_id),
            "payment_method": "cash",
            "amount_received": "79.99",
        },
        follow_redirects=True,
    )

    assert insufficient_payment.status_code == 200
    assert b"Cash received must be a valid amount" in insufficient_payment.data
    with app.app_context():
        sale = db.session.get(WalkInSale, sale_id)
        product = db.session.get(Product, product_id)
        assert sale.status == "unsaved"
        assert product.stock_quantity == 4
        assert db.session.scalar(
            db.select(StockMovement.movement_id).where(
                StockMovement.product_id == product_id
            )
        ) is None
