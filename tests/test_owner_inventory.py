from decimal import Decimal

from app.extensions import db
from app.models.catalog import StockMovement
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email):
    owner = User(
        first_name="Inventory",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _create_product(owner_id, sku, name, quantity=20, reorder_at=5):
    product = Product(
        owner_id=owner_id,
        sku=sku,
        product_name=name,
        specification="Standard",
        retail_price=Decimal("100.00"),
        stock_quantity=quantity,
        low_stock_threshold=reorder_at,
        product_status="active",
    )
    db.session.add(product)
    return product


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def test_inventory_page_is_owner_scoped_and_limits_preview(app, client):
    with app.app_context():
        owner = _create_owner("inventory-page-owner@example.com")
        other_owner = _create_owner("other-inventory-owner@example.com")
        products = [
            _create_product(
                owner.id,
                f"INV-{index}",
                f"Owner item {index}",
                quantity=0 if index == 0 else 3 if index == 1 else 20,
            )
            for index in range(7)
        ]
        _create_product(other_owner.id, "PRIVATE-INV", "Private stock", quantity=999)
        db.session.flush()
        db.session.add(
            StockMovement(
                product_id=products[2].product_id,
                quantity_change=4,
                movement_reason="Supplier delivery",
            )
        )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/inventory")

    assert response.status_code == 200
    assert b'href="/owner/inventory" class="owner-nav-item is-active"' in response.data
    assert b"Total products" in response.data
    assert b"Stock value" in response.data
    assert b"10,300.00" in response.data
    assert b"Private stock" not in response.data
    assert b"<strong>Owner item 5" not in response.data
    assert b"<strong>Owner item 6" not in response.data
    assert b"Supplier delivery" in response.data

    low_response = client.get("/owner/inventory?stock=low")
    assert low_response.status_code == 200
    assert b"<strong>Owner item 1" in low_response.data
    assert b"<strong>Owner item 0" not in low_response.data

    out_response = client.get("/owner/inventory?stock=out")
    assert out_response.status_code == 200
    assert b"<strong>Owner item 0" in out_response.data
    assert b"<strong>Owner item 1" not in out_response.data

    history_response = client.get("/owner/inventory?stock=history")
    assert history_response.status_code == 200
    assert b"Stock movement history" in history_response.data

    all_response = client.get("/owner/inventory?view=all")
    assert all_response.status_code == 200
    assert b"<strong>Owner item 5" in all_response.data
    assert b"<strong>Owner item 6" in all_response.data


def test_add_stock_modal_matches_fields_and_defaults_product(app, client):
    with app.app_context():
        owner = _create_owner("inventory-modal-owner@example.com")
        product = _create_product(owner.id, "INV-MODAL", "Marine plywood", 8, 15)
        db.session.commit()
        owner_id = owner.id
        product_id = product.product_id

    _login_as(client, owner_id)
    page_response = client.get("/owner/inventory")
    response = client.get("/owner/inventory?add_stock=1")

    assert page_response.status_code == 200
    assert b'data-auto-open="false"' in page_response.data
    assert b'data-current-quantity="8"' in page_response.data
    assert b'data-reorder-threshold="15"' in page_response.data
    assert b">8<" in page_response.data
    assert b">15<" in page_response.data
    assert response.status_code == 200
    assert b'data-auto-open="true"' in response.data
    assert b"Current quantity" in response.data
    assert b"Quantity to add" in response.data
    assert b"Reorder threshold" in response.data
    assert b"Movement reason" in response.data
    assert b"Reference / notes" in response.data
    assert b"Record stock movement" in response.data
    assert f'value="{product_id}"'.encode() in response.data
    assert b'data-current-quantity="8"' in response.data
    assert b'data-reorder-threshold="15"' in response.data
    assert b">8<" in response.data
    assert b">15<" in response.data


def test_add_stock_updates_product_and_records_related_movement(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("inventory-add-owner@example.com")
        product = _create_product(owner.id, "INV-ADD", "Cement", quantity=8)
        db.session.commit()
        owner_id = owner.id
        product_id = product.product_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/inventory",
        data={
            "csrf_token": token,
            "product_id": str(product_id),
            "quantity": "12",
            "reason": "Supplier delivery",
            "reference_notes": "PO-INV-001",
        },
    )

    assert response.status_code == 302
    with app.app_context():
        product = db.session.get(Product, product_id)
        movement = db.session.scalar(
            db.select(StockMovement).where(
                StockMovement.product_id == product_id
            )
        )
        assert product.stock_quantity == 20
        assert movement is not None
        assert movement.movement_id is not None
        assert movement.product_id == product.product_id
        assert movement.product.product_id == product.product_id
        assert movement.quantity_change == 12
        assert movement.movement_reason == "Supplier delivery"
        assert movement.reference_notes == "PO-INV-001"
        assert (
            next(iter(StockMovement.__table__.c.product_id.foreign_keys))
            .target_fullname
            == "products.product_id"
        )


def test_product_creation_and_edit_record_initial_and_adjusted_stock(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("inventory-product-form-owner@example.com")
        owner_id = owner.id
        db.session.commit()

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    create_response = client.post(
        "/owner/products/new",
        data={
            "csrf_token": token,
            "sku": "INV-FORM-001",
            "product_name": "Opening stock cement",
            "brand": "",
            "category_id": "",
            "classification_id": "",
            "specification": "40 kg",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "100.00",
            "stock_quantity": "6",
            "low_stock_threshold": "2",
            "product_status": "active",
        },
    )

    assert create_response.status_code == 302
    with app.app_context():
        product = db.session.scalar(
            db.select(Product).where(Product.sku == "INV-FORM-001")
        )
        assert product is not None
        product_id = product.product_id

    edit_response = client.post(
        f"/owner/products/{product_id}/edit",
        data={
            "csrf_token": token,
            "remove_image": "0",
            "sku": "INV-FORM-001",
            "product_name": "Opening stock cement",
            "brand": "",
            "category_id": "",
            "classification_id": "",
            "specification": "40 kg",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "100.00",
            "stock_quantity": "9",
            "low_stock_threshold": "2",
            "product_status": "active",
        },
    )

    assert edit_response.status_code == 302
    with app.app_context():
        movements = db.session.scalars(
            db.select(StockMovement)
            .where(StockMovement.product_id == product_id)
            .order_by(StockMovement.movement_id)
        ).all()
        assert [
            (movement.quantity_change, movement.movement_reason)
            for movement in movements
        ] == [
            (6, "Initial stock"),
            (3, "Updated from product details"),
        ]


def test_add_stock_rejects_products_owned_by_another_store(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("inventory-scope-owner@example.com")
        other_owner = _create_owner("inventory-scope-other@example.com")
        foreign_product = _create_product(
            other_owner.id,
            "PRIVATE-STOCK",
            "Foreign product",
            quantity=7,
        )
        db.session.commit()
        owner_id = owner.id
        foreign_product_id = foreign_product.product_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/inventory",
        data={
            "csrf_token": token,
            "product_id": str(foreign_product_id),
            "quantity": "5",
            "reason": "Unauthorized stock",
        },
    )

    assert response.status_code == 400
    assert b"Choose an active product from your store" in response.data
    with app.app_context():
        product = db.session.get(Product, foreign_product_id)
        assert product.stock_quantity == 7
        assert db.session.scalar(
            db.select(db.func.count(StockMovement.movement_id))
        ) == 0


def test_add_stock_modal_stays_on_inventory_when_no_products_exist(app, client):
    with app.app_context():
        owner = _create_owner("empty-inventory-owner@example.com")
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/inventory?add_stock=1")

    assert response.status_code == 200
    assert response.request.path == "/owner/inventory"
    assert b'data-auto-open="true"' in response.data
    assert b"There are no active products to stock." in response.data
    assert b'href="/owner/products/new"' in response.data
    assert b"<button type=\"submit\" disabled>" in response.data
