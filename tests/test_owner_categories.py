from decimal import Decimal
from io import BytesIO

from PIL import Image

from app.extensions import db
from app.models.catalog import Classification, MeasurementUnit
from app.models.category import Category
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole
from app.routes import owner as owner_routes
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


def test_category_management_shows_owner_scoped_counts_and_shared_catalogs(
    app,
    client,
):
    with app.app_context():
        owner = _create_owner("categories-owner@example.com")
        other_owner = _create_owner("other-categories-owner@example.com")
        category = Category(
            owner_id=owner.id,
            category_name="Cement & masonry",
            image_url="uploads/categories/cement.png",
        )
        private_category = Category(
            owner_id=other_owner.id,
            category_name="Private category",
        )
        unit = MeasurementUnit(
            unit_name="Bag",
            abbreviation="bag",
            measurement_type="mass",
            conversion_value=Decimal("1.0000"),
        )
        unit.categories.append(category)
        classification = Classification(
            classification_name="Structural materials",
        )
        classification.categories.append(category)
        db.session.add_all([category, private_category, unit, classification])
        db.session.flush()
        db.session.add(
            Product(
                owner_id=owner.id,
                sku="CEM-100",
                product_name="Portland cement",
                category_id=category.category_id,
                classification_id=classification.classification_id,
                specification="40 kg bag",
                retail_price=Decimal("285.00"),
                stock_quantity=10,
                low_stock_threshold=2,
                product_status="active",
            )
        )
        db.session.commit()
        owner_id = owner.id

    _login_as(client, owner_id)
    response = client.get("/owner/categories")

    assert response.status_code == 200
    assert b"Category Management" in response.data
    assert b'href="/owner/categories" class="owner-nav-item is-active"' in response.data
    assert b"1 active categories" in response.data
    assert b"Cement &amp; masonry" in response.data
    assert b"/static/uploads/categories/cement.png" in response.data
    assert b"Private category" not in response.data
    assert b">1</td>" in response.data
    assert b"Bag" in response.data
    assert b"Structural materials" in response.data
    assert b"1 product" in b" ".join(response.data.split())

    filtered_response = client.get("/owner/categories?q=cement")
    assert filtered_response.status_code == 200
    assert b"Cement &amp; masonry" in filtered_response.data
    assert b"Private category" not in filtered_response.data


