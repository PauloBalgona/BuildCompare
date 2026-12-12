import re
from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db
from app.models.category import Category
from app.models.product import Product
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email, store_name, *, account_status=AccountStatus.APPROVED.value):
    owner = User(
        first_name="Store",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=account_status,
        store_name=store_name,
        store_location="San Fernando, Pampanga",
        verified_at=datetime.now(timezone.utc),
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _create_product(owner, sku, name, category=None, **overrides):
    values = {
        "owner_id": owner.id,
        "sku": sku,
        "product_name": name,
        "category_id": category.category_id if category else None,
        "specification": "40 kg",
        "retail_price": Decimal("285.00"),
        "stock_quantity": 12,
        "low_stock_threshold": 5,
        "product_status": "active",
    }
    values.update(overrides)
    product = Product(**values)
    db.session.add(product)
    db.session.flush()
    return product


def test_landing_deduplicates_store_categories_and_includes_uncategorized(
    app,
    client,
):
    with app.app_context():
        first_owner = _create_owner(
            "marketplace-first-owner@example.com",
            "Alpha Hardware",
        )
        second_owner = _create_owner(
            "marketplace-second-owner@example.com",
            "Bravo Supply",
        )
        pending_owner = _create_owner(
            "marketplace-pending-owner@example.com",
            "Pending Hardware",
            account_status=AccountStatus.PENDING.value,
        )
        unverified_owner = _create_owner(
            "marketplace-unverified-owner@example.com",
            "Unverified Hardware",
        )
        unverified_owner.verified_at = None
        inactive_owner = _create_owner(
            "marketplace-inactive-owner@example.com",
            "Inactive Hardware",
        )
        inactive_owner.is_active = False
        first_category = Category(
            owner_id=first_owner.id,
            category_name="Cement",
            image_url="uploads/categories/cement.png",
        )
        second_category = Category(
            owner_id=second_owner.id,
            category_name=" cement ",
        )
        pending_category = Category(
            owner_id=pending_owner.id,
            category_name="Cement",
        )
        unverified_category = Category(
            owner_id=unverified_owner.id,
            category_name="Unverified Category",
        )
        inactive_category = Category(
            owner_id=inactive_owner.id,
            category_name="Inactive Category",
        )
        db.session.add_all(
            [
                first_category,
                second_category,
                pending_category,
                unverified_category,
                inactive_category,
            ]
        )
        db.session.flush()
        first_product = _create_product(
            first_owner,
            "ALPHA-CEM",
            "Portland Cement",
            first_category,
        )
        second_product = _create_product(
            second_owner,
            "BRAVO-CEM",
            "Masonry Cement",
            second_category,
        )
        uncategorized_product = _create_product(
            second_owner,
            "BRAVO-SAND",
            "Washed Sand",
        )
        foreign_category_product = _create_product(
            second_owner,
            "BRAVO-FOREIGN",
            "Mixed Gravel",
            first_category,
        )
        _create_product(
            pending_owner,
            "PENDING-CEM",
            "Pending Cement",
            pending_category,
        )
        _create_product(
            first_owner,
            "OUT-OF-STOCK",
            "Unavailable Cement",
            first_category,
            stock_quantity=0,
        )
        db.session.commit()
        first_product_id = first_product.product_id
        second_product_id = second_product.product_id
        uncategorized_product_id = uncategorized_product.product_id
        foreign_category_product_id = foreign_category_product.product_id
        first_owner_id = first_owner.id
        second_owner_id = second_owner.id

    response = client.get("/")

    assert response.status_code == 200
    assert (
        response.data.count(b'data-marketplace-category-card="category:cement"')
        == 1
    )
    assert (
        response.data.count(b'data-marketplace-category-card="__other__"') == 1
    )
    assert b"2 products \xc2\xb7 2 stores" in response.data
    assert b"Alpha Hardware" in response.data
    assert b"Bravo Supply" in response.data
    assert b"Portland Cement" in response.data
    assert b"Masonry Cement" in response.data
    assert b'data-carousel-name="materials"' in response.data
    assert b'aria-label="In-stock construction materials"' in response.data
    assert b"View all categories" in response.data
    assert b"View all materials" in response.data
    assert b"View all stores" in response.data
    assert b"Swipe or drag to explore" not in response.data
    assert b"Washed Sand" in response.data
    assert b"Mixed Gravel" in response.data
    assert b"2 products \xc2\xb7 1 store" in response.data
    assert b"Electrical &amp; Lighting" not in response.data
    assert b"Pending Cement" not in response.data
    assert b"Unavailable Cement" not in response.data
    assert b"Pending Hardware" not in response.data
    assert b"Unverified Hardware" not in response.data
    assert b"Inactive Hardware" not in response.data
    assert b"Get Directions" in response.data
    assert b"google.com/maps/dir/?api=1" in response.data
    assert (
        f'data-featured-store="{first_owner_id}"'.encode() in response.data
    )
    assert (
        f'data-featured-store="{second_owner_id}"'.encode() in response.data
    )
    assert (
        f'data-marketplace-product="{first_product_id}"'.encode()
        in response.data
    )
    assert (
        f'data-marketplace-product="{second_product_id}"'.encode()
        in response.data
    )
    assert (
        f'data-marketplace-product="{uncategorized_product_id}"'.encode()
        in response.data
    )
    assert (
        f'data-marketplace-product="{foreign_category_product_id}"'.encode()
        in response.data
    )

    store_response = client.get(f"/?store={second_owner_id}")
    assert store_response.status_code == 200
    assert b"Products at Bravo Supply" in store_response.data
    assert b"Masonry Cement" in store_response.data
    assert b"Washed Sand" in store_response.data
    assert b"Portland Cement" not in store_response.data


def test_landing_category_filter_combines_stores_and_includes_other(app, client):
    with app.app_context():
        first_owner = _create_owner(
            "marketplace-filter-first@example.com",
            "First Store",
        )
        second_owner = _create_owner(
            "marketplace-filter-second@example.com",
            "Second Store",
        )
        first_category = Category(
            owner_id=first_owner.id,
            category_name="Roofing",
        )
        second_category = Category(
            owner_id=second_owner.id,
            category_name="ROOFING",
        )
        db.session.add_all([first_category, second_category])
        db.session.flush()
        first_product = _create_product(
            first_owner,
            "ROOF-1",
            "Metal Sheet",
            first_category,
        )
        second_product = _create_product(
            second_owner,
            "ROOF-2",
            "Roofing Tile",
            second_category,
        )
        _create_product(second_owner, "OTHER-1", "River Sand")
        db.session.commit()
        first_product_id = first_product.product_id
        second_product_id = second_product.product_id

    category_response = client.get("/?category=category%3Aroofing")
    assert category_response.status_code == 200
    assert b"Metal Sheet" in category_response.data
    assert b"Roofing Tile" in category_response.data
    assert b"River Sand" not in category_response.data
    assert b"2 products \xc2\xb7 2 stores" in category_response.data

    search_response = client.get(
        "/?category=category%3Aroofing&q=Second+Store"
    )
    assert search_response.status_code == 200
    assert (
        f'data-marketplace-product="{second_product_id}"'.encode()
        in search_response.data
    )
    assert (
        f'data-marketplace-product="{first_product_id}"'.encode()
        not in search_response.data
    )

    other_response = client.get("/?category=__other__")
    assert other_response.status_code == 200
    assert b"River Sand" in other_response.data
    assert b"Metal Sheet" not in other_response.data
    assert b"Roofing Tile" not in other_response.data


def test_marketplace_view_all_pages_use_verified_store_listings(app, client):
    with app.app_context():
        owner = _create_owner(
            "marketplace-collections-owner@example.com",
            "Collections Hardware",
        )
        category = Category(
            owner_id=owner.id,
            category_name="Masonry",
            image_url="uploads/categories/masonry.png",
        )
        db.session.add(category)
        db.session.flush()
        _create_product(
            owner,
            "COLLECTION-CEMENT",
            "Portland Cement",
            category,
        )
        db.session.commit()

    landing = client.get("/")
    assert landing.status_code == 200
    assert b"in-stock listing" not in landing.data
    for collection in (b"categories", b"materials", b"stores"):
        assert re.search(
            rb'<a\b(?=[^>]*data-carousel-view-all="' + collection + rb'")'
            rb'(?=[^>]*\shidden(?:\s|>))[^>]*>',
            landing.data,
        )
    assert b'href="/categories"' in landing.data
    assert b'href="/materials"' in landing.data
    assert b'href="/stores"' in landing.data

    categories = client.get("/categories")
    materials = client.get("/materials")
    stores = client.get("/stores")

    assert categories.status_code == 200
    assert b"bc-marketplace-listing-footer" in categories.data
    assert b"Explore All Categories" in categories.data
    assert b"Masonry" in categories.data
    assert materials.status_code == 200
    assert b"bc-marketplace-listing-footer" in materials.data
    assert b"bc-marketplace-hero-summary" not in materials.data
    assert b"Find All Materials" in materials.data
    assert b"Portland Cement" in materials.data
    assert b'name="q"' in materials.data
    assert b'href="/materials?category=category:masonry"' in categories.data
    filtered_materials = client.get("/materials?category=category:masonry")
    assert filtered_materials.status_code == 200
    assert b"Portland Cement" in filtered_materials.data
    assert stores.status_code == 200
    assert b"bc-marketplace-listing-footer" in stores.data
    assert b"bc-marketplace-hero-summary" not in stores.data
    assert b"Browse Hardware Stores" in stores.data
    assert b"Collections Hardware" in stores.data
    assert b"Get Directions" in stores.data


def test_marketplace_view_all_filters_categories_materials_and_stores(
    app,
    client,
):
    with app.app_context():
        alpha_owner = _create_owner(
            "marketplace-filter-alpha@example.com",
            "Alpha Roofing Supply",
        )
        bravo_owner = _create_owner(
            "marketplace-filter-bravo@example.com",
            "Bravo Electrical",
        )
        roofing_category = Category(
            owner_id=alpha_owner.id,
            category_name="Roofing Materials",
        )
        electrical_category = Category(
            owner_id=bravo_owner.id,
            category_name="Electrical",
        )
        db.session.add_all([roofing_category, electrical_category])
        db.session.add_all(
            [
                StoreDetails(
                    owner_id=alpha_owner.id,
                    store_name="Alpha Roofing Supply",
                    business_type="Hardware",
                    street_address="1 Main Street",
                    city_municipality="Angeles City",
                    province="Pampanga",
                    phone_number="09123456789",
                    email_address="alpha@example.com",
                ),
                StoreDetails(
                    owner_id=bravo_owner.id,
                    store_name="Bravo Electrical",
                    business_type="Hardware",
                    street_address="2 Main Street",
                    city_municipality="San Fernando",
                    province="Pampanga",
                    phone_number="09987654321",
                    email_address="bravo@example.com",
                ),
            ]
        )
        db.session.flush()
        _create_product(
            alpha_owner,
            "ALPHA-ROOF",
            "Metal Roofing Sheet",
            roofing_category,
        )
        _create_product(
            bravo_owner,
            "BRAVO-LED",
            "LED Bulb",
            electrical_category,
        )
        db.session.commit()
        alpha_owner_id = alpha_owner.id

    categories = client.get("/categories?q=roofing")
    assert categories.status_code == 200
    assert b"Roofing Materials" in categories.data
    assert (
        b'data-marketplace-category-card="category:electrical"'
        not in categories.data
    )
    assert b"bc-marketplace-hero-summary" not in categories.data

    categories_by_store = client.get(
        "/categories",
        query_string={"store": alpha_owner_id},
    )
    assert categories_by_store.status_code == 200
    assert b"Roofing Materials" in categories_by_store.data
    assert (
        b'data-marketplace-category-card="category:electrical"'
        not in categories_by_store.data
    )

    materials = client.get(
        "/materials",
        query_string={
            "q": "Metal",
            "category": "category:roofing materials",
            "store": alpha_owner_id,
        },
    )
    assert materials.status_code == 200
    assert b"Metal Roofing Sheet" in materials.data
    assert b"LED Bulb" not in materials.data
    assert f'value="{alpha_owner_id}" selected'.encode() in materials.data

    stores = client.get("/stores?q=Alpha")
    assert stores.status_code == 200
    assert b"Alpha Roofing Supply" in stores.data
    assert b"Bravo Electrical" not in stores.data

    stores_by_location = client.get(
        "/stores",
        query_string={"location": "Angeles City, Pampanga"},
    )
    assert stores_by_location.status_code == 200
    assert b"Alpha Roofing Supply" in stores_by_location.data
    assert b"Bravo Electrical" not in stores_by_location.data


def test_guest_price_comparison_prompts_registration(client):
    response = client.get(
        "/compare-prices?category=category%3Acement&q=Portland+Cement",
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert response.request.path == "/auth/register"
    assert b"Create an account or log in to compare prices" in response.data


def test_featured_store_uses_coordinates_for_directions(app, client):
    with app.app_context():
        owner = _create_owner(
            "marketplace-located-store@example.com",
            "Located Hardware",
        )
        db.session.add(
            StoreDetails(
                owner_id=owner.id,
                store_name="Located Hardware",
                business_type="Hardware",
                street_address="10 Main Street",
                city_municipality="San Fernando",
                province="Pampanga",
                phone_number="09123456789",
                email_address="located@example.com",
                latitude=14.5995,
                longitude=120.9842,
            )
        )
        db.session.commit()
        owner_id = owner.id

    response = client.get("/")

    assert response.status_code == 200
    assert b"Find nearby" not in response.data
    assert b"data-nearby-store-toggle" not in response.data
    assert f'data-featured-store="{owner_id}"'.encode() in response.data
    assert b"destination=14.5995%2C120.9842" in response.data


def test_customer_price_comparison_returns_to_filtered_marketplace(app, client):
    with app.app_context():
        customer = User(
            first_name="Build",
            last_name="Customer",
            email="marketplace-customer@example.com",
            role=UserRole.CUSTOMER.value,
            account_status=AccountStatus.APPROVED.value,
        )
        customer.set_password("Password123!")
        db.session.add(customer)
        db.session.commit()
        customer_id = customer.id

    with client.session_transaction() as session:
        session["_user_id"] = str(customer_id)
        session["_fresh"] = True

    response = client.get(
        "/compare-prices?category=category%3Acement&q=Portland+Cement"
    )

    assert response.status_code == 302
    assert response.headers["Location"].startswith(
        "/customer/dashboard?category=category:cement&q=Portland+Cement"
    )
