from datetime import datetime, timezone
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

from flask import render_template
from PIL import Image

from app.extensions import db
from app.models.category import Category
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole
from app.routes import owner as owner_routes
from app.routes.owner import _product_search_filter
from app.services.product_image_storage import ProductImageStorageError


def _create_owner(email):
    owner = User(
        first_name="Store",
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


def _create_product(owner_id, sku, name, category_id=None, status="active"):
    product = Product(
        owner_id=owner_id,
        sku=sku,
        product_name=name,
        category_id=category_id,
        specification="40 kg",
        retail_price=Decimal("285.00"),
        stock_quantity=12,
        low_stock_threshold=5,
        product_status=status,
    )
    db.session.add(product)
    return product


def _product_update_data(token, **overrides):
    data = {
        "csrf_token": token,
        "remove_image": "0",
        "sku": "CEM-EDIT",
        "product_name": "Updated Portland cement",
        "brand": "BuildCo",
        "category_id": "",
        "classification_id": "",
        "specification": "40 kg bag",
        "measurement_unit_id": "",
        "description": "Updated description",
        "retail_price": "310.00",
        "stock_quantity": "80",
        "low_stock_threshold": "10",
        "product_status": "active",
    }
    data.update(overrides)
    return data


def test_products_page_is_owner_scoped_searchable_and_paginated(app, client):
    with app.app_context():
        owner = _create_owner("products-owner@example.com")
        other_owner = _create_owner("other-products-owner@example.com")
        category = Category(owner_id=owner.id, category_name="Cement & masonry")
        db.session.add(category)
        db.session.flush()
        for index in range(9):
            product = _create_product(
                owner.id,
                f"CEM-{index:02d}",
                f"Portland cement {index}",
                category.category_id,
            )
            if index == 8:
                product.image_url = "https://images.example.test/cement.png"
        category.image_url = "uploads/categories/cement.png"
        _create_product(other_owner.id, "SECRET-1", "Private cement")
        owner_id = owner.id
        category_id = category.category_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/products")

    assert response.status_code == 200
    assert response.data.count(b'class="owner-sidebar"') == 1
    assert response.data.count(b'class="owner-topbar"') == 1
    assert b'href="/owner/products" class="owner-nav-item is-active"' in response.data
    assert b"All products <span>9</span>" in response.data
    assert b"Portland cement 8" in response.data
    assert b"https://images.example.test/cement.png" in response.data
    assert b"/static/uploads/categories/cement.png" in response.data
    assert b"Portland cement 0" not in response.data
    assert b"Private cement" not in response.data
    assert b"Showing 1\xe2\x80\x937 of 9 products" in response.data
    with app.app_context():
        statement = db.select(Product.product_id).where(
            Product.owner_id == owner_id,
            _product_search_filter(owner_id, "Portland"),
        )
        compiled_statement = statement.compile(
            dialect=db.engine.dialect,
            compile_kwargs={"literal_binds": True},
        )
        query_plan = db.session.connection().exec_driver_sql(
            f"EXPLAIN QUERY PLAN {compiled_statement}"
        ).all()
    query_details = [row[3] for row in query_plan]
    for field in ("product_name", "sku", "brand", "specification"):
        assert any(
            f"ix_products_owner_search_{field}" in detail
            for detail in query_details
        )
    assert not any(detail.startswith("SCAN products") for detail in query_details)

    filtered_response = client.get(
        f"/owner/products?q=CEM-08&category={category_id}"
    )
    assert filtered_response.status_code == 200
    assert b"Portland cement 8" in filtered_response.data
    assert b"Portland cement 7" not in filtered_response.data


def test_product_catalog_has_product_specific_delete_confirmation(app, client):
    with app.app_context():
        owner = _create_owner("delete-dialog-owner@example.com")
        product = _create_product(owner.id, "CEM-DELETE", "Portland cement")
        product.brand = "Republic"
        product.image_url = "uploads/products/portland-cement.png"
        db.session.commit()
        owner_id = owner.id
        product_id = product.product_id

    _login_as(client, owner_id)
    response = client.get("/owner/products")

    assert response.status_code == 200
    assert b'<dialog' in response.data
    assert b"Delete product" in response.data
    assert b"This product will be removed from your active catalog." in response.data
    assert (
        f'data-delete-url="/owner/products/{product_id}/delete"'.encode()
        in response.data
    )
    assert b'data-product-name="Portland cement"' in response.data
    assert b'data-brand="Republic"' in response.data
    assert b'data-sku="CEM-DELETE"' in response.data
    assert b'data-image="/static/uploads/products/portland-cement.png"' in response.data
    assert b"product-placeholder.svg" in response.data
    assert b"return confirm(" not in response.data


def test_product_create_validates_sku_and_owner_category(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_owner("create-owner@example.com")
        other_owner = _create_owner("foreign-owner@example.com")
        foreign_category = Category(
            owner_id=other_owner.id,
            category_name="Foreign category",
        )
        db.session.add(foreign_category)
        db.session.commit()
        owner_id = owner.id
        foreign_category_id = foreign_category.category_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/products/new",
        data={
            "csrf_token": token,
            "sku": "new-001",
            "product_name": "Portland Cement",
            "brand": "BuildCo",
            "category_id": str(foreign_category_id),
            "specification": "40 kg",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "285.00",
            "stock_quantity": "12",
            "low_stock_threshold": "5",
            "product_status": "active",
        },
    )

    assert response.status_code == 400
    assert b"active category belonging to your store" in response.data
    with app.app_context():
        assert db.session.scalar(
            db.select(Product.product_id).where(Product.sku == "NEW-001")
        ) is None


def test_product_create_saves_validated_catalog_data(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_owner("valid-create-owner@example.com")
        category = Category(owner_id=owner.id, category_name="Cement")
        db.session.add(category)
        db.session.commit()
        owner_id = owner.id
        category_id = category.category_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/products/new",
        data={
            "csrf_token": token,
            "sku": "cem-001",
            "product_name": "Portland Cement",
            "brand": "BuildCo",
            "category_id": str(category_id),
            "specification": "40 kg",
            "measurement_unit_id": "",
            "description": "General purpose cement",
            "retail_price": "285.00",
            "stock_quantity": "12",
            "low_stock_threshold": "5",
            "product_status": "active",
        },
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/owner/products")
    with app.app_context():
        product = db.session.scalar(
            db.select(Product).where(Product.owner_id == owner_id, Product.sku == "CEM-001")
        )
        assert product is not None
        assert product.product_name == "Portland Cement"
        assert product.category_id == category_id
        assert product.retail_price == Decimal("285.00")


def test_product_form_submits_image_controls_from_preview_column(app, client):
    with app.app_context():
        owner = _create_owner("product-image-form-owner@example.com")
        product = _create_product(owner.id, "IMG-001", "Image test product")
        db.session.flush()
        owner_id = owner.id
        product_id = product.product_id
        db.session.commit()

    _login_as(client, owner_id)
    create_response = client.get("/owner/products/new")
    edit_response = client.get(f"/owner/products/{product_id}/edit")

    for response in (create_response, edit_response):
        assert response.status_code == 200
        form_start = response.data.index(b'<form id="ownerProductForm"')
        form_end = response.data.index(b"</form>", form_start)
        for control_id in (b'id="productImageInput"', b'id="removeProductImage"'):
            control_position = response.data.index(control_id)
            assert form_start < control_position < form_end
        assert b'form="ownerProductForm"' not in response.data


def test_product_create_generates_optional_sku_and_saves_valid_image(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_owner("generated-sku-owner@example.com")
        db.session.commit()
        owner_id = owner.id
    monkeypatch.setattr(
        owner_routes,
        "_save_product_image",
        lambda image: "supabase:products/generated.png",
    )

    image = BytesIO()
    Image.new("RGB", (4, 4), color="blue").save(image, format="PNG")
    image.seek(0)
    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/products/new",
        data={
            "csrf_token": token,
            "sku": "",
            "product_name": "Blue aggregate",
            "brand": "",
            "category_id": "",
            "classification_id": "",
            "specification": "4 mm",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "125.00",
            "stock_quantity": "8",
            "low_stock_threshold": "",
            "product_status": "active",
            "image": (image, "aggregate.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    with app.app_context():
        product = db.session.scalar(
            db.select(Product).where(
                Product.owner_id == owner_id,
                Product.product_name == "Blue aggregate",
            )
        )
        assert product is not None
        assert product.sku.startswith(f"BC-{owner_id}-")
        assert product.image_url == "supabase:products/generated.png"
        assert product.low_stock_threshold == 10
    app.config.update(
        SUPABASE_URL="https://example.supabase.co",
        SUPABASE_STORAGE_BUCKET="product-images",
    )
    list_response = client.get("/owner/products")
    assert list_response.status_code == 200
    assert (
        b"https://example.supabase.co/storage/v1/object/public/"
        b"product-images/products/generated.png"
    ) in list_response.data


def test_missing_legacy_product_image_serves_fallback(app, client, caplog):
    response = client.get("/static/uploads/products/missing.png")

    assert response.status_code == 200
    assert response.mimetype == "image/svg+xml"
    assert b"Product image unavailable" in response.data
    assert "Legacy product image missing" in caplog.text
    assert client.get("/static/images/bc-logo.png").status_code == 200


def test_marketplace_builds_static_urls_for_relative_uploaded_images(app):
    app.config["SUPABASE_URL"] = "https://example.supabase.co"
    app.config["SUPABASE_STORAGE_BUCKET"] = "product-images"
    with app.test_request_context("/"):
        html = render_template(
            "pages/landing.html",
            categories=[
                SimpleNamespace(
                    id=1,
                    name="Cement",
                    image_url="uploads/categories/cement.png",
                )
            ],
            popular_materials=[
                SimpleNamespace(
                    name="Portland cement",
                    image_url="supabase:products/cement.png",
                    category_name="Cement",
                    spec_label="40 kg",
                    price_label="",
                    stores_label="",
                )
            ],
            featured_stores=[],
            customer_dashboard=False,
        )

    assert 'src="/static/uploads/categories/cement.png"' in html
    assert (
        'src="https://example.supabase.co/storage/v1/object/public/'
        'product-images/products/cement.png"'
    ) in html


def test_product_create_rejects_invalid_image(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_owner("invalid-image-owner@example.com")
        db.session.commit()
        owner_id = owner.id
    token = csrf_token_for(client)
    _login_as(client, owner_id)

    response = client.post(
        "/owner/products/new",
        data={
            "csrf_token": token,
            "sku": "",
            "product_name": "Invalid upload",
            "brand": "",
            "category_id": "",
            "classification_id": "",
            "specification": "1 unit",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "1.00",
            "stock_quantity": "1",
            "low_stock_threshold": "0",
            "product_status": "active",
            "image": (BytesIO(b"not an image"), "invalid.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 400
    assert b"Product image is invalid" in response.data
    with app.app_context():
        assert db.session.scalar(
            db.select(Product.product_id).where(
                Product.owner_id == owner_id,
                Product.product_name == "Invalid upload",
            )
        ) is None


def test_product_create_reports_supabase_upload_failure(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_owner("storage-failure-owner@example.com")
        db.session.commit()
        owner_id = owner.id

    def fail_upload(_image):
        raise ProductImageStorageError("Supabase upload failed.")

    monkeypatch.setattr(owner_routes, "_save_product_image", fail_upload)

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    image = BytesIO()
    Image.new("RGB", (4, 4), color="blue").save(image, format="PNG")
    image.seek(0)
    response = client.post(
        "/owner/products/new",
        data={
            "csrf_token": token,
            "sku": "",
            "product_name": "Storage failure product",
            "brand": "",
            "category_id": "",
            "classification_id": "",
            "specification": "4 mm",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "125.00",
            "stock_quantity": "8",
            "low_stock_threshold": "",
            "product_status": "active",
            "image": (image, "aggregate.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 503
    assert b"Product image upload failed" in response.data
    with app.app_context():
        assert db.session.scalar(
            db.select(Product.product_id).where(
                Product.owner_id == owner_id,
                Product.product_name == "Storage failure product",
            )
        ) is None


def test_edit_product_form_shows_image_actions_and_local_update_time(
    app,
    client,
):
    with app.app_context():
        owner = _create_owner("edit-form-owner@example.com")
        product = _create_product(owner.id, "CEM-EDIT", "Portland cement")
        product.image_url = "supabase:products/portland.png"
        product.updated_at = datetime(2026, 11, 28, 2, 14, tzinfo=timezone.utc)
        db.session.commit()
        app.config["SUPABASE_URL"] = "https://example.supabase.co"
        app.config["SUPABASE_STORAGE_BUCKET"] = "product-images"
        owner_id = owner.id
        product_id = product.product_id

    _login_as(client, owner_id)
    response = client.get(f"/owner/products/{product_id}/edit")

    assert response.status_code == 200
    assert b"Current product photo" in response.data
    assert b"Replace image" in response.data
    assert (
        b'src="https://example.supabase.co/storage/v1/object/public/'
        b'product-images/products/portland.png"'
    ) in response.data
    assert b"product-placeholder.svg" in response.data
    assert b"Last updated 28 Nov 2026, 10:14 AM" in response.data


def test_product_edit_removes_image_after_successful_update(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_owner("remove-image-owner@example.com")
        product = _create_product(owner.id, "CEM-REMOVE", "Portland cement")
        product.image_url = "supabase:products/current.png"
        db.session.add(product)
        db.session.commit()
        owner_id = owner.id
        product_id = product.product_id
    deleted_images = []
    monkeypatch.setattr(
        owner_routes.product_image_storage,
        "delete_product_image",
        deleted_images.append,
    )

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        f"/owner/products/{product_id}/edit",
        data=_product_update_data(token, remove_image="1"),
    )

    assert response.status_code == 302
    assert deleted_images == ["supabase:products/current.png"]
    with app.app_context():
        product = db.session.get(Product, product_id)
        assert product.image_url is None
        assert product.product_name == "Updated Portland cement"


def test_product_edit_replaces_image_and_cleans_up_old_file(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_owner("replace-image-owner@example.com")
        product = _create_product(owner.id, "CEM-REPLACE", "Portland cement")
        product.image_url = "supabase:products/current.png"
        db.session.add(product)
        db.session.commit()
        owner_id = owner.id
        product_id = product.product_id
    deleted_images = []
    monkeypatch.setattr(
        owner_routes,
        "_save_product_image",
        lambda image: "supabase:products/replacement.png",
    )
    monkeypatch.setattr(
        owner_routes.product_image_storage,
        "delete_product_image",
        deleted_images.append,
    )
    new_image = BytesIO()
    Image.new("RGB", (4, 4), color="red").save(new_image, format="PNG")
    new_image.seek(0)

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        f"/owner/products/{product_id}/edit",
        data=_product_update_data(
            token,
            image=(new_image, "replacement.png"),
        ),
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    assert deleted_images == ["supabase:products/current.png"]
    with app.app_context():
        product = db.session.get(Product, product_id)
        assert product.image_url == "supabase:products/replacement.png"


def test_product_create_rejects_duplicate_sku_and_fractional_cents(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("duplicate-owner@example.com")
        _create_product(owner.id, "CEM-004", "Existing cement")
        db.session.commit()
        owner_id = owner.id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    form_data = {
        "csrf_token": token,
        "sku": "cem-004",
        "product_name": "Another cement",
        "brand": "",
        "category_id": "",
        "specification": "40 kg",
        "measurement_unit_id": "",
        "description": "",
        "retail_price": "285.00",
        "stock_quantity": "12",
        "low_stock_threshold": "5",
        "product_status": "active",
    }

    duplicate_response = client.post("/owner/products/new", data=form_data)
    assert duplicate_response.status_code == 400
    assert b"SKU is already used" in duplicate_response.data

    form_data["sku"] = "CEM-005"
    form_data["retail_price"] = "285.001"
    price_response = client.post("/owner/products/new", data=form_data)
    assert price_response.status_code == 400
    assert b"at most 2 decimal places" in price_response.data


def test_product_update_and_deactivate_preserve_owner_scope(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("manage-owner@example.com")
        other_owner = _create_owner("manage-other-owner@example.com")
        product = _create_product(owner.id, "CEM-002", "Original cement")
        foreign_product = _create_product(
            other_owner.id,
            "CEM-003",
            "Foreign cement",
        )
        db.session.commit()
        owner_id = owner.id
        product_id = product.product_id
        foreign_product_id = foreign_product.product_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    assert client.get(f"/owner/products/{foreign_product_id}/edit").status_code == 404

    update_response = client.post(
        f"/owner/products/{product_id}/edit",
        data={
            "csrf_token": token,
            "sku": "CEM-002",
            "product_name": "Updated cement",
            "brand": "",
            "category_id": "",
            "specification": "50 kg",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "310.00",
            "stock_quantity": "8",
            "low_stock_threshold": "4",
            "product_status": "active",
        },
    )
    assert update_response.status_code == 302

    delete_response = client.post(
        f"/owner/products/{product_id}/delete",
        data={"csrf_token": token},
    )
    assert delete_response.status_code == 302
    assert client.get("/owner/products").status_code == 200
    assert b"Updated cement" not in client.get("/owner/products").data
    assert b"Updated cement" in client.get("/owner/products?status=inactive").data
    with app.app_context():
        product = db.session.get(Product, product_id)
        assert product.product_status == "inactive"
        assert product.product_name == "Updated cement"