def test_owner_can_create_edit_and_search_categories(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_owner("category-crud-owner@example.com")
        other_owner = _create_owner("category-crud-other@example.com")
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
    open_form_response = client.get("/owner/catalog/category/new")
    assert open_form_response.status_code == 302
    assert open_form_response.location == "/owner/categories?add_category=1"
    form_response = client.get(open_form_response.location)
    assert form_response.status_code == 200
    assert form_response.request.path == "/owner/categories"
    assert b"Category Management" in form_response.data
    assert b"<dialog" in form_response.data
    assert b'data-auto-open="true"' in form_response.data
    assert b"<span>Product</span>" in form_response.data
    assert b"Quantity to add" in form_response.data
    assert b"categoryQuantityToAdd" not in form_response.data
    assert b"Upload Image" in form_response.data
    assert b"max 2 MB" in form_response.data
    assert b'placeholder="e.g. 1,200" readonly' in form_response.data
    assert b"Product/Listings count" in form_response.data

    create_response = client.post(
        "/owner/catalog/category/new",
        data={
            "csrf_token": token,
            "name": "Roofing",
            "description": "Roofing materials",
            "status": "active",
        },
    )

    assert create_response.status_code == 302
    with app.app_context():
        category = db.session.scalar(
            db.select(Category).where(
                Category.owner_id == owner_id,
                Category.category_name == "Roofing",
            )
        )
        assert category is not None
        category_id = category.category_id

    duplicate_response = client.post(
        "/owner/catalog/category/new",
        data={
            "csrf_token": token,
            "name": "roofing",
            "description": "",
            "status": "active",
        },
    )
    assert duplicate_response.status_code == 400
    assert b"already exists" in duplicate_response.data
    assert b"Category Management" in duplicate_response.data
    assert b'id="categoryDialog"' in duplicate_response.data
    assert b'data-catalog-dialog="category"' in duplicate_response.data
    assert b'data-auto-open="true"' in duplicate_response.data

    oversized_image_response = client.post(
        "/owner/catalog/category/new",
        data={
            "csrf_token": token,
            "name": "Oversized image category",
            "description": "",
            "status": "active",
            "image": (BytesIO(b"x" * (2 * 1024 * 1024 + 1)), "large.png"),
        },
        content_type="multipart/form-data",
    )
    assert oversized_image_response.status_code == 400
    assert b"no more than 2 MB" in oversized_image_response.data

    assert client.get(
        f"/owner/catalog/category/{foreign_category_id}/edit"
    ).status_code == 404

    edit_form_open_response = client.get(
        f"/owner/catalog/category/{category_id}/edit"
    )
    assert edit_form_open_response.status_code == 302
    assert edit_form_open_response.location == (
        f"/owner/categories?edit_category={category_id}"
    )
    edit_form_response = client.get(edit_form_open_response.location)
    assert edit_form_response.status_code == 200
    assert b'data-catalog-dialog="category"' in edit_form_response.data
    assert b'data-auto-open="true"' in edit_form_response.data
    assert b"Quantity to add" in edit_form_response.data
    assert b"categoryQuantityToAdd" not in edit_form_response.data

    update_response = client.post(
        f"/owner/catalog/category/{category_id}/edit",
        data={
            "csrf_token": token,
            "name": "Roofing & insulation",
            "description": "Roofing and insulation products",
            "status": "inactive",
        },
    )
    assert update_response.status_code == 302
    filtered_response = client.get("/owner/categories?q=insulation")
    assert b"Roofing &amp; insulation" in filtered_response.data
    assert b"Inactive" in filtered_response.data


def test_category_image_upload_uses_persistent_storage(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_owner("category-storage-owner@example.com")
        db.session.commit()
        owner_id = owner.id

    monkeypatch.setattr(
        owner_routes.product_image_storage,
        "upload_category_image",
        lambda _image: "supabase:categories/roofing.png",
    )
    image = BytesIO()
    Image.new("RGB", (4, 4), color="orange").save(image, format="PNG")
    image.seek(0)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/catalog/category/new",
        data={
            "csrf_token": csrf_token_for(client),
            "name": "Roofing",
            "description": "Roofing materials",
            "status": "active",
            "image": (image, "roofing.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 302
    with app.app_context():
        category = db.session.scalar(
            db.select(Category).where(
                Category.owner_id == owner_id,
                Category.category_name == "Roofing",
            )
        )
        assert category.image_url == "supabase:categories/roofing.png"

    category_page = client.get("/owner/categories")
    assert b'/product-images/categories/roofing.png' in category_page.data


def test_category_image_upload_failure_is_reported_without_creating_category(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_owner("category-storage-failure@example.com")
        db.session.commit()
        owner_id = owner.id

    def fail_upload(_image):
        raise ProductImageStorageError("Supabase upload failed.")

    monkeypatch.setattr(
        owner_routes.product_image_storage,
        "upload_category_image",
        fail_upload,
    )
    image = BytesIO()
    Image.new("RGB", (4, 4), color="orange").save(image, format="PNG")
    image.seek(0)
    _login_as(client, owner_id)
    response = client.post(
        "/owner/catalog/category/new",
        data={
            "csrf_token": csrf_token_for(client),
            "name": "Roofing",
            "description": "Roofing materials",
            "status": "active",
            "image": (image, "roofing.png"),
        },
        content_type="multipart/form-data",
    )

    assert response.status_code == 503
    assert b"Category image could not be uploaded" in response.data
    with app.app_context():
        assert db.session.scalar(
            db.select(Category.category_id).where(
                Category.owner_id == owner_id,
                Category.category_name == "Roofing",
            )
        ) is None


def test_owner_can_manage_shared_units_and_classifications(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("shared-catalog-owner@example.com")
        other_owner = _create_owner("shared-catalog-other-owner@example.com")
        category = Category(owner_id=owner.id, category_name="Finishes")
        second_category = Category(owner_id=owner.id, category_name="Electrical")
        other_owner_category = Category(
            owner_id=other_owner.id,
            category_name="Private finishes",
        )
        db.session.add_all([category, second_category, other_owner_category])
        db.session.commit()
        owner_id = owner.id
        category_id = category.category_id
        second_category_id = second_category.category_id
        other_owner_category_id = other_owner_category.category_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    unit_create_redirect = client.get("/owner/catalog/unit/new")
    assert unit_create_redirect.status_code == 302
    assert unit_create_redirect.location == "/owner/categories?add_unit=1"
    unit_create_page = client.get(unit_create_redirect.location)
    assert unit_create_page.request.path == "/owner/categories"
    assert b"Add Measurement Unit" in b" ".join(unit_create_page.data.split())

    classification_create_redirect = client.get(
        "/owner/catalog/classification/new"
    )
    assert classification_create_redirect.status_code == 302
    assert classification_create_redirect.location == (
        "/owner/categories?add_classification=1"
    )
    classification_create_page = client.get(
        classification_create_redirect.location
    )
    assert classification_create_page.request.path == "/owner/categories"
    assert b"Add Classification" in b" ".join(classification_create_page.data.split())
    assert b"Select one or more categories" in classification_create_page.data
    assert b"Finishes" in classification_create_page.data
    assert b"Private finishes" not in classification_create_page.data

    unit_response = client.post(
        "/owner/catalog/unit/new",
        data={
            "csrf_token": token,
            "name": "Piece",
            "abbreviation": "pc",
            "measurement_type": "count",
            "conversion_value": "1",
            "category_ids": [str(category_id)],
            "status": "active",
        },
    )
    classification_response = client.post(
        "/owner/catalog/classification/new",
        data={
            "csrf_token": token,
            "name": "Structural materials",
            "description": "Materials used in structural work.",
            "category_ids": [str(category_id)],
            "status": "active",
        },
    )

    assert unit_response.status_code == 302
    assert classification_response.status_code == 302
    category_response = client.get("/owner/categories")
    assert b"Piece" in category_response.data
    assert b"Structural materials" in category_response.data
    assert b'id="unitDialog"' in category_response.data
    assert b'id="classificationDialog"' in category_response.data
    with app.app_context():
        unit_id = db.session.scalar(
            db.select(MeasurementUnit.unit_id).where(
                MeasurementUnit.unit_name == "Piece"
            )
        )
        unit = db.session.get(MeasurementUnit, unit_id)
        assert {
            category.category_id for category in unit.categories
        } == {category_id}
        unit.categories.append(db.session.get(Category, other_owner_category_id))
        classification_id = db.session.scalar(
            db.select(Classification.classification_id).where(
                Classification.classification_name == "Structural materials"
            )
        )
        classification = db.session.get(Classification, classification_id)
        assert [category.category_id for category in classification.categories] == [
            category_id
        ]
        classification.categories.append(
            db.session.get(Category, other_owner_category_id)
        )
        db.session.commit()

    unit_edit_redirect = client.get(f"/owner/catalog/unit/{unit_id}/edit")
    assert unit_edit_redirect.status_code == 302
    assert unit_edit_redirect.location == f"/owner/categories?edit_unit={unit_id}"
    unit_edit_page = client.get(unit_edit_redirect.location)
    assert unit_edit_page.status_code == 200
    assert b'data-catalog-dialog="unit"' in unit_edit_page.data
    assert b'data-auto-open="true"' in unit_edit_page.data
    assert b'id="unitStatusToggle"' in unit_edit_page.data
    assert b"Applicable categories" in unit_edit_page.data
    assert (
        f'value="{category_id}" checked'.encode()
        in b" ".join(unit_edit_page.data.split())
    )
    assert b"Private finishes" not in unit_edit_page.data

    unit_update_response = client.post(
        f"/owner/catalog/unit/{unit_id}/edit",
        data={
            "csrf_token": token,
            "name": "Piece",
            "abbreviation": "pc",
            "measurement_type": "count",
            "conversion_value": "1",
            "category_ids": [str(second_category_id)],
            "status": "active",
        },
    )
    assert unit_update_response.status_code == 302
    with app.app_context():
        unit = db.session.get(MeasurementUnit, unit_id)
        assert {
            category.category_id for category in unit.categories
        } == {second_category_id, other_owner_category_id}

    classification_edit_redirect = client.get(
        f"/owner/catalog/classification/{classification_id}/edit"
    )
    assert classification_edit_redirect.status_code == 302
    assert classification_edit_redirect.location == (
        f"/owner/categories?edit_classification={classification_id}"
    )
    classification_edit_page = client.get(
        classification_edit_redirect.location
    )
    assert classification_edit_page.status_code == 200
    assert b'data-catalog-dialog="classification"' in classification_edit_page.data
    assert b"Structural materials" in classification_edit_page.data
    assert b"Private finishes" not in classification_edit_page.data
    assert (
        f'value="{category_id}" checked'.encode()
        in b" ".join(classification_edit_page.data.split())
    )
    classification_update_response = client.post(
        f"/owner/catalog/classification/{classification_id}/edit",
        data={
            "csrf_token": token,
            "name": "Structural materials",
            "description": "Materials used in structural work.",
            "category_ids": [str(second_category_id)],
            "status": "active",
        },
    )
    assert classification_update_response.status_code == 302
    with app.app_context():
        classification = db.session.get(Classification, classification_id)
        assert {
            category.category_id for category in classification.categories
        } == {second_category_id, other_owner_category_id}

    product_form_response = client.get("/owner/products/new")
    assert b"Piece" in product_form_response.data
    assert b"Structural materials" in product_form_response.data

    duplicate_unit_response = client.post(
        "/owner/catalog/unit/new",
        data={
            "csrf_token": token,
            "name": "piece",
            "abbreviation": "pc",
            "measurement_type": "count",
            "conversion_value": "1",
            "category_ids": [str(second_category_id)],
            "status": "active",
        },
    )
    invalid_unit_response = client.post(
        "/owner/catalog/unit/new",
        data={
            "csrf_token": token,
            "name": "Invalid unit",
            "abbreviation": "iu",
            "measurement_type": "count",
            "conversion_value": "0",
            "category_ids": [str(category_id)],
            "status": "active",
        },
    )
    assert duplicate_unit_response.status_code == 400
    assert b'data-catalog-dialog="unit"' in duplicate_unit_response.data
    assert b'data-auto-open="true"' in duplicate_unit_response.data
    assert invalid_unit_response.status_code == 400
    assert b"Conversion value must be positive" in invalid_unit_response.data
    assert b'data-catalog-dialog="unit"' in invalid_unit_response.data

    unit_without_categories = client.post(
        "/owner/catalog/unit/new",
        data={
            "csrf_token": token,
            "name": "Unassigned unit",
            "abbreviation": "uu",
            "measurement_type": "count",
            "conversion_value": "1",
            "status": "active",
        },
    )
    assert unit_without_categories.status_code == 400
    assert b"Select one or more categories" in unit_without_categories.data

    no_category_response = client.post(
        "/owner/catalog/classification/new",
        data={
            "csrf_token": token,
            "name": "Missing categories",
            "description": "",
            "status": "active",
        },
    )
    assert no_category_response.status_code == 400
    assert b"Select one or more categories" in no_category_response.data

    foreign_category_response = client.post(
        "/owner/catalog/classification/new",
        data={
            "csrf_token": token,
            "name": "Foreign category grouping",
            "description": "",
            "category_ids": [str(other_owner_category_id)],
            "status": "active",
        },
    )
    assert foreign_category_response.status_code == 400
    assert b"Choose categories that belong to your store" in foreign_category_response.data
    assert b'data-catalog-dialog="classification"' in foreign_category_response.data


def test_catalog_category_assignments_cannot_be_removed_while_in_use(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("catalog-category-guard@example.com")
        first_category = Category(owner_id=owner.id, category_name="First")
        second_category = Category(owner_id=owner.id, category_name="Second")
        unit = MeasurementUnit(
            unit_name="Shared piece",
            abbreviation="pc",
            measurement_type="count",
        )
        classification = Classification(classification_name="General materials")
        db.session.add_all(
            [first_category, second_category, unit, classification]
        )
        db.session.flush()
        unit.categories = [first_category, second_category]
        classification.categories = [first_category, second_category]
        product = Product(
            owner_id=owner.id,
            sku="MAPPED-CATALOG",
            product_name="Mapped catalog product",
            category_id=first_category.category_id,
            classification_id=classification.classification_id,
            measurement_unit_id=unit.unit_id,
            specification="Standard",
            retail_price=Decimal("1.00"),
            stock_quantity=1,
            low_stock_threshold=0,
            product_status="active",
        )
        db.session.add(product)
        db.session.commit()
        owner_id = owner.id
        unit_id = unit.unit_id
        classification_id = classification.classification_id
        first_category_id = first_category.category_id
        second_category_id = second_category.category_id

    _login_as(client, owner_id)
    token = csrf_token_for(client)
    unit_update = client.post(
        f"/owner/catalog/unit/{unit_id}/edit",
        data={
            "csrf_token": token,
            "name": "Shared piece",
            "abbreviation": "pc",
            "measurement_type": "count",
            "conversion_value": "1",
            "category_ids": [str(second_category_id)],
            "status": "active",
        },
    )
    classification_update = client.post(
        f"/owner/catalog/classification/{classification_id}/edit",
        data={
            "csrf_token": token,
            "name": "General materials",
            "description": "",
            "category_ids": [str(second_category_id)],
            "status": "active",
        },
    )

    assert unit_update.status_code == 400
    assert b"Cannot remove categories where products still use this measurement unit" in unit_update.data
    assert classification_update.status_code == 400
    assert b"Cannot remove categories where products still use this classification" in classification_update.data
    with app.app_context():
        unit = db.session.get(MeasurementUnit, unit_id)
        classification = db.session.get(Classification, classification_id)
        assert {category.category_id for category in unit.categories} == {
            first_category_id,
            second_category_id,
        }
        assert {category.category_id for category in classification.categories} == {
            first_category_id,
            second_category_id,
        }
