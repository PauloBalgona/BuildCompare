import re
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit

from app.extensions import db
from app.models.catalog import MeasurementUnit
from app.models.comparison import CustomerComparisonItem, CustomerComparisonList
from app.models.product import Product
from app.models.quotations import Quotation
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole


def _create_user(first_name, last_name, email, role):
    user = User(
        first_name=first_name,
        last_name=last_name,
        email=email,
        role=role,
        account_status=AccountStatus.APPROVED.value,
        verified_at=datetime.now(UTC) if role == UserRole.OWNER.value else None,
        store_name=f"{first_name} Hardware" if role == UserRole.OWNER.value else None,
    )
    user.set_password("Password123!")
    db.session.add(user)
    db.session.commit()
    return user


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


def _create_store_product(email, store_name, unit_id, price, stock, brand=None):
    owner = User(
        first_name=store_name,
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
        store_name=store_name,
        verified_at=datetime.now(UTC),
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    db.session.add(
        StoreDetails(
            owner_id=owner.id,
            store_name=store_name,
            street_address="1 Main Street",
            city_municipality="Quezon City",
            province="Metro Manila",
            phone_number="09123456789",
            email_address=email,
        )
    )
    product = Product(
        owner_id=owner.id,
        sku=f"SKU-{store_name[:8]}",
        product_name="Portland Cement",
        brand=brand,
        specification="Type 1, 40 kg",
        retail_price=Decimal(price),
        stock_quantity=stock,
        low_stock_threshold=5,
        measurement_unit_id=unit_id,
        product_status="active",
    )
    db.session.add(product)
    db.session.commit()
    return owner.id, product.product_id


def test_customer_can_create_compare_and_request_store_quotation(app, client):
    with app.app_context():
        customer = _create_user(
            "Build",
            "Customer",
            "compare-customer@example.com",
            UserRole.CUSTOMER.value,
        )
        customer_id = customer.id
        unit = MeasurementUnit(
            unit_name="Bags",
            abbreviation="bag",
            measurement_type="Count",
        )
        db.session.add(unit)
        db.session.commit()
        unit_id = unit.unit_id
        _, product_id = _create_store_product(
            "compare-first-store@example.com",
            "First Hardware",
            unit_id,
            "100.00",
            20,
            brand="Eagle",
        )
        lowest_owner_id, _ = _create_store_product(
            "compare-lowest-store@example.com",
            "Lowest Hardware",
            unit_id,
            "90.00",
            12,
            brand="Eagle",
        )
        _create_store_product(
            "compare-other-brand@example.com",
            "Different Brand Hardware",
            unit_id,
            "50.00",
            20,
            brand="Republic",
        )

    _login(client, customer_id)
    new_list_response = client.get("/compare-prices/lists/new")
    assert new_list_response.status_code == 200
    create_response = client.post(
        "/compare-prices/lists/new",
        data={
            "csrf_token": _csrf_token(new_list_response),
            "project_name": "Home renovation",
        },
    )
    assert create_response.status_code == 302
    list_id = int(urlsplit(create_response.headers["Location"]).path.split("/")[-2])

    materials_response = client.get(
        f"/materials?comparison_list_id={list_id}"
    )
    assert materials_response.status_code == 200
    assert b"Choose Materials" in materials_response.data
    assert b"Home renovation" in materials_response.data
    assert f'action="/compare-prices/lists/{list_id}/items"'.encode() in (
        materials_response.data
    )
    assert b"Add to list" in materials_response.data
    add_response = client.post(
        f"/compare-prices/lists/{list_id}/items",
        data={
            "csrf_token": _csrf_token(materials_response),
            "product_id": str(product_id),
        },
    )
    assert add_response.status_code == 302

    with app.app_context():
        comparison_list = db.session.get(CustomerComparisonList, list_id)
        item_id = comparison_list.items[0].item_id

    edit_response = client.get(f"/compare-prices/lists/{list_id}/edit")
    assert b"Last updated" in edit_response.data
    assert b"PHT" in edit_response.data
    assert b'aria-label="Editable material list"' in edit_response.data
    assert b"customer-comparison-12" in edit_response.data
    assert edit_response.data.index(b"Add Material") < edit_response.data.index(
        b"Cancel"
    ) < edit_response.data.index(b"Update Material List")
    assert b"Add Material" in edit_response.data
    invalid_update_response = client.post(
        f"/compare-prices/lists/{list_id}/edit",
        data={
            "csrf_token": _csrf_token(edit_response),
            "action": "save",
            "project_name": "Home renovation",
            f"quantity_{item_id}": "0",
        },
    )
    assert invalid_update_response.status_code == 400
    assert b"must be between 1 and 1,000,000" in invalid_update_response.data

    edit_response = client.get(f"/compare-prices/lists/{list_id}/edit")
    update_response = client.post(
        f"/compare-prices/lists/{list_id}/edit",
        data={
            "csrf_token": _csrf_token(edit_response),
            "action": "save",
            "project_name": "Home renovation",
            f"quantity_{item_id}": "2",
        },
    )
    assert update_response.status_code == 302

    compare_response = client.get(f"/compare-prices?list_id={list_id}")
    assert compare_response.status_code == 200
    assert b"First Hardware" in compare_response.data
    assert b"Lowest Hardware" in compare_response.data
    assert b"Different Brand Hardware" not in compare_response.data
    assert b"Eagle" in compare_response.data
    assert b"Portland Cement" in compare_response.data
    assert b"Total before delivery" in compare_response.data
    assert b"Edit material list" in compare_response.data
    assert b"Request quotation" in compare_response.data
    assert b"Lowest total" in compare_response.data
    assert b"class=\"is-lowest-store\"" in compare_response.data
    assert (
        "Lowest material subtotal: Lowest Hardware — ₱180.00".encode()
        in compare_response.data
    )
    assert b"New comparison" not in compare_response.data
    assert b'data-open-quote' in compare_response.data
    assert b'data-quote-dialog' in compare_response.data
    invalid_quote_response = client.post(
        f"/compare-prices/lists/{list_id}/request-quotation",
        data={
            "csrf_token": _csrf_token(compare_response),
            "store_id": str(lowest_owner_id),
            "fulfillment_method": "teleport",
        },
    )
    assert invalid_quote_response.status_code == 400
    quote_response = client.post(
        f"/compare-prices/lists/{list_id}/request-quotation",
        data={
            "csrf_token": _csrf_token(compare_response),
            "store_id": str(lowest_owner_id),
            "fulfillment_method": "pickup",
        },
    )
    assert quote_response.status_code == 302

    with app.app_context():
        quotation = db.session.scalar(
            db.select(Quotation).where(Quotation.customer_id == customer_id)
        )
        assert quotation is not None
        assert quotation.status == "to_review"
        assert quotation.project_name == "Home renovation"
        assert quotation.fulfillment_method == "pickup"
        assert quotation.subtotal == Decimal("180.00")
        assert len(quotation.items) == 1
        assert quotation.items[0].quantity == 2
        assert quotation.items[0].unit_price == Decimal("90.00")


def test_compare_prices_paginates_stores_with_lowest_complete_offers_first(
    app,
    client,
):
    with app.app_context():
        customer = _create_user(
            "Compare",
            "Customer",
            "compare-many-stores@example.com",
            UserRole.CUSTOMER.value,
        )
        customer_id = customer.id
        unit = MeasurementUnit(
            unit_name="Bags",
            abbreviation="bag",
            measurement_type="Count",
        )
        db.session.add(unit)
        db.session.commit()

        stores_and_prices = [
            ("Store Alpha Hardware", "115.00"),
            ("Store Bravo Hardware", "90.00"),
            ("Store Charlie Hardware", "70.00"),
            ("Store Delta Hardware", "130.00"),
            ("Store Echo Hardware", "80.00"),
            ("Store Foxtrot Hardware", "60.00"),
            ("Store Golf Hardware", "120.00"),
        ]
        for index, (store_name, price) in enumerate(stores_and_prices):
            _create_store_product(
                f"compare-many-store-{index}@example.com",
                store_name,
                unit.unit_id,
                price,
                20,
                brand="Eagle",
            )

        comparison_list = CustomerComparisonList(
            customer_id=customer_id,
            project_name="Many stores project",
        )
        comparison_list.items.append(
            CustomerComparisonItem(
                product_name="Portland Cement",
                brand="Eagle",
                specification="Type 1, 40 kg",
                unit="bag",
                quantity=1,
            )
        )
        db.session.add(comparison_list)
        db.session.commit()
        list_id = comparison_list.list_id

    _login(client, customer_id)
    first_page = client.get(f"/compare-prices?list_id={list_id}")
    assert first_page.status_code == 200
    first_table = re.search(
        rb'<table class="comparison-table">(.*?)</table>',
        first_page.data,
        re.DOTALL,
    )
    assert first_table is not None
    first_table = first_table.group(1)
    assert first_table.count(b"Delivery fee confirmed in quotation") == 5
    first_page_store_order = [
        first_table.index(name)
        for name in (
            b"Store Foxtrot Hardware",
            b"Store Charlie Hardware",
            b"Store Echo Hardware",
            b"Store Bravo Hardware",
            b"Store Alpha Hardware",
        )
    ]
    assert first_page_store_order == sorted(first_page_store_order)
    assert b"Store Golf Hardware" in first_page.data
    assert b"Page 1 of 2" in first_page.data

    second_page = client.get(
        f"/compare-prices?list_id={list_id}&store_page=2"
    )
    second_table = re.search(
        rb'<table class="comparison-table">(.*?)</table>',
        second_page.data,
        re.DOTALL,
    )
    assert second_table is not None
    assert second_table.group(1).count(b"Delivery fee confirmed in quotation") == 2
    assert b"Store Golf Hardware" in second_table.group(1)
    assert b"Store Delta Hardware" in second_table.group(1)
    assert b"Store Foxtrot Hardware" not in second_table.group(1)
    assert b"Page 2 of 2" in second_page.data


def test_customer_comparison_lists_are_private_and_items_can_be_removed(
    app,
    client,
):
    with app.app_context():
        owner_customer = _create_user(
            "Owner",
            "Customer",
            "private-list-owner@example.com",
            UserRole.CUSTOMER.value,
        )
        other_customer = _create_user(
            "Other",
            "Customer",
            "private-list-other@example.com",
            UserRole.CUSTOMER.value,
        )
        owner_customer_id = owner_customer.id
        other_customer_id = other_customer.id
        comparison_list = CustomerComparisonList(
            customer_id=owner_customer_id,
            project_name="Private project",
        )
        comparison_list.items.append(
            CustomerComparisonItem(
                product_name="Portland Cement",
                specification="Type 1, 40 kg",
                unit="bag",
                quantity=1,
            )
        )
        db.session.add(comparison_list)
        db.session.commit()
        list_id = comparison_list.list_id
        item_id = comparison_list.items[0].item_id

    _login(client, other_customer_id)
    assert client.get(f"/compare-prices/lists/{list_id}/edit").status_code == 404
    assert (
        client.get(f"/materials?comparison_list_id={list_id}").status_code
        == 404
    )

    _login(client, owner_customer_id)
    edit_response = client.get(f"/compare-prices/lists/{list_id}/edit")
    assert b"data-delete-title" in edit_response.data
    assert b"data-delete-image" in edit_response.data
    assert b"Delete product" in edit_response.data
    delete_response = client.post(
        f"/compare-prices/lists/{list_id}/items/{item_id}/delete",
        data={"csrf_token": _csrf_token(edit_response)},
    )
    assert delete_response.status_code == 302
    with app.app_context():
        comparison_list = db.session.get(CustomerComparisonList, list_id)
        assert comparison_list.items == []


def test_compare_price_card_adds_product_to_customer_comparison(
    app,
    client,
):
    with app.app_context():
        customer = _create_user(
            "Compare",
            "Customer",
            "compare-card-customer@example.com",
            UserRole.CUSTOMER.value,
        )
        customer_id = customer.id
        unit = MeasurementUnit(
            unit_name="Bags",
            abbreviation="bag",
            measurement_type="Count",
        )
        db.session.add(unit)
        db.session.commit()
        _, product_id = _create_store_product(
            "compare-card-store@example.com",
            "Card Hardware",
            unit.unit_id,
            "105.00",
            8,
            brand="Eagle",
        )

    _login(client, customer_id)
    landing_response = client.get("/compare-prices")
    add_response = client.post(
        "/compare-prices/products/add",
        data={
            "csrf_token": _csrf_token(landing_response),
            "product_id": str(product_id),
        },
    )
    assert add_response.status_code == 302

    comparison_response = client.get(add_response.headers["Location"])
    assert comparison_response.status_code == 200
    assert b"Card Hardware" in comparison_response.data
    assert b"Portland Cement" in comparison_response.data

    with app.app_context():
        comparison_list = db.session.scalar(
            db.select(CustomerComparisonList).where(
                CustomerComparisonList.customer_id == customer_id
            )
        )
        assert comparison_list.project_name == "My material list"
        assert len(comparison_list.items) == 1
        assert comparison_list.items[0].product_id == product_id

    duplicate_response = client.post(
        "/compare-prices/products/add",
        data={
            "csrf_token": _csrf_token(comparison_response),
            "product_id": str(product_id),
        },
    )
    assert duplicate_response.status_code == 302
    with app.app_context():
        comparison_list = db.session.scalar(
            db.select(CustomerComparisonList).where(
                CustomerComparisonList.customer_id == customer_id
            )
        )
        assert len(comparison_list.items) == 1
