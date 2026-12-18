import re
from datetime import UTC, datetime
from decimal import Decimal

from app.extensions import db
from app.models.catalog import PriceHistory
from app.models.category import Category
from app.models.product import Product
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole


def _create_customer():
    customer = User(
        first_name="Nearby",
        last_name="Customer",
        email="nearby-customer@example.com",
        role=UserRole.CUSTOMER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    customer.set_password("Password123!")
    db.session.add(customer)
    db.session.commit()
    return customer.id


def _create_store(email, name, latitude, longitude, city, *, verified=True):
    owner = User(
        first_name="Store",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
        store_name=name,
        store_location=city,
        verified_at=datetime.now(UTC) if verified else None,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    store = StoreDetails(
        owner_id=owner.id,
        store_name=name,
        street_address=f"1 Main Street, {city}",
        city_municipality=city,
        province="Metro Manila",
        phone_number="09123456789",
        email_address=email,
        latitude=latitude,
        longitude=longitude,
    )
    db.session.add(store)
    db.session.commit()
    return owner.id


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


def test_nearby_search_requires_customer_and_csrf(app, client):
    with app.app_context():
        customer_id = _create_customer()
        owner_id = _create_store(
            "nearby-owner@example.com",
            "Nearby Hardware",
            14.5995,
            120.9842,
            "Manila",
        )

    assert client.get("/customer/stores").status_code == 302
    _login(client, owner_id)
    owner_response = client.get("/customer/stores")
    owner_detail_response = client.get(f"/customer/stores/{owner_id}")
    assert owner_response.status_code == 302
    assert owner_detail_response.status_code == 302

    _login(client, customer_id)
    form_response = client.get("/customer/stores")
    assert form_response.status_code == 200
    assert (
        client.post(
            "/customer/stores",
            data={
                "location": "",
                "latitude": "14.5995",
                "longitude": "120.9842",
                "radius": "5",
            },
        ).status_code
        == 400
    )
    invalid_coordinate_response = client.post(
        "/customer/stores",
        data={
            "csrf_token": _csrf_token(form_response),
            "location": "",
            "latitude": "91",
            "longitude": "120.9842",
            "radius": "5",
        },
    )
    assert invalid_coordinate_response.status_code == 400
    assert b"Enter a valid location" in invalid_coordinate_response.data


def test_nearby_search_sorts_by_distance_and_does_not_echo_coordinates(
    app,
    client,
):
    with app.app_context():
        customer_id = _create_customer()
        nearest_id = _create_store(
            "nearby-nearest@example.com",
            "Nearest Hardware",
            14.601,
            120.9842,
            "Manila",
        )
        farther_id = _create_store(
            "nearby-farther@example.com",
            "Farther Hardware",
            14.625,
            120.9842,
            "Manila",
        )
        outside_radius_id = _create_store(
            "nearby-outside@example.com",
            "Outside Hardware",
            14.68,
            120.9842,
            "Manila",
        )
    _login(client, customer_id)

    form_response = client.get("/customer/stores")
    response = client.post(
        "/customer/stores",
        data={
            "csrf_token": _csrf_token(form_response),
            "location": "",
            "latitude": "14.5995",
            "longitude": "120.9842",
            "radius": "5",
        },
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.data.index(b"Nearest Hardware") < response.data.index(
        b"Farther Hardware"
    )
    assert b"Outside Hardware" not in response.data
    assert b"14.5995" not in response.data
    assert f"/customer/stores/{nearest_id}".encode() in response.data
    assert f"/customer/stores/{farther_id}".encode() in response.data
    assert f"/customer/stores/{outside_radius_id}".encode() not in response.data


def test_manual_location_store_details_and_store_material_filters(app, client):
    with app.app_context():
        customer_id = _create_customer()
        owner_id = _create_store(
            "store-details@example.com",
            "Quezon Hardware",
            14.65,
            121.05,
            "Quezon City",
        )
        other_owner_id = _create_store(
            "other-city@example.com",
            "Pasig Hardware",
            14.57,
            121.08,
            "Pasig City",
        )
        unverified_owner_id = _create_store(
            "unverified-store@example.com",
            "Unverified Hardware",
            14.55,
            121.02,
            "Manila",
            verified=False,
        )
        category = Category(
            owner_id=owner_id,
            category_name="Cement",
        )
        steel_category = Category(
            owner_id=owner_id,
            category_name="Steel & Metal",
        )
        db.session.add_all([category, steel_category])
        db.session.flush()
        cement = Product(
            owner_id=owner_id,
            sku="STORE-CEMENT",
            product_name="Portland Cement",
            category_id=category.category_id,
            specification="40 kg bag",
            retail_price=Decimal("285.00"),
            stock_quantity=12,
            low_stock_threshold=5,
            product_status="active",
        )
        steel_bar = Product(
            owner_id=owner_id,
            sku="STORE-STEEL",
            product_name="Deformed Steel Bar 10mm",
            category_id=steel_category.category_id,
            specification="10 mm diameter, 6 meters",
            retail_price=Decimal("185.00"),
            stock_quantity=150,
            low_stock_threshold=20,
            product_status="active",
        )
        db.session.add_all(
            [
                cement,
                steel_bar,
                Product(
                    owner_id=owner_id,
                    sku="STORE-OUT",
                    product_name="Out of Stock Cement",
                    specification="40 kg bag",
                    retail_price=Decimal("250.00"),
                    stock_quantity=0,
                    low_stock_threshold=5,
                    product_status="active",
                ),
                Product(
                    owner_id=owner_id,
                    sku="STORE-INACTIVE",
                    product_name="Inactive Cement",
                    specification="40 kg bag",
                    retail_price=Decimal("250.00"),
                    stock_quantity=4,
                    low_stock_threshold=5,
                    product_status="inactive",
                ),
            ]
        )
        db.session.flush()
        db.session.add(
            PriceHistory(
                product_id=cement.product_id,
                old_price=Decimal("265.00"),
                new_price=Decimal("285.00"),
                reason="Supplier price adjustment",
                changed_by_id=owner_id,
                changed_at=datetime.now(UTC),
            )
        )
        db.session.commit()
        steel_category_id = steel_category.category_id
        cement_product_id = cement.product_id
    _login(client, customer_id)

    dashboard_response = client.get("/customer/dashboard")
    form_response = client.get("/customer/stores")
    search_response = client.post(
        "/customer/stores",
        data={
            "csrf_token": _csrf_token(form_response),
            "location": "Quezon City",
            "latitude": "",
            "longitude": "",
            "radius": "5",
        },
    )
    detail_response = client.get(f"/customer/stores/{owner_id}")
    materials_response = client.get(f"/customer/stores/{owner_id}/materials?q=Cement")
    sorted_materials_response = client.get(
        f"/customer/stores/{owner_id}/materials?sort=price_high&view=list"
    )
    category_response = client.get(
        f"/customer/stores/{owner_id}/materials?category={steel_category_id}"
    )
    unverified_store_response = client.get(
        f"/customer/stores/{unverified_owner_id}/materials"
    )

    assert search_response.status_code == 200
    assert b"Quezon Hardware" in search_response.data
    assert b"Pasig Hardware" not in search_response.data
    assert b"Unverified Hardware" not in search_response.data
    assert f"/customer/stores/{other_owner_id}".encode() not in search_response.data
    assert detail_response.status_code == 200
    assert detail_response.headers["Cache-Control"] == "private, no-store"
    assert b"Reviews coming soon" in detail_response.data
    assert b"Confirm current prices, stock" in detail_response.data
    assert materials_response.status_code == 200
    assert b"Portland Cement" in materials_response.data
    assert b"Previously \xe2\x82\xb1265.00" in materials_response.data
    assert b"+ \xe2\x82\xb120.00 (7.5%)" in materials_response.data
    assert b"Out of Stock Cement" not in materials_response.data
    assert b"Inactive Cement" not in materials_response.data
    assert b"action=\"/compare-prices/products/add\"" in materials_response.data
    assert f'name="product_id" value="{cement_product_id}"'.encode() in materials_response.data
    assert b"action=\"/compare-prices/products/add\"" in dashboard_response.data
    assert f'name="product_id" value="{cement_product_id}"'.encode() in dashboard_response.data
    assert sorted_materials_response.status_code == 200
    assert b'class="store-material-grid is-list"' in sorted_materials_response.data
    assert sorted_materials_response.data.index(b"Portland Cement") < (
        sorted_materials_response.data.index(b"Deformed Steel Bar 10mm")
    )
    assert b"Steel &amp; Metal" in category_response.data
    assert b"Deformed Steel Bar 10mm" in category_response.data
    assert b"Portland Cement" not in category_response.data
    assert unverified_store_response.status_code == 404
