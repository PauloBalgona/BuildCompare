import re
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from urllib.parse import parse_qs, urlsplit

from openpyxl import Workbook
from sqlalchemy.dialects import postgresql

from app.extensions import db
from app.models.catalog import MeasurementUnit
from app.models.comparison import CustomerComparisonItem, CustomerComparisonList
from app.models.product import Product
from app.models.quotations import Quotation
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.routes.main import _canvass_catalog_categories_statement


def _create_customer(email):
    customer = User(
        first_name="Canvass",
        last_name="Customer",
        email=email,
        role=UserRole.CUSTOMER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    customer.set_password("Password123!")
    db.session.add(customer)
    db.session.commit()
    return customer


def _create_store_product(email, unit_id):
    owner = User(
        first_name="Verified",
        last_name="Hardware",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
        verified_at=datetime.now(UTC),
        store_name="Verified Hardware",
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    db.session.add(
        StoreDetails(
            owner_id=owner.id,
            store_name="Verified Hardware",
            street_address="1 Main Street",
            city_municipality="Quezon City",
            province="Metro Manila",
            phone_number="09123456789",
            email_address=email,
        )
    )
    product = Product(
        owner_id=owner.id,
        sku="CANVASS-CEMENT",
        product_name="Portland Cement",
        brand="Eagle",
        specification="Type 1, 40 kg",
        retail_price=Decimal("120.00"),
        stock_quantity=20,
        low_stock_threshold=5,
        measurement_unit_id=unit_id,
        product_status="active",
    )
    db.session.add(product)
    db.session.commit()
    return owner.id, product.product_id


def _login(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def _csrf_token(response):
    match = re.search(
        rb'name="csrf_token"[^>]*value="([^"]+)"',
        response.data,
    )
    assert match is not None
    return match.group(1).decode()


def _create_canvass(client, *, name="Home renovation"):
    page = client.get("/customer/canvass")
    response = client.post(
        "/customer/canvass/new",
        data={
            "csrf_token": _csrf_token(page),
            "project_name": name,
            "project_location": "Quezon City",
            "project_description": "First phase materials",
            "target_date": "2027-01-15",
        },
    )
    assert response.status_code == 302
    return int(parse_qs(urlsplit(response.headers["Location"]).query)["list_id"][0])


def test_canvass_category_query_is_postgresql_compatible(app):
    with app.app_context():
        statement = _canvass_catalog_categories_statement()

    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "SELECT DISTINCT" in sql
    assert "ORDER BY lower(" in sql
    assert sql.index("ORDER BY") > sql.index("FROM (SELECT DISTINCT")


def test_canvass_create_add_update_and_request_quotation(app, client):
    with app.app_context():
        customer = _create_customer("canvass-workflow@example.com")
        customer_id = customer.id
        unit = MeasurementUnit(
            unit_name="Bags",
            abbreviation="bag",
            measurement_type="Count",
        )
        db.session.add(unit)
        db.session.commit()
        unit_id = unit.unit_id
        store_id, product_id = _create_store_product(
            "canvass-store@example.com",
            unit_id,
        )

    _login(client, customer_id)
    list_id = _create_canvass(client)
    list_response = client.get(f"/customer/canvass?list_id={list_id}")
    assert list_response.status_code == 200
    assert b"Home renovation" in list_response.data
    assert b"Quezon City" in list_response.data
    assert b"Import a list" in list_response.data

    catalog_response = client.get(f"/customer/canvass/{list_id}/materials")
    assert catalog_response.status_code == 200
    assert b"Portland Cement" in catalog_response.data
    add_response = client.post(
        f"/customer/canvass/{list_id}/materials",
        data={
            "csrf_token": _csrf_token(catalog_response),
            "product_ids": str(product_id),
            f"quantity_{product_id}": "5",
        },
    )
    assert add_response.status_code == 302

    with app.app_context():
        canvass_list = db.session.get(CustomerComparisonList, list_id)
        item = canvass_list.items[0]
        item_id = item.item_id
        assert canvass_list.project_location == "Quezon City"
        assert canvass_list.project_description == "First phase materials"
        assert canvass_list.target_date.isoformat() == "2027-01-15"
        assert item.product_id == product_id
        assert item.quantity == 5

    list_response = client.get(f"/customer/canvass?list_id={list_id}")
    update_response = client.post(
        f"/customer/canvass/{list_id}/update",
        data={
            "csrf_token": _csrf_token(list_response),
            "project_description": "Updated phase one note",
            f"quantity_{item_id}": "6",
        },
    )
    assert update_response.status_code == 302

    comparison_response = client.get(f"/compare-prices?list_id={list_id}")
    assert comparison_response.status_code == 200
    assert b"Portland Cement" in comparison_response.data
    assert b"open_quote=1" in list_response.data
    quote_response = client.post(
        f"/compare-prices/lists/{list_id}/request-quotation",
        data={
            "csrf_token": _csrf_token(comparison_response),
            "store_id": str(store_id),
            "fulfillment_method": "pickup",
        },
    )
    assert quote_response.status_code == 302
    with app.app_context():
        quotation = db.session.scalar(
            db.select(Quotation).where(Quotation.customer_id == customer_id)
        )
        assert quotation is not None
        assert quotation.project_name == "Home renovation"
        assert quotation.subtotal == Decimal("720.00")
        assert quotation.items[0].quantity == 6

    list_response = client.get(f"/customer/canvass?list_id={list_id}")
    delete_response = client.post(
        f"/customer/canvass/{list_id}/items/{item_id}/delete",
        data={"csrf_token": _csrf_token(list_response)},
    )
    assert delete_response.status_code == 302
    with app.app_context():
        canvass_list = db.session.get(CustomerComparisonList, list_id)
        assert canvass_list.items == []


def test_material_card_creates_canvass_with_selected_product(app, client):
    with app.app_context():
        customer = _create_customer("canvass-card-new@example.com")
        customer_id = customer.id
        unit = MeasurementUnit(
            unit_name="Bags",
            abbreviation="bag",
            measurement_type="Count",
        )
        db.session.add(unit)
        db.session.commit()
        _, product_id = _create_store_product(
            "canvass-card-new-store@example.com",
            unit.unit_id,
        )

    _login(client, customer_id)
    materials_response = client.get("/materials")
    assert materials_response.status_code == 200
    assert (
        f'href="/customer/canvass?add_product_id={product_id}"'.encode()
        in materials_response.data
    )
    assert b"Canvass list" in materials_response.data
    assert b"Canvass is coming soon" not in materials_response.data

    canvass_response = client.get(
        f"/customer/canvass?add_product_id={product_id}"
    )
    assert canvass_response.status_code == 200
    assert b"will be added to this canvass" in canvass_response.data
    create_response = client.post(
        "/customer/canvass/new",
        data={
            "csrf_token": _csrf_token(canvass_response),
            "project_name": "Kitchen renovation",
            "project_location": "Quezon City",
            "project_description": "",
            "target_date": "",
            "pending_product_id": str(product_id),
        },
    )
    assert create_response.status_code == 302
    list_id = int(
        parse_qs(urlsplit(create_response.headers["Location"]).query)["list_id"][0]
    )
    with app.app_context():
        canvass_list = db.session.get(CustomerComparisonList, list_id)
        assert len(canvass_list.items) == 1
        assert canvass_list.items[0].product_id == product_id
        assert canvass_list.items[0].quantity == 1


def test_material_card_adds_to_the_selected_existing_canvass(app, client):
    with app.app_context():
        customer = _create_customer("canvass-card-existing@example.com")
        customer_id = customer.id
        unit = MeasurementUnit(
            unit_name="Bags",
            abbreviation="bag",
            measurement_type="Count",
        )
        db.session.add(unit)
        db.session.commit()
        _, product_id = _create_store_product(
            "canvass-card-existing-store@example.com",
            unit.unit_id,
        )
        first_list = CustomerComparisonList(
            customer_id=customer_id,
            project_name="First project",
        )
        second_list = CustomerComparisonList(
            customer_id=customer_id,
            project_name="Second project",
        )
        db.session.add_all([first_list, second_list])
        db.session.commit()
        first_list_id = first_list.list_id
        second_list_id = second_list.list_id

    _login(client, customer_id)
    response = client.get(f"/customer/canvass?add_product_id={product_id}")
    assert response.status_code == 200
    assert b"Add to a canvass list" in response.data
    add_response = client.post(
        "/customer/canvass/products/add",
        data={
            "csrf_token": _csrf_token(response),
            "list_id": str(second_list_id),
            "product_id": str(product_id),
        },
    )
    assert add_response.status_code == 302

    with app.app_context():
        first_list = db.session.get(CustomerComparisonList, first_list_id)
        second_list = db.session.get(CustomerComparisonList, second_list_id)
        assert first_list.items == []
        assert len(second_list.items) == 1
        assert second_list.items[0].product_id == product_id

    canvass_page = client.get(f"/customer/canvass?list_id={second_list_id}")
    duplicate_response = client.post(
        "/customer/canvass/products/add",
        data={
            "csrf_token": _csrf_token(canvass_page),
            "list_id": str(second_list_id),
            "product_id": str(product_id),
        },
    )
    assert duplicate_response.status_code == 302
    with app.app_context():
        second_list = db.session.get(CustomerComparisonList, second_list_id)
        assert len(second_list.items) == 1


def test_canvass_import_previews_matches_and_saves_manual_rows(app, client):
    with app.app_context():
        customer = _create_customer("canvass-import@example.com")
        customer_id = customer.id
        unit = MeasurementUnit(
            unit_name="Bags",
            abbreviation="bag",
            measurement_type="Count",
        )
        db.session.add(unit)
        db.session.commit()
        _create_store_product("canvass-import-store@example.com", unit.unit_id)
        canvass_list = CustomerComparisonList(
            customer_id=customer_id,
            project_name="Imported renovation",
            project_location="Quezon City",
        )
        db.session.add(canvass_list)
        db.session.commit()
        list_id = canvass_list.list_id

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["Material", "Brand", "Specification", "Quantity", "Unit"])
    worksheet.append(["Portland Cement", "Eagle", "Type 1, 40 kg", 5, "bag"])
    worksheet.append(["Custom gravel", "", "20 mm", 3, "sack"])
    worksheet.append(["Portland Cement", "", "", 2, "bags"])
    file_data = BytesIO()
    workbook.save(file_data)

    _login(client, customer_id)
    page = client.get(f"/customer/canvass?list_id={list_id}")
    assert b'id="canvassImportFile"' in page.data
    assert b"Choose a file to see its name here" in page.data
    assert b"Review materials" in page.data
    invalid_response = client.post(
        "/customer/canvass/import/preview",
        data={
            "csrf_token": _csrf_token(page),
            "target_list_id": str(list_id),
            "file": (BytesIO(b"unsupported"), "materials.csv"),
        },
        content_type="multipart/form-data",
    )
    assert invalid_response.status_code == 400
    assert b"role=\"alert\"" in invalid_response.data
    assert b"Choose an .xlsx, .xls, or text-based .pdf file." in invalid_response.data

    preview_response = client.post(
        "/customer/canvass/import/preview",
        data={
            "csrf_token": _csrf_token(page),
            "target_list_id": str(list_id),
            "file": (BytesIO(file_data.getvalue()), "materials.xlsx"),
        },
        content_type="multipart/form-data",
    )
    assert preview_response.status_code == 200
    assert b"Matched" in preview_response.data
    assert b"No store match" in preview_response.data
    assert (
        b"Preview ready: 3 material rows read. 2 matched to verified store products; "
        b"1 with no store match will be saved as manual materials."
        in preview_response.data
    )
    assert b"Import list" in preview_response.data

    import_response = client.post(
        "/customer/canvass/import",
        data={
            "csrf_token": _csrf_token(preview_response),
            "target_list_id": str(list_id),
            "row_count": "3",
            "name_0": "Portland Cement",
            "brand_0": "Eagle",
            "specification_0": "Type 1, 40 kg",
            "quantity_0": "5",
            "unit_0": "bag",
            "name_1": "Custom gravel",
            "brand_1": "",
            "specification_1": "20 mm",
            "quantity_1": "3",
            "unit_1": "sack",
            "name_2": "Portland Cement",
            "brand_2": "Eagle",
            "specification_2": "Type 1, 40 kg",
            "quantity_2": "2",
            "unit_2": "bag",
        },
    )
    assert import_response.status_code == 302
    imported_page = client.get(import_response.headers["Location"])
    assert b"Successfully imported 2 materials into Imported renovation." in imported_page.data
    assert b"Skipped 1 duplicate material rows." in imported_page.data
    with app.app_context():
        canvass_list = db.session.get(CustomerComparisonList, list_id)
        assert len(canvass_list.items) == 2
        matched_item = next(
            item
            for item in canvass_list.items
            if item.product_name == "Portland Cement"
        )
        review_item = next(
            item for item in canvass_list.items if item.product_name == "Custom gravel"
        )
        assert matched_item.product_id is not None
        assert matched_item.quantity == 5
        assert review_item.product_id is None
        assert review_item.quantity == 3


def test_canvass_lists_are_private(app, client):
    with app.app_context():
        owner = _create_customer("canvass-owner@example.com")
        other = _create_customer("canvass-other@example.com")
        owner_id = owner.id
        other_id = other.id
        canvass_list = CustomerComparisonList(
            customer_id=owner_id,
            project_name="Private canvass",
            project_location="Quezon City",
        )
        canvass_list.items.append(
            CustomerComparisonItem(
                product_name="Private material",
                specification="",
                unit="bag",
                quantity=1,
            )
        )
        db.session.add(canvass_list)
        db.session.commit()
        list_id = canvass_list.list_id

    _login(client, other_id)
    assert client.get(f"/customer/canvass?list_id={list_id}").status_code == 404
    assert client.get(f"/customer/canvass/{list_id}/materials").status_code == 404
    page = client.get("/customer/canvass")
    assert (
        client.post(
            "/customer/canvass/import",
            data={
                "csrf_token": _csrf_token(page),
                "target_list_id": str(list_id),
                "row_count": "1",
            },
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/customer/canvass/products/add",
            data={
                "csrf_token": _csrf_token(page),
                "list_id": str(list_id),
                "product_id": "1",
            },
        ).status_code
        == 404
    )
