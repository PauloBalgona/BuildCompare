from decimal import Decimal

from app.extensions import db
from app.models.catalog import PriceHistory
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email):
    owner = User(
        first_name="Price",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _create_product(owner_id, sku, name, price=Decimal("100.00")):
    product = Product(
        owner_id=owner_id,
        sku=sku,
        product_name=name,
        specification="Standard",
        retail_price=price,
        stock_quantity=10,
        low_stock_threshold=2,
        product_status="active",
    )
    db.session.add(product)
    return product


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def test_prices_page_is_owner_scoped_and_limits_preview(app, client):
    with app.app_context():
        owner = _create_owner("price-page-owner@example.com")
        other_owner = _create_owner("other-price-page-owner@example.com")
        products = [
            _create_product(owner.id, f"SKU-{index}", f"Owner product {index}")
            for index in range(7)
        ]
        foreign_product = _create_product(
            other_owner.id,
            "PRIVATE-PRICE",
            "Private product",
        )
        db.session.flush()
        db.session.add(
            PriceHistory(
                product_id=products[0].product_id,
                old_price=Decimal("90.00"),
                new_price=Decimal("100.00"),
                reason="Supplier update",
                changed_by_id=owner.id,
            )
        )
        db.session.add(
            PriceHistory(
                product_id=foreign_product.product_id,
                old_price=Decimal("90.00"),
                new_price=Decimal("100.00"),
                reason="Private record",
                changed_by_id=other_owner.id,
            )
        )
        owner_id = owner.id
        product_id = products[0].product_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/prices")

    assert response.status_code == 200
    assert b'href="/owner/prices" class="owner-nav-item is-active"' in response.data
    assert b"Priced products" in response.data
    assert b"Owner product" in response.data
    assert b"Private product" not in response.data
    assert b"Private record" not in response.data
    assert b"Showing 7 matching active products" not in response.data
    assert b'data-open-price-dialog' in response.data
    assert b'href="/owner/prices?update_price=1"' in response.data
    assert response.data.count(b"Edit price") == 5
    assert b"Price update history" in response.data
    assert b"Supplier update" in response.data
    update_response = client.get(f"/owner/prices?edit_price={product_id}")
    assert update_response.status_code == 200
    assert b"Update retail price" in update_response.data
    assert b"Current price" in update_response.data
    assert b"Save price change" in update_response.data
    assert b"Applies to new orders and quotations only" in update_response.data
    assert b'data-current-price="100.00"' in update_response.data
    assert "₱100.00".encode() in update_response.data
    open_response = client.get("/owner/prices?update_price=1")
    assert b'data-auto-open="true"' in open_response.data

    all_response = client.get("/owner/prices?view=all")
    assert all_response.status_code == 200
    assert b"Showing 7 matching active products" in all_response.data
    assert all_response.data.count(b"Edit price") == 7


def test_price_update_records_change_and_unchanged_price_does_not_add_record(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("price-update-owner@example.com")
        product = _create_product(owner.id, "PRICE-001", "Cement")
        db.session.commit()
        owner_id = owner.id
        product_id = product.product_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/prices",
        data={
            "csrf_token": token,
            "product_id": str(product_id),
            "retail_price": "125.50",
            "reason": "Supplier cost change",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        product = db.session.get(Product, product_id)
        records = db.session.scalars(
            db.select(PriceHistory).where(PriceHistory.product_id == product_id)
        ).all()
        assert product.retail_price == Decimal("125.50")
        assert len(records) == 1
        assert records[0].old_price == Decimal("100.00")
        assert records[0].new_price == Decimal("125.50")
        assert records[0].reason == "Supplier cost change"
        assert records[0].changed_by_id == owner_id

    unchanged_response = client.post(
        "/owner/prices",
        data={
            "csrf_token": token,
            "product_id": str(product_id),
            "retail_price": "125.50",
            "reason": "No actual change",
        },
    )
    assert unchanged_response.status_code == 302
    with app.app_context():
        assert db.session.scalar(
            db.select(db.func.count(PriceHistory.price_history_id)).where(
                PriceHistory.product_id == product_id
            )
        ) == 1


def test_product_edit_records_price_change(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_owner("price-product-edit-owner@example.com")
        product = _create_product(owner.id, "PRICE-EDIT", "Cement")
        db.session.commit()
        owner_id = owner.id
        product_id = product.product_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        f"/owner/products/{product_id}/edit",
        data={
            "csrf_token": token,
            "remove_image": "0",
            "sku": "PRICE-EDIT",
            "product_name": "Cement",
            "brand": "",
            "category_id": "",
            "classification_id": "",
            "specification": "Standard",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "110.00",
            "stock_quantity": "10",
            "low_stock_threshold": "2",
            "product_status": "active",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        history = db.session.scalar(
            db.select(PriceHistory).where(PriceHistory.product_id == product_id)
        )
        assert history is not None
        assert history.old_price == Decimal("100.00")
        assert history.new_price == Decimal("110.00")
        assert history.reason == "Updated from product details"
        assert history.changed_by_id == owner_id


def test_price_update_rejects_products_owned_by_another_store(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("price-scope-owner@example.com")
        other_owner = _create_owner("price-scope-other-owner@example.com")
        foreign_product = _create_product(
            other_owner.id,
            "PRIVATE-001",
            "Private product",
        )
        db.session.commit()
        owner_id = owner.id
        foreign_product_id = foreign_product.product_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/prices",
        data={
            "csrf_token": token,
            "product_id": str(foreign_product_id),
            "retail_price": "125.00",
            "reason": "Unauthorized change",
        },
    )

    assert response.status_code == 400
    assert b"Choose an active product from your store" in response.data
    with app.app_context():
        product = db.session.get(Product, foreign_product_id)
        assert product.retail_price == Decimal("100.00")
        assert db.session.scalar(
            db.select(db.func.count(PriceHistory.price_history_id))
        ) == 0


def test_update_price_modal_stays_on_prices_when_no_products_exist(app, client):
    with app.app_context():
        owner = _create_owner("empty-price-owner@example.com")
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/prices?update_price=1")

    assert response.status_code == 200
    assert response.request.path == "/owner/prices"
    assert b'data-auto-open="true"' in response.data
    assert b"There are no active products to update." in response.data
    assert b'href="/owner/products/new"' in response.data
    assert b"<button type=\"submit\" disabled>" in response.data
