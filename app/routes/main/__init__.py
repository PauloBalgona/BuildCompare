from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from math import asin, ceil, cos, isfinite, radians, sin, sqrt
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db, limiter
from app.models.catalog import MeasurementUnit, PriceHistory
from app.models.category import Category
from app.models.comparison import CustomerComparisonItem, CustomerComparisonList
from app.models.delivery import Delivery
from app.models.orders import Order
from app.models.product import Product
from app.models.quotations import Quotation, QuotationItem
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.services.canvass_import import CanvassImportError, parse_canvass_file
from app.utils.role_redirects import role_dashboard_url

main_bp = Blueprint("main", __name__)
OTHER_CATEGORY_KEY = "__other__"
MARKETPLACE_PAGE_SIZE = 10
CUSTOMER_MATERIALS_PAGE_SIZE = 24
MAX_MARKETPLACE_FILTER_PRICE = Decimal("9999999999.99")
MIN_SEARCH_SUGGESTION_LENGTH = 3
MARKETPLACE_SEARCH_SUGGESTION_LIMIT = 8
CUSTOMER_STORE_SEARCH_RADIUS_OPTIONS = (5, 10, 25, 50)
CUSTOMER_STORE_MATERIALS_PAGE_SIZE = 24
CUSTOMER_COMPARISON_MAX_ITEMS = 30
CUSTOMER_COMPARISON_MAX_QUANTITY = 1_000_000
CUSTOMER_COMPARISON_STORES_PER_PAGE = 5
EARTH_RADIUS_KM = 6371.0


def _normalize_category_name(name):
    return " ".join((name or "").split()).casefold()


def _parse_marketplace_price(value):
    if not value:
        return None
    try:
        price = Decimal(value)
    except InvalidOperation:
        return None
    if (
        not price.is_finite()
        or price < 0
        or price > MAX_MARKETPLACE_FILTER_PRICE
    ):
        return None
    return price.quantize(Decimal("0.01"))


def _eligible_marketplace_product_filters():
    return (
        Product.product_status == "active",
        Product.stock_quantity > 0,
        User.role == UserRole.OWNER.value,
        User.account_status == AccountStatus.APPROVED.value,
        User.is_active.is_(True),
        User.verified_at.is_not(None),
    )


def _verified_marketplace_owner_filters():
    return (
        User.role == UserRole.OWNER.value,
        User.account_status == AccountStatus.APPROVED.value,
        User.is_active.is_(True),
        User.verified_at.is_not(None),
        func.nullif(func.trim(User.store_name), "").is_not(None),
    )


def _customer_store_coordinate(value, minimum, maximum):
    if value is None or value == "":
        return None
    try:
        coordinate = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Enter a valid location or use your current location."
        ) from exc
    if not isfinite(coordinate) or not minimum <= coordinate <= maximum:
        raise ValueError("Enter a valid location or use your current location.")
    return coordinate


def _customer_store_distance_km(latitude, longitude, store_latitude, store_longitude):
    if (
        store_latitude is None
        or store_longitude is None
        or not isfinite(store_latitude)
        or not isfinite(store_longitude)
        or not -90 <= store_latitude <= 90
        or not -180 <= store_longitude <= 180
    ):
        return None
    latitude_delta = radians(store_latitude - latitude)
    longitude_delta = radians(store_longitude - longitude)
    haversine = (
        sin(latitude_delta / 2) ** 2
        + cos(radians(latitude))
        * cos(radians(store_latitude))
        * sin(longitude_delta / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * asin(min(1.0, sqrt(haversine)))


def _customer_store_location(details, account_location=""):
    if details is None:
        return account_location or "Location not provided"
    return (
        ", ".join(
            part
            for part in (
                details.street_address,
                details.barangay,
                details.city_municipality,
                details.province,
            )
            if part
        )
        or account_location
        or "Location not provided"
    )


def _customer_store_view(owner, details, *, distance_km=None):
    store_name = (
        details.store_name if details and details.store_name else owner.store_name
    )
    location = _customer_store_location(details, owner.store_location or "")
    destination = (
        f"{details.latitude},{details.longitude}"
        if details and details.latitude is not None and details.longitude is not None
        else location
    )
    opening_time = (
        details.opening_time.strftime("%I:%M %p").lstrip("0")
        if details and details.opening_time
        else None
    )
    closing_time = (
        details.closing_time.strftime("%I:%M %p").lstrip("0")
        if details and details.closing_time
        else None
    )
    hours = (
        f"{details.operating_days or 'Hours'} · {opening_time} - {closing_time}"
        if opening_time and closing_time
        else details.operating_days
        if details and details.operating_days
        else "Hours not provided"
    )
    return SimpleNamespace(
        id=owner.id,
        name=store_name,
        location=location,
        street_address=details.street_address if details else "",
        barangay=details.barangay if details else "",
        city=details.city_municipality if details else "",
        province=details.province if details else "",
        postal_code=details.postal_code if details else "",
        business_type=details.business_type if details else "",
        description=details.business_description if details else "",
        image_url=details.store_image_url if details else "",
        phone=details.phone_number if details else "",
        email=details.email_address if details else "",
        operating_days=details.operating_days if details else "",
        opening_time=opening_time,
        closing_time=closing_time,
        hours=hours,
        is_open=details.is_open if details else None,
        distance_km=distance_km,
        distance_label=(
            (
                "<0.1 km away"
                if distance_km < 0.1
                else f"{distance_km:.1f} km away"
            )
            if distance_km is not None
            else ""
        ),
        directions_url=(
            "https://www.google.com/maps/dir/?"
            + urlencode({"api": "1", "destination": destination})
        ),
    )


def _customer_store_material_view(
    product,
    category_name,
    category_status,
    latest_price_change,
):
    category = (
        category_name
        if category_name and category_status == "active"
        else "Other materials"
    )
    classification = (
        product.classification.classification_name
        if product.classification and product.classification.status == "active"
        else ""
    )
    unit = (
        product.measurement_unit.abbreviation
        if product.measurement_unit
        else ""
    )
    price_change_label = "Price history unavailable"
    price_change_tone = ""
    previous_price = None
    if latest_price_change and latest_price_change.new_price == product.retail_price:
        previous_price = latest_price_change.old_price
        difference = product.retail_price - previous_price
        if difference == 0:
            price_change_label = "No change (0%)"
        else:
            percentage = (
                f" ({abs(difference / previous_price * 100):.1f}%)"
                if previous_price > 0
                else ""
            )
            sign = "+" if difference > 0 else "-"
            price_change_tone = "up" if difference > 0 else "down"
            price_change_label = (
                f"{sign} ₱{abs(difference):,.2f}{percentage}"
            )

    tags = []
    for tag in (category, classification):
        if tag and tag != "Other materials" and tag not in tags:
            tags.append(tag)
    return SimpleNamespace(
        id=product.product_id,
        name=product.product_name,
        brand=product.brand,
        specification=product.specification,
        description=product.description,
        image_url=product.image_url,
        price=product.retail_price,
        previous_price=previous_price,
        price_change_label=price_change_label,
        price_change_tone=price_change_tone,
        category=category,
        classification=classification,
        unit=unit,
        stock_quantity=product.stock_quantity,
        stock_label=(
            f"{product.stock_quantity} {unit}"
            if unit
            else f"{product.stock_quantity} available"
        ),
        updated_at=product.updated_at,
        tags=tags,
    )


def _customer_store_profile(store_owner_id):
    return db.session.execute(
        db.select(User, StoreDetails)
        .outerjoin(StoreDetails, StoreDetails.owner_id == User.id)
        .where(
            User.id == store_owner_id,
            *_verified_marketplace_owner_filters(),
        )
    ).first()


def _customer_store_response(template_name, **context):
    response = make_response(render_template(template_name, **context))
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _marketplace_search_matches(search_term):
    escaped_term = (
        search_term.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
    search_pattern = f"%{escaped_term}%"
    search_relevance_order = case(
        (
            Product.product_name.ilike(
                escaped_term,
                escape="\\",
            ),
            0,
        ),
        (
            Product.product_name.ilike(
                f"{escaped_term}%",
                escape="\\",
            ),
            1,
        ),
        (
            Product.product_name.ilike(search_pattern, escape="\\"),
            2,
        ),
        (
            or_(
                Product.brand.ilike(search_pattern, escape="\\"),
                Product.specification.ilike(
                    search_pattern,
                    escape="\\",
                ),
            ),
            3,
        ),
        else_=4,
    )
    product_search_matches = (
        db.select(Product.product_id)
        .where(
            or_(
                Product.product_name.ilike(search_pattern, escape="\\"),
                Product.brand.ilike(search_pattern, escape="\\"),
                Product.specification.ilike(search_pattern, escape="\\"),
            )
        )
        .union_all(
            db.select(Product.product_id)
            .join(
                Category,
                and_(
                    Category.category_id == Product.category_id,
                    Category.owner_id == Product.owner_id,
                ),
            )
            .where(
                Category.category_name.ilike(
                    search_pattern,
                    escape="\\",
                )
            ),
            db.select(Product.product_id)
            .join(User, User.id == Product.owner_id)
            .where(
                or_(
                    User.store_name.ilike(search_pattern, escape="\\"),
                    User.first_name.ilike(search_pattern, escape="\\"),
                    User.last_name.ilike(search_pattern, escape="\\"),
                )
            ),
            db.select(Product.product_id)
            .join(StoreDetails, StoreDetails.owner_id == Product.owner_id)
            .where(
                or_(
                    StoreDetails.store_name.ilike(
                        search_pattern,
                        escape="\\",
                    ),
                    StoreDetails.city_municipality.ilike(
                        search_pattern,
                        escape="\\",
                    ),
                )
            ),
        )
    )
    return product_search_matches, search_relevance_order


def _render_marketplace(
    *,
    customer_dashboard=False,
    listing_page="landing",
    customer_deliveries=None,
    comparison_list=None,
):
    eligible_product_filters = _eligible_marketplace_product_filters()
    verified_owner_filters = _verified_marketplace_owner_filters()
    store_rows = db.session.execute(
        db.select(
            User.id,
            User.store_name,
            User.store_location,
            StoreDetails.store_name,
            StoreDetails.store_image_url,
            StoreDetails.street_address,
            StoreDetails.barangay,
            StoreDetails.city_municipality,
            StoreDetails.province,
            StoreDetails.postal_code,
            StoreDetails.latitude,
            StoreDetails.longitude,
        )
        .outerjoin(StoreDetails, StoreDetails.owner_id == User.id)
        .where(*verified_owner_filters)
        .order_by(func.lower(User.store_name), User.id)
    ).all()
    featured_stores = [
        SimpleNamespace(
            id=owner_id,
            name=details_name or account_name,
            location=(
                ", ".join(
                    part
                    for part in (city_municipality, province)
                    if part
                )
                or account_location
                or "Location not provided"
            ),
            latitude=latitude,
            longitude=longitude,
            directions_url=(
                "https://www.google.com/maps/dir/?"
                + urlencode(
                    {
                        "api": "1",
                        "destination": (
                            f"{latitude},{longitude}"
                            if latitude is not None and longitude is not None
                            else ", ".join(
                                part.strip()
                                for part in (
                                    street_address,
                                    barangay,
                                    city_municipality,
                                    province,
                                    postal_code,
                                )
                                if part and part.strip()
                            )
                            or account_location
                            or account_name
                        ),
                    }
                )
            ),
            banner_url=store_image_url,
            is_verified=True,
        )
        for (
            owner_id,
            account_name,
            account_location,
            details_name,
            store_image_url,
            street_address,
            barangay,
            city_municipality,
            province,
            postal_code,
            latitude,
            longitude,
        ) in store_rows
    ]
    verified_store_names = {store.id: store.name for store in featured_stores}
    store_value = request.args.get("store", "").strip()
    try:
        selected_store_id = int(store_value) if store_value else None
    except ValueError:
        selected_store_id = None
    if selected_store_id not in verified_store_names:
        selected_store_id = None

    categories_with_active_listings = (
        db.select(Product.category_id)
        .join(User, User.id == Product.owner_id)
        .join(
            Category,
            and_(
                Category.category_id == Product.category_id,
                Category.owner_id == Product.owner_id,
            ),
        )
        .where(
            *eligible_product_filters,
            Category.status == "active",
            Product.category_id.is_not(None),
        )
        .distinct()
    )
    category_rows = db.session.execute(
        db.select(
            Category.category_id,
            Category.category_name,
            Category.image_url,
            Category.owner_id,
        )
        .join(User, User.id == Category.owner_id)
        .where(
            *verified_owner_filters,
            Category.status == "active",
            Category.category_id.in_(categories_with_active_listings),
        )
        .order_by(Category.category_id, Category.owner_id)
    ).all()
    category_groups = {}
    category_keys_by_id = {}
    category_owners_by_id = {}
    for category_id, category_name, image_url, owner_id in category_rows:
        if selected_store_id is not None and owner_id != selected_store_id:
            continue
        normalized_name = _normalize_category_name(category_name)
        if not normalized_name:
            continue
        category_key = f"category:{normalized_name}"
        group = category_groups.setdefault(
            category_key,
            {
                "name": " ".join(category_name.split()),
                "image_url": None,
                "product_count": 0,
                "owner_ids": set(),
                "category_ids": set(),
            },
        )
        group["owner_ids"].add(owner_id)
        group["category_ids"].add(category_id)
        category_keys_by_id[category_id] = category_key
        category_owners_by_id[category_id] = owner_id
        if not group["image_url"] and image_url:
            group["image_url"] = image_url

    if category_keys_by_id:
        category_product_rows = db.session.execute(
            db.select(
                Product.category_id,
                Product.owner_id,
                func.count(Product.product_id),
            )
            .join(User, User.id == Product.owner_id)
            .where(
                *eligible_product_filters,
                Product.category_id.in_(category_keys_by_id),
            )
            .group_by(Product.category_id, Product.owner_id)
        ).all()
        for category_id, owner_id, product_count in category_product_rows:
            if category_owners_by_id.get(category_id) != owner_id:
                continue
            category_key = category_keys_by_id[category_id]
            category_groups[category_key]["product_count"] += product_count

    uncategorized_filters = (
        (Product.owner_id == selected_store_id,)
        if selected_store_id is not None
        else ()
    )
    uncategorized_rows = db.session.execute(
        db.select(Product.owner_id, func.count(Product.product_id))
        .join(User, User.id == Product.owner_id)
        .outerjoin(
            Category,
            and_(
                Category.category_id == Product.category_id,
                Category.owner_id == Product.owner_id,
            ),
        )
        .where(
            *eligible_product_filters,
            *uncategorized_filters,
            or_(Category.category_id.is_(None), Category.status != "active"),
        )
        .group_by(Product.owner_id)
    ).all()
    uncategorized_product_count = sum(count for _, count in uncategorized_rows)
    uncategorized_owner_ids = {owner_id for owner_id, _ in uncategorized_rows}
    if uncategorized_product_count:
        category_groups[OTHER_CATEGORY_KEY] = {
            "name": "Iba pang materyales",
            "image_url": None,
            "product_count": uncategorized_product_count,
            "owner_ids": uncategorized_owner_ids,
            "category_ids": set(),
        }

    categories = [
        SimpleNamespace(
            id=key,
            name=group["name"],
            image_url=group["image_url"],
            icon="bi-box-seam" if key == OTHER_CATEGORY_KEY else "bi-grid",
            count_label=(
                f'{group["product_count"]} '
                f'{"product" if group["product_count"] == 1 else "products"} · '
                f'{len(group["owner_ids"])} '
                f'{"store" if len(group["owner_ids"]) == 1 else "stores"}'
            ),
        )
        for key, group in category_groups.items()
    ]
    categories.sort(key=lambda category: (category.name.casefold(), category.name))

    selected_category = request.args.get("category", "").strip()
    if selected_category not in category_groups:
        selected_category = ""
    search_term = request.args.get("q", "").strip()[:100]
    selected_min_price = _parse_marketplace_price(request.args.get("min_price", ""))
    selected_max_price = _parse_marketplace_price(request.args.get("max_price", ""))
    if (
        selected_min_price is not None
        and selected_max_price is not None
        and selected_min_price > selected_max_price
    ):
        selected_min_price, selected_max_price = (
            selected_max_price,
            selected_min_price,
        )

    product_statement = (
        db.select(
            Product,
            StoreDetails.store_name,
            StoreDetails.city_municipality,
        )
        .join(User, User.id == Product.owner_id)
        .outerjoin(
            Category,
            and_(
                Category.category_id == Product.category_id,
                Category.owner_id == Product.owner_id,
            ),
        )
        .outerjoin(StoreDetails, StoreDetails.owner_id == User.id)
        .options(
            selectinload(Product.category),
            joinedload(Product.measurement_unit),
            joinedload(Product.owner),
        )
        .where(*eligible_product_filters)
    )
    count_statement = (
        db.select(func.count(Product.product_id))
        .join(User, User.id == Product.owner_id)
        .outerjoin(
            Category,
            and_(
                Category.category_id == Product.category_id,
                Category.owner_id == Product.owner_id,
            ),
        )
        .where(*eligible_product_filters)
    )
    if selected_category == OTHER_CATEGORY_KEY:
        other_products = or_(
            Category.category_id.is_(None),
            Category.status != "active",
        )
        product_statement = product_statement.where(other_products)
        count_statement = count_statement.where(other_products)
    elif selected_category:
        category_ids = category_groups[selected_category]["category_ids"]
        product_statement = product_statement.where(
            Category.category_id.in_(category_ids)
        )
        count_statement = count_statement.where(
            Category.category_id.in_(category_ids)
        )

    if selected_store_id is not None:
        product_statement = product_statement.where(
            Product.owner_id == selected_store_id
        )
        count_statement = count_statement.where(
            Product.owner_id == selected_store_id
        )

    search_relevance_order = None
    if search_term:
        product_search_matches, search_relevance_order = (
            _marketplace_search_matches(search_term)
        )
        product_statement = product_statement.where(
            Product.product_id.in_(product_search_matches)
        )
        count_statement = count_statement.where(
            Product.product_id.in_(product_search_matches)
        )

    if selected_min_price is not None:
        product_statement = product_statement.where(
            Product.retail_price >= selected_min_price
        )
        count_statement = count_statement.where(
            Product.retail_price >= selected_min_price
        )
    if selected_max_price is not None:
        product_statement = product_statement.where(
            Product.retail_price <= selected_max_price
        )
        count_statement = count_statement.where(
            Product.retail_price <= selected_max_price
        )

    page_size = (
        CUSTOMER_MATERIALS_PAGE_SIZE
        if customer_dashboard and listing_page == "materials"
        else MARKETPLACE_PAGE_SIZE
    )
    total_product_count = db.session.scalar(count_statement) or 0
    page_count = max(1, ceil(total_product_count / page_size))
    try:
        page = max(1, int(request.args.get("page", "1")))
    except ValueError:
        page = 1
    page = min(page, page_count)
    product_order = []
    if search_relevance_order is not None:
        product_order.append(search_relevance_order.asc())
    product_order.extend(
        (Product.updated_at.desc(), Product.product_id.desc())
    )
    product_rows = db.session.execute(
        product_statement.order_by(*product_order)
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    popular_materials = []
    for product, store_name, city_municipality in product_rows:
        category_is_active = (
            product.category is not None
            and product.category.owner_id == product.owner_id
            and product.category.status == "active"
        )
        category_name = (
            product.category.category_name
            if category_is_active
            else "Iba pang materyales"
        )
        category_key = (
            f"category:{_normalize_category_name(category_name)}"
            if category_is_active
            else OTHER_CATEGORY_KEY
        )
        store_label = (
            store_name
            or product.owner.store_name
            or product.owner.full_name
            or "Local hardware store"
        ).strip()
        if city_municipality:
            store_label = f"{store_label} · {city_municipality}"
        specification_parts = []
        if product.brand:
            specification_parts.append(product.brand)
        specification_parts.append(product.specification)
        if product.measurement_unit:
            specification_parts.append(product.measurement_unit.abbreviation)
        price_label = f"₱{product.retail_price:,.2f}"
        if product.measurement_unit:
            price_label += f" / {product.measurement_unit.abbreviation}"
        popular_materials.append(
            SimpleNamespace(
                product_id=product.product_id,
                name=product.product_name,
                image_url=product.image_url,
                category_name=category_name,
                category_key=category_key,
                spec_label=" · ".join(specification_parts),
                price_label=price_label,
                stores_label=store_label,
                stock_label=(
                    f"{product.stock_quantity:,} "
                    f"{product.measurement_unit.abbreviation if product.measurement_unit else 'units'}"
                ),
                stock_quantity=product.stock_quantity,
                description=product.description or "",
            )
        )

    collection_categories = categories
    if listing_page == "categories" and search_term:
        normalized_search = search_term.casefold()
        collection_categories = [
            category
            for category in categories
            if normalized_search in category.name.casefold()
        ]

    store_locations = sorted(
        {store.location for store in featured_stores if store.location}
    )
    selected_store_location = request.args.get("location", "").strip()
    if selected_store_location not in store_locations:
        selected_store_location = ""

    collection_stores = featured_stores
    if listing_page == "stores":
        if selected_store_location:
            collection_stores = [
                store
                for store in collection_stores
                if store.location == selected_store_location
            ]
        if search_term:
            normalized_search = search_term.casefold()
            collection_stores = [
                store
                for store in collection_stores
                if normalized_search in store.name.casefold()
                or normalized_search in store.location.casefold()
            ]

    marketplace_endpoint = (
        "main.customer_dashboard" if customer_dashboard else "main.landing"
    )
    template_names = {
        "landing": (
            "customer/material_discovery.html"
            if customer_dashboard
            else "pages/landing.html"
        ),
        "categories": (
            "customer/categories.html"
            if customer_dashboard
            else "pages/marketplace/all_categories.html"
        ),
        "materials": (
            "customer/materials.html"
            if customer_dashboard
            else "pages/marketplace/all_materials.html"
        ),
        "stores": "pages/marketplace/all_stores.html",
    }
    return render_template(
        template_names[listing_page],
        categories=categories,
        collection_categories=collection_categories,
        popular_materials=popular_materials,
        featured_stores=featured_stores,
        collection_stores=collection_stores,
        store_locations=store_locations,
        selected_store_location=selected_store_location,
        customer_dashboard=customer_dashboard,
        listing_page=listing_page,
        marketplace_endpoint=marketplace_endpoint,
        search_term=search_term,
        selected_category=selected_category,
        selected_category_name=(
            category_groups[selected_category]["name"] if selected_category else ""
        ),
        selected_store_id=selected_store_id,
        selected_store_name=(
            verified_store_names[selected_store_id]
            if selected_store_id is not None
            else ""
        ),
        selected_min_price=selected_min_price,
        selected_max_price=selected_max_price,
        product_page=page,
        product_page_count=page_count,
        total_product_count=total_product_count,
        customer_deliveries=customer_deliveries or [],
        comparison_list=comparison_list,
        mapbox_public_token=current_app.config.get("MAPBOX_PUBLIC_TOKEN", ""),
    )


@main_bp.get("/")
def landing():
    if current_user.is_authenticated:
        return redirect(role_dashboard_url(current_user.role))
    return _render_marketplace()


@main_bp.get("/customer/material-search-suggestions")
@login_required
@limiter.limit("30 per minute")
def customer_material_search_suggestions():
    if current_user.role != UserRole.CUSTOMER.value:
        return jsonify(error="Customer access is required."), 403

    search_term = request.args.get("q", "").strip()[:100]
    if len(search_term) < MIN_SEARCH_SUGGESTION_LENGTH:
        response = jsonify(suggestions=[])
        response.headers["Cache-Control"] = "private, no-store"
        return response

    product_search_matches, search_relevance_order = (
        _marketplace_search_matches(search_term)
    )
    product_filters = list(_eligible_marketplace_product_filters())

    store_value = request.args.get("store", "").strip()
    try:
        selected_store_id = int(store_value) if store_value else None
    except ValueError:
        selected_store_id = None
    if selected_store_id is not None:
        verified_store_id = db.session.scalar(
            db.select(User.id).where(
                User.id == selected_store_id,
                *_verified_marketplace_owner_filters(),
            )
        )
        if verified_store_id is not None:
            product_filters.append(Product.owner_id == verified_store_id)
        else:
            selected_store_id = None

    selected_min_price = _parse_marketplace_price(
        request.args.get("min_price", "")
    )
    selected_max_price = _parse_marketplace_price(
        request.args.get("max_price", "")
    )
    if (
        selected_min_price is not None
        and selected_max_price is not None
        and selected_min_price > selected_max_price
    ):
        selected_min_price, selected_max_price = (
            selected_max_price,
            selected_min_price,
        )
    if selected_min_price is not None:
        product_filters.append(Product.retail_price >= selected_min_price)
    if selected_max_price is not None:
        product_filters.append(Product.retail_price <= selected_max_price)

    selected_category = request.args.get("category", "").strip()
    if selected_category == OTHER_CATEGORY_KEY:
        product_filters.append(
            or_(
                Category.category_id.is_(None),
                Category.status != "active",
            )
        )
    elif selected_category.startswith("category:"):
        normalized_category = selected_category[len("category:") :]
        category_rows = db.session.execute(
            db.select(
                Category.category_id,
                Category.category_name,
                Category.owner_id,
            )
            .join(User, User.id == Category.owner_id)
            .where(
                Category.status == "active",
                *_verified_marketplace_owner_filters(),
            )
        ).all()
        matching_category_ids = [
            category_id
            for category_id, category_name, owner_id in category_rows
            if _normalize_category_name(category_name) == normalized_category
            and (selected_store_id is None or owner_id == selected_store_id)
        ]
        if matching_category_ids:
            product_filters.append(
                Category.category_id.in_(matching_category_ids)
            )

    result_rows = db.session.execute(
        db.select(
            Product.product_id,
            Product.product_name,
            Product.brand,
            Product.specification,
            Product.image_url,
            Product.retail_price,
            Category.category_name,
            Category.status,
            StoreDetails.store_name,
            StoreDetails.city_municipality,
            User.store_name,
            User.first_name,
            User.last_name,
        )
        .join(User, User.id == Product.owner_id)
        .outerjoin(
            Category,
            and_(
                Category.category_id == Product.category_id,
                Category.owner_id == Product.owner_id,
            ),
        )
        .outerjoin(StoreDetails, StoreDetails.owner_id == User.id)
        .where(
            *product_filters,
            Product.product_id.in_(product_search_matches),
        )
        .order_by(
            search_relevance_order.asc(),
            Product.updated_at.desc(),
            Product.product_id.desc(),
        )
        .limit(MARKETPLACE_SEARCH_SUGGESTION_LIMIT)
    ).all()

    product_image_filter = current_app.jinja_env.filters["product_image_src"]
    suggestions = []
    for (
        product_id,
        product_name,
        brand,
        specification,
        image_reference,
        retail_price,
        category_name,
        category_status,
        details_store_name,
        city_municipality,
        account_store_name,
        first_name,
        last_name,
    ) in result_rows:
        store_label = (
            details_store_name
            or account_store_name
            or f"{first_name} {last_name}".strip()
            or "Local hardware store"
        )
        if city_municipality:
            store_label = f"{store_label} · {city_municipality}"
        suggestions.append(
            {
                "product_id": product_id,
                "name": product_name,
                "brand": brand or "",
                "specification": specification,
                "category": (
                    category_name
                    if category_name and category_status == "active"
                    else "Iba pang materyales"
                ),
                "store": store_label,
                "price": f"₱{retail_price:,.2f}",
                "image_url": (
                    product_image_filter(image_reference)
                    if image_reference
                    else url_for(
                        "static",
                        filename="images/product-placeholder.svg",
                    )
                ),
            }
        )

    response = jsonify(suggestions=suggestions)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@main_bp.get("/customer/dashboard")
@login_required
def customer_dashboard():
    if current_user.role != UserRole.CUSTOMER.value:
        return redirect(role_dashboard_url(current_user.role))
    customer_deliveries = db.session.scalars(
        db.select(Delivery)
        .join(Order, Order.order_id == Delivery.order_id)
        .options(joinedload(Delivery.order), joinedload(Delivery.driver))
        .where(
            Order.customer_id == current_user.id,
            Delivery.status.in_(("scheduled", "out_for_delivery", "delivered")),
        )
        .order_by(Delivery.delivery_date.desc(), Delivery.delivery_id.desc())
        .limit(4)
    ).unique().all()
    return _render_marketplace(
        customer_dashboard=True,
        customer_deliveries=customer_deliveries,
    )


def _render_collection(listing_page):
    customer_dashboard = (
        current_user.is_authenticated
        and current_user.role == UserRole.CUSTOMER.value
    )
    comparison_list = None
    raw_comparison_list_id = request.args.get("comparison_list_id", "").strip()
    if raw_comparison_list_id:
        if not customer_dashboard:
            abort(404)
        try:
            comparison_list_id = int(raw_comparison_list_id)
        except ValueError:
            abort(404)
        comparison_list = _customer_comparison_list_for_user(
            comparison_list_id
        )
        if comparison_list is None:
            abort(404)
    return _render_marketplace(
        customer_dashboard=customer_dashboard,
        listing_page=listing_page,
        comparison_list=comparison_list,
    )


@main_bp.get("/categories")
def all_categories():
    return _render_collection("categories")


@main_bp.get("/materials")
def all_materials():
    return _render_collection("materials")


@main_bp.get("/stores")
def all_stores():
    return _render_collection("stores")


@main_bp.route("/customer/stores", methods=["GET", "POST"])
@login_required
@limiter.limit("30 per minute")
def customer_stores():
    if current_user.role != UserRole.CUSTOMER.value:
        return redirect(role_dashboard_url(current_user.role))

    location_query = ""
    search_radius = CUSTOMER_STORE_SEARCH_RADIUS_OPTIONS[0]
    latitude = None
    longitude = None
    stores = []
    has_searched = request.method == "POST"
    location_error = ""

    if has_searched:
        location_query = request.form.get("location", "").strip()
        try:
            if len(location_query) > 100:
                raise ValueError("Location must be 100 characters or fewer.")
            search_radius = int(request.form.get("radius", search_radius))
            if search_radius not in CUSTOMER_STORE_SEARCH_RADIUS_OPTIONS:
                raise ValueError("Choose a supported search radius.")
            latitude = _customer_store_coordinate(
                request.form.get("latitude"),
                -90,
                90,
            )
            longitude = _customer_store_coordinate(
                request.form.get("longitude"),
                -180,
                180,
            )
            if (latitude is None) != (longitude is None):
                raise ValueError(
                    "Location coordinates are incomplete. Try sharing your location again."
                )
            if latitude is None and not location_query:
                raise ValueError("Enter a city or use your current location.")
        except ValueError as exc:
            location_error = str(exc)
        else:
            store_rows = db.session.execute(
                db.select(User, StoreDetails)
                .outerjoin(StoreDetails, StoreDetails.owner_id == User.id)
                .where(*_verified_marketplace_owner_filters())
            ).all()
            normalized_location = location_query.casefold()
            for owner, details in store_rows:
                distance_km = None
                if latitude is not None and longitude is not None:
                    if details is None:
                        continue
                    distance_km = _customer_store_distance_km(
                        latitude,
                        longitude,
                        details.latitude,
                        details.longitude,
                    )
                    if distance_km is None or distance_km > search_radius:
                        continue
                elif (
                    normalized_location
                    not in " ".join(
                        (
                            owner.store_name or "",
                            owner.store_location or "",
                            details.street_address if details else "",
                            (details.barangay or "") if details else "",
                            (details.city_municipality or "") if details else "",
                            (details.province or "") if details else "",
                        )
                    ).casefold()
                ):
                    continue
                stores.append(
                    _customer_store_view(
                        owner,
                        details,
                        distance_km=distance_km,
                    )
                )
            stores.sort(
                key=lambda store: (
                    store.distance_km
                    if store.distance_km is not None
                    else float("inf"),
                    store.name.casefold(),
                    store.id,
                )
            )

    response = _customer_store_response(
        "customer/nearby_stores.html",
        stores=stores,
        location_query=location_query,
        search_radius=search_radius,
        radius_options=CUSTOMER_STORE_SEARCH_RADIUS_OPTIONS,
        has_searched=has_searched,
        used_current_location=latitude is not None,
        location_error=location_error,
        customer_location=(
            "Current location (used for this search)"
            if latitude is not None
            else location_query or "Location not shared"
        ),
    )
    if location_error:
        response.status_code = 400
    return response


@main_bp.get("/customer/stores/<int:store_owner_id>")
@login_required
@limiter.limit("60 per minute")
def customer_store_detail(store_owner_id):
    if current_user.role != UserRole.CUSTOMER.value:
        return redirect(role_dashboard_url(current_user.role))
    profile = _customer_store_profile(store_owner_id)
    if profile is None:
        abort(404)
    owner, details = profile
    store = _customer_store_view(owner, details)
    product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            Product.owner_id == owner.id,
            Product.product_status == "active",
            Product.stock_quantity > 0,
        )
    )
    return _customer_store_response(
        "customer/store_detail.html",
        store=store,
        product_count=product_count or 0,
        customer_location="Location not shared",
    )


@main_bp.get("/customer/stores/<int:store_owner_id>/materials")
@login_required
@limiter.limit("60 per minute")
def customer_store_materials(store_owner_id):
    if current_user.role != UserRole.CUSTOMER.value:
        return redirect(role_dashboard_url(current_user.role))
    profile = _customer_store_profile(store_owner_id)
    if profile is None:
        abort(404)
    owner, details = profile
    store = _customer_store_view(owner, details)

    search_term = request.args.get("q", "").strip()[:100]
    categories = db.session.execute(
        db.select(Category.category_id, Category.category_name)
        .join(
            Product,
            and_(
                Product.category_id == Category.category_id,
                Product.owner_id == Category.owner_id,
            ),
        )
        .where(
            Category.owner_id == owner.id,
            Category.status == "active",
            Product.product_status == "active",
            Product.stock_quantity > 0,
        )
        .group_by(Category.category_id, Category.category_name)
        .order_by(func.lower(Category.category_name), Category.category_id)
    ).all()
    category_ids = {category_id for category_id, _ in categories}
    try:
        selected_category_id = int(request.args.get("category", ""))
    except ValueError:
        selected_category_id = None
    if selected_category_id not in category_ids:
        selected_category_id = None

    sort_options = {
        "price_low": "Price: Low to High",
        "price_high": "Price: High to Low",
        "name": "Name: A to Z",
    }
    sort_by = request.args.get("sort", "price_low")
    if sort_by not in sort_options:
        sort_by = "price_low"
    view_mode = request.args.get("view", "grid")
    if view_mode not in {"grid", "list"}:
        view_mode = "grid"

    page_value = request.args.get("page", "1")
    try:
        page = max(1, int(page_value))
    except ValueError:
        page = 1
    product_filters = [
        Product.owner_id == owner.id,
        Product.product_status == "active",
        Product.stock_quantity > 0,
    ]
    if selected_category_id is not None:
        product_filters.append(Product.category_id == selected_category_id)
    if search_term:
        escaped_term = search_term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        search_pattern = f"%{escaped_term}%"
        product_filters.append(
            or_(
                Product.product_name.ilike(search_pattern, escape="\\"),
                Product.brand.ilike(search_pattern, escape="\\"),
                Product.specification.ilike(search_pattern, escape="\\"),
            )
        )
    total_product_count = (
        db.session.scalar(
            db.select(func.count(Product.product_id)).where(*product_filters)
        )
        or 0
    )
    page_count = ceil(total_product_count / CUSTOMER_STORE_MATERIALS_PAGE_SIZE)
    if page_count and page > page_count:
        page = page_count
    sort_columns = {
        "price_low": (Product.retail_price.asc(), func.lower(Product.product_name)),
        "price_high": (
            Product.retail_price.desc(),
            func.lower(Product.product_name),
        ),
        "name": (func.lower(Product.product_name), Product.product_id),
    }
    product_rows = db.session.execute(
        db.select(
            Product,
            Category.category_name,
            Category.status,
        )
        .options(
            joinedload(Product.classification),
            joinedload(Product.measurement_unit),
        )
        .outerjoin(
            Category,
            and_(
                Category.category_id == Product.category_id,
                Category.owner_id == Product.owner_id,
            ),
        )
        .where(*product_filters)
        .order_by(*sort_columns[sort_by], Product.product_id)
        .offset((page - 1) * CUSTOMER_STORE_MATERIALS_PAGE_SIZE)
        .limit(CUSTOMER_STORE_MATERIALS_PAGE_SIZE)
    ).all()
    product_ids = [product.product_id for product, _, _ in product_rows]
    latest_price_by_product = {}
    if product_ids:
        latest_price_changes = (
            db.select(
                PriceHistory.product_id.label("product_id"),
                func.max(PriceHistory.changed_at).label("changed_at"),
            )
            .where(PriceHistory.product_id.in_(product_ids))
            .group_by(PriceHistory.product_id)
            .subquery()
        )
        history_rows = db.session.scalars(
            db.select(PriceHistory)
            .join(
                latest_price_changes,
                and_(
                    PriceHistory.product_id == latest_price_changes.c.product_id,
                    PriceHistory.changed_at == latest_price_changes.c.changed_at,
                ),
            )
            .order_by(PriceHistory.price_history_id.desc())
        ).all()
        for history in history_rows:
            latest_price_by_product.setdefault(history.product_id, history)

    latest_store_price_update = db.session.scalar(
        db.select(func.max(PriceHistory.changed_at))
        .join(Product, Product.product_id == PriceHistory.product_id)
        .where(
            Product.owner_id == owner.id,
            Product.product_status == "active",
            Product.stock_quantity > 0,
        )
    )
    materials = [
        _customer_store_material_view(
            product,
            category_name,
            category_status,
            latest_price_by_product.get(product.product_id),
        )
        for product, category_name, category_status in product_rows
    ]
    return _customer_store_response(
        "customer/store_materials.html",
        store=store,
        materials=materials,
        categories=categories,
        selected_category_id=selected_category_id,
        search_term=search_term,
        sort_by=sort_by,
        sort_options=sort_options,
        view_mode=view_mode,
        page=page,
        page_count=page_count,
        total_product_count=total_product_count,
        latest_store_price_update=latest_store_price_update,
        customer_location="Location not shared",
    )


@main_bp.get("/compare-prices")
@limiter.limit("60 per minute")
def compare_prices():
    if not current_user.is_authenticated:
        flash(
            "Create an account or log in to compare prices across hardware stores.",
            "info",
        )
        return redirect(url_for("auth.register"))
    if current_user.role != UserRole.CUSTOMER.value:
        flash("Price comparison is available to customer accounts.", "warning")
        return redirect(role_dashboard_url(current_user.role))

    comparison_lists = db.session.execute(
        db.select(CustomerComparisonList)
        .options(selectinload(CustomerComparisonList.items))
        .where(CustomerComparisonList.customer_id == current_user.id)
        .order_by(
            CustomerComparisonList.updated_at.desc(),
            CustomerComparisonList.list_id.desc(),
        )
    ).scalars().all()
    raw_list_id = request.args.get("list_id", "").strip()
    if raw_list_id:
        try:
            list_id = int(raw_list_id)
        except ValueError:
            abort(404)
        comparison_list = next(
            (item for item in comparison_lists if item.list_id == list_id),
            None,
        )
        if comparison_list is None:
            abort(404)
    else:
        comparison_list = comparison_lists[0] if comparison_lists else None

    stores, matched_item_count = (
        _comparison_store_offers(comparison_list)
        if comparison_list
        else ([], 0)
    )
    complete_stores = [store for store in stores if store["complete"]]
    raw_store_page = request.args.get("store_page", "1").strip()
    try:
        requested_store_page = int(raw_store_page)
    except ValueError:
        abort(400)
    if requested_store_page < 1:
        abort(400)
    total_store_count = len(stores)
    store_page_count = max(
        1,
        (
            total_store_count + CUSTOMER_COMPARISON_STORES_PER_PAGE - 1
        )
        // CUSTOMER_COMPARISON_STORES_PER_PAGE,
    )
    store_page = min(requested_store_page, store_page_count)
    store_page_offset = (
        store_page - 1
    ) * CUSTOMER_COMPARISON_STORES_PER_PAGE
    page_stores = stores[
        store_page_offset : store_page_offset
        + CUSTOMER_COMPARISON_STORES_PER_PAGE
    ]
    lowest_total_store = min(
        complete_stores,
        key=lambda store: (store["subtotal"], store["name"].casefold()),
        default=None,
    )
    return render_template(
        "customer/compare_prices.html",
        comparison_lists=comparison_lists,
        comparison_list=comparison_list,
        stores=page_stores,
        total_store_count=total_store_count,
        store_page=store_page,
        store_page_count=store_page_count,
        store_page_start=store_page_offset + 1 if total_store_count else 0,
        store_page_end=min(
            store_page_offset + CUSTOMER_COMPARISON_STORES_PER_PAGE,
            total_store_count,
        ),
        complete_stores=complete_stores,
        lowest_total_store=lowest_total_store,
        matched_item_count=matched_item_count,
        initial_search=request.args.get("q", "").strip()[:100],
        total_quantity=(
            sum(item.quantity for item in comparison_list.items)
            if comparison_list
            else 0
        ),
    )


def _customer_comparison_access_response():
    if not current_user.is_authenticated:
        flash(
            "Create an account or log in to compare prices across hardware stores.",
            "info",
        )
        return redirect(url_for("auth.register"))
    if current_user.role != UserRole.CUSTOMER.value:
        flash("Price comparison is available to customer accounts.", "warning")
        return redirect(role_dashboard_url(current_user.role))
    return None


def _customer_comparison_list_for_user(list_id):
    return db.session.scalar(
        db.select(CustomerComparisonList)
        .options(selectinload(CustomerComparisonList.items))
        .where(
            CustomerComparisonList.list_id == list_id,
            CustomerComparisonList.customer_id == current_user.id,
        )
    )


def _comparison_text_key(value):
    return " ".join((value or "").split()).casefold()


def _comparison_unit_label(abbreviation, unit_name):
    return (abbreviation or unit_name or "unit").strip()


def _comparison_marketplace_product_query():
    return (
        db.select(
            Product,
            Category.category_name,
            MeasurementUnit.abbreviation,
            MeasurementUnit.unit_name,
            User.store_name,
            StoreDetails.store_name,
        )
        .join(User, User.id == Product.owner_id)
        .outerjoin(
            Category,
            and_(
                Category.category_id == Product.category_id,
                Category.owner_id == Product.owner_id,
            ),
        )
        .outerjoin(
            MeasurementUnit,
            MeasurementUnit.unit_id == Product.measurement_unit_id,
        )
        .outerjoin(StoreDetails, StoreDetails.owner_id == User.id)
        .where(
            Product.product_status == "active",
            Product.stock_quantity > 0,
            *_verified_marketplace_owner_filters(),
            or_(Product.category_id.is_(None), Category.status == "active"),
        )
    )


def _comparison_material_key(product_name, brand, specification, unit):
    return (
        _comparison_text_key(product_name),
        _comparison_text_key(brand),
        _comparison_text_key(specification),
        _comparison_text_key(unit),
    )


def _add_comparison_product(comparison_list, product_row, quantity=1):
    if len(comparison_list.items) >= CUSTOMER_COMPARISON_MAX_ITEMS:
        return "full", None

    (
        product,
        category_name,
        unit_abbreviation,
        unit_name,
        _owner_store_name,
        _details_store_name,
    ) = product_row
    product_name = product.product_name.strip()
    brand = (product.brand or "").strip() or None
    specification = (product.specification or "").strip()
    unit = _comparison_unit_label(unit_abbreviation, unit_name)
    material_key = _comparison_material_key(
        product_name,
        brand,
        specification,
        unit,
    )
    if any(
        _comparison_material_key(
            item.product_name,
            item.brand,
            item.specification,
            item.unit,
        )
        == material_key
        for item in comparison_list.items
    ):
        return "duplicate", product_name

    db.session.add(
        CustomerComparisonItem(
            comparison_list=comparison_list,
            product_id=product.product_id,
            product_name=product_name,
            brand=brand,
            specification=specification,
            unit=unit,
            category_name=category_name,
            image_url=product.image_url,
            quantity=quantity,
            sort_order=len(comparison_list.items),
        )
    )
    comparison_list.updated_at = datetime.now(UTC)
    return "added", product_name


def _comparison_search_results(comparison_list, search_term):
    if len(search_term) < 2:
        return []

    escaped_term = (
        search_term.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
    search_pattern = f"%{escaped_term}%"
    existing_product_ids = {
        item.product_id for item in comparison_list.items if item.product_id
    }
    existing_keys = {
        _comparison_material_key(
            item.product_name,
            item.brand,
            item.specification,
            item.unit,
        )
        for item in comparison_list.items
    }
    seen_material_keys = set()
    rows = db.session.execute(
        _comparison_marketplace_product_query()
        .where(
            or_(
                Product.product_name.ilike(search_pattern, escape="\\"),
                Product.brand.ilike(search_pattern, escape="\\"),
                Product.specification.ilike(search_pattern, escape="\\"),
                Category.category_name.ilike(search_pattern, escape="\\"),
            )
        )
        .order_by(
            func.lower(Product.product_name),
            func.lower(Product.brand),
            func.lower(User.store_name),
            Product.product_id,
        )
        .limit(100)
    ).all()
    results = []
    for (
        product,
        category_name,
        unit_abbreviation,
        unit_name,
        owner_store_name,
        details_store_name,
    ) in rows:
        unit = _comparison_unit_label(unit_abbreviation, unit_name)
        material_key = _comparison_material_key(
            product.product_name,
            product.brand,
            product.specification,
            unit,
        )
        if (
            product.product_id in existing_product_ids
            or material_key in existing_keys
            or material_key in seen_material_keys
        ):
            continue
        seen_material_keys.add(material_key)
        results.append(
            SimpleNamespace(
                product=product,
                category_name=category_name,
                unit=unit,
                store_name=details_store_name or owner_store_name,
            )
        )
    return results


def _render_customer_comparison_editor(comparison_list, status=200):
    search_term = request.args.get("q", "").strip()[:100]
    updated_at = comparison_list.updated_at
    if updated_at.tzinfo is None:
        updated_at = updated_at.replace(tzinfo=UTC)
    last_updated_label = updated_at.astimezone(
        timezone(timedelta(hours=8), "PHT")
    ).strftime("%b %d, %Y, %I:%M %p PHT")
    return (
        render_template(
            "customer/compare_list_edit.html",
            comparison_list=comparison_list,
            search_term=search_term,
            product_results=_comparison_search_results(
                comparison_list,
                search_term,
            ),
            total_quantity=sum(item.quantity for item in comparison_list.items),
            max_items=CUSTOMER_COMPARISON_MAX_ITEMS,
            max_quantity=CUSTOMER_COMPARISON_MAX_QUANTITY,
            last_updated_label=last_updated_label,
        ),
        status,
    )


def _comparison_store_offers(comparison_list):
    if not comparison_list or not comparison_list.items:
        return [], 0

    stores_by_id = {}
    for item in comparison_list.items:
        item_name = (item.product_name or "").strip().lower()
        item_brand = (item.brand or "").strip().lower()
        item_specification = (item.specification or "").strip().lower()
        item_unit = _comparison_text_key(item.unit)
        brand_match = func.lower(func.trim(Product.brand)) == item_brand
        if not item_brand:
            brand_match = or_(Product.brand.is_(None), brand_match)
        offer_rows = db.session.execute(
            db.select(
                Product,
                User,
                Category,
                StoreDetails,
                MeasurementUnit.abbreviation,
                MeasurementUnit.unit_name,
            )
            .join(User, User.id == Product.owner_id)
            .outerjoin(
                Category,
                and_(
                    Category.category_id == Product.category_id,
                    Category.owner_id == Product.owner_id,
                ),
            )
            .outerjoin(StoreDetails, StoreDetails.owner_id == User.id)
            .outerjoin(
                MeasurementUnit,
                MeasurementUnit.unit_id == Product.measurement_unit_id,
            )
            .where(
                Product.product_status == "active",
                *_verified_marketplace_owner_filters(),
                or_(Product.category_id.is_(None), Category.status == "active"),
                func.lower(func.trim(Product.product_name)) == item_name,
                brand_match,
                func.lower(func.trim(Product.specification))
                == item_specification,
            )
            .order_by(
                Product.retail_price,
                Product.stock_quantity.desc(),
                Product.product_id,
            )
        ).all()
        for (
            product,
            owner,
            _category,
            details,
            unit_abbreviation,
            unit_name,
        ) in offer_rows:
            unit = _comparison_unit_label(unit_abbreviation, unit_name)
            if _comparison_text_key(unit) != item_unit:
                continue
            store = stores_by_id.get(owner.id)
            if store is None:
                store_name = (
                    (details.store_name if details else None)
                    or owner.store_name
                    or "Verified hardware store"
                )
                city = details.city_municipality if details else owner.store_location
                province = details.province if details else None
                location = ", ".join(
                    part.strip()
                    for part in (city, province)
                    if part and part.strip()
                )
                store = {
                    "owner_id": owner.id,
                    "name": store_name,
                    "location": location,
                    "offers": {},
                }
                stores_by_id[owner.id] = store

            offer = SimpleNamespace(
                product=product,
                unit=unit,
                enough_stock=product.stock_quantity >= item.quantity,
            )
            previous_offer = store["offers"].get(item.item_id)
            offer_rank = (
                0 if offer.enough_stock else 1,
                product.retail_price
                if offer.enough_stock
                else -product.stock_quantity,
                product.retail_price,
                product.product_id,
            )
            previous_rank = (
                (
                    0 if previous_offer.enough_stock else 1,
                    previous_offer.product.retail_price
                    if previous_offer.enough_stock
                    else -previous_offer.product.stock_quantity,
                    previous_offer.product.retail_price,
                    previous_offer.product.product_id,
                )
                if previous_offer
                else None
            )
            if previous_rank is None or offer_rank < previous_rank:
                store["offers"][item.item_id] = offer

    stores = list(stores_by_id.values())
    matched_item_count = sum(
        any(item.item_id in store["offers"] for store in stores)
        for item in comparison_list.items
    )
    for store in stores:
        subtotal = Decimal("0.00")
        store["complete"] = True
        store["available_item_count"] = 0
        for item in comparison_list.items:
            offer = store["offers"].get(item.item_id)
            if not offer or not offer.enough_stock:
                store["complete"] = False
                continue
            store["available_item_count"] += 1
            subtotal += offer.product.retail_price * item.quantity
        store["subtotal"] = subtotal.quantize(Decimal("0.01"))
        if not store["complete"]:
            store["subtotal"] = None
    stores.sort(
        key=lambda store: (
            0 if store["complete"] else 1,
            store["subtotal"] if store["complete"] else Decimal("0.00"),
            -store["available_item_count"],
            store["name"].casefold(),
        )
    )
    return stores, matched_item_count


@main_bp.route("/compare-prices/lists/new", methods=["GET", "POST"])
@limiter.limit("30 per minute")
def compare_prices_new():
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response

    if request.method == "POST":
        project_name = request.form.get("project_name", "").strip()
        if not project_name or len(project_name) > 150:
            flash("Enter a project name of 1 to 150 characters.", "warning")
            return (
                render_template(
                    "customer/compare_list_new.html",
                    project_name=project_name,
                    initial_search=request.form.get("q", "").strip()[:100],
                ),
                400,
            )
        comparison_list = CustomerComparisonList(
            customer_id=current_user.id,
            project_name=project_name,
        )
        db.session.add(comparison_list)
        db.session.commit()
        flash("Your comparison list is ready. Add materials to get started.", "success")
        search_term = request.form.get("q", "").strip()[:100]
        return redirect(
            url_for(
                "main.compare_prices_edit",
                list_id=comparison_list.list_id,
                q=search_term or None,
            )
        )

    return render_template(
        "customer/compare_list_new.html",
        project_name="",
        initial_search=request.args.get("q", "").strip()[:100],
    )


@main_bp.route(
    "/compare-prices/lists/<int:list_id>/edit",
    methods=["GET", "POST"],
)
@limiter.limit("60 per minute")
def compare_prices_edit(list_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    comparison_list = _customer_comparison_list_for_user(list_id)
    if comparison_list is None:
        abort(404)

    if request.method == "POST":
        if request.form.get("action") != "save":
            abort(400)
        project_name = request.form.get("project_name", "").strip()
        errors = []
        if not project_name or len(project_name) > 150:
            errors.append("Enter a project name of 1 to 150 characters.")
        quantities = {}
        for item in comparison_list.items:
            raw_quantity = request.form.get(f"quantity_{item.item_id}", "")
            try:
                quantity = int(raw_quantity)
            except (TypeError, ValueError):
                errors.append(f"Enter a whole-number quantity for {item.product_name}.")
                continue
            if not 1 <= quantity <= CUSTOMER_COMPARISON_MAX_QUANTITY:
                errors.append(
                    f"Quantity for {item.product_name} must be between 1 and "
                    f"{CUSTOMER_COMPARISON_MAX_QUANTITY:,}."
                )
                continue
            quantities[item.item_id] = quantity
        if errors:
            for error in errors:
                flash(error, "warning")
            comparison_list.project_name = project_name
            for item in comparison_list.items:
                if item.item_id in quantities:
                    item.quantity = quantities[item.item_id]
            return _render_customer_comparison_editor(comparison_list, 400)

        comparison_list.project_name = project_name
        for item in comparison_list.items:
            item.quantity = quantities[item.item_id]
        comparison_list.updated_at = datetime.now(UTC)
        db.session.commit()
        flash("Material list updated.", "success")
        return redirect(
            url_for("main.compare_prices", list_id=comparison_list.list_id)
        )

    return _render_customer_comparison_editor(comparison_list)


@main_bp.post("/compare-prices/products/add")
@limiter.limit("30 per minute")
def compare_prices_add_from_product():
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response

    try:
        product_id = int(request.form.get("product_id", ""))
    except ValueError:
        abort(400)
    product_row = db.session.execute(
        _comparison_marketplace_product_query().where(
            Product.product_id == product_id
        )
    ).first()
    if product_row is None:
        flash("That material is no longer available from a verified store.", "warning")
        return redirect(url_for("main.compare_prices"))

    comparison_list = db.session.scalar(
        db.select(CustomerComparisonList)
        .options(selectinload(CustomerComparisonList.items))
        .where(CustomerComparisonList.customer_id == current_user.id)
        .order_by(
            CustomerComparisonList.updated_at.desc(),
            CustomerComparisonList.list_id.desc(),
        )
    )
    created_list = comparison_list is None
    if created_list:
        comparison_list = CustomerComparisonList(
            customer_id=current_user.id,
            project_name="My material list",
        )
        db.session.add(comparison_list)
        db.session.flush()

    status, product_name = _add_comparison_product(comparison_list, product_row)
    if status == "full":
        flash(
            f"A comparison list can contain up to "
            f"{CUSTOMER_COMPARISON_MAX_ITEMS} materials.",
            "warning",
        )
        return redirect(
            url_for("main.compare_prices", list_id=comparison_list.list_id)
        )
    if status == "duplicate":
        flash(f"{product_name} is already in your material list.", "info")
        return redirect(
            url_for("main.compare_prices", list_id=comparison_list.list_id)
        )

    db.session.commit()
    if created_list:
        flash(f"Created a material list and added {product_name}.", "success")
    else:
        flash(f"{product_name} added to your material list.", "success")
    return redirect(
        url_for("main.compare_prices", list_id=comparison_list.list_id)
    )


@main_bp.post("/compare-prices/lists/<int:list_id>/items")
@limiter.limit("30 per minute")
def compare_prices_add_item(list_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    comparison_list = _customer_comparison_list_for_user(list_id)
    if comparison_list is None:
        abort(404)
    try:
        product_id = int(request.form.get("product_id", ""))
    except ValueError:
        abort(400)
    product_row = db.session.execute(
        _comparison_marketplace_product_query().where(
            Product.product_id == product_id
        )
    ).first()
    if product_row is None:
        flash(
            "That material is no longer available from a verified store.",
            "warning",
        )
        return redirect(
            url_for(
                "main.compare_prices_edit",
                list_id=list_id,
                q=request.form.get("q", "").strip()[:100] or None,
            )
        )

    status, product_name = _add_comparison_product(comparison_list, product_row)
    if status == "full":
        flash(
            f"A comparison list can contain up to "
            f"{CUSTOMER_COMPARISON_MAX_ITEMS} materials.",
            "warning",
        )
        return redirect(
            url_for(
                "main.compare_prices_edit",
                list_id=list_id,
                q=request.form.get("q", "").strip()[:100] or None,
            )
        )
    if status == "duplicate":
        flash("That material is already in this comparison list.", "info")
        return redirect(
            url_for(
                "main.compare_prices_edit",
                list_id=list_id,
                q=request.form.get("q", "").strip()[:100] or None,
            )
        )

    db.session.commit()
    flash(f"{product_name} added to your material list.", "success")
    return redirect(
        url_for(
            "main.compare_prices_edit",
            list_id=list_id,
            q=request.form.get("q", "").strip()[:100] or None,
        )
    )


@main_bp.post(
    "/compare-prices/lists/<int:list_id>/items/<int:item_id>/delete"
)
@limiter.limit("30 per minute")
def compare_prices_delete_item(list_id, item_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    comparison_list = _customer_comparison_list_for_user(list_id)
    if comparison_list is None:
        abort(404)
    item = next(
        (item for item in comparison_list.items if item.item_id == item_id),
        None,
    )
    if item is None:
        abort(404)
    product_name = item.product_name
    db.session.delete(item)
    comparison_list.updated_at = datetime.now(UTC)
    db.session.commit()
    flash(f"{product_name} removed from your material list.", "success")
    return redirect(
        url_for("main.compare_prices_edit", list_id=comparison_list.list_id)
    )


@main_bp.post("/compare-prices/lists/<int:list_id>/request-quotation")
@limiter.limit("10 per minute")
def compare_prices_request_quotation(list_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    comparison_list = _customer_comparison_list_for_user(list_id)
    if comparison_list is None:
        abort(404)
    if not comparison_list.items:
        flash("Add materials to your list before requesting a quotation.", "warning")
        return redirect(
            url_for("main.compare_prices", list_id=comparison_list.list_id)
        )
    try:
        owner_id = int(request.form.get("store_id", ""))
    except ValueError:
        abort(400)
    stores, _ = _comparison_store_offers(comparison_list)
    store = next(
        (store for store in stores if store["owner_id"] == owner_id),
        None,
    )
    fulfillment_method = request.form.get("fulfillment_method", "delivery").strip()
    if fulfillment_method not in {"delivery", "pickup"}:
        abort(400)
    if store is None or not store["complete"]:
        flash(
            "That store cannot currently supply every requested quantity. "
            "Refresh the comparison and choose a complete offer.",
            "warning",
        )
        return redirect(
            url_for("main.compare_prices", list_id=comparison_list.list_id)
        )

    subtotal = store["subtotal"]
    quotation = Quotation(
        owner_id=owner_id,
        customer_id=current_user.id,
        quotation_number=f"Q-{owner_id}-{uuid4().hex[:16].upper()}",
        customer_name=current_user.full_name[:150],
        contact_number=current_user.phone,
        email_address=current_user.email,
        project_name=comparison_list.project_name,
        fulfillment_method=fulfillment_method,
        subtotal=subtotal,
        delivery_fee=Decimal("0.00"),
        discount=Decimal("0.00"),
        quotation_total=subtotal,
        status="to_review",
    )
    for item in comparison_list.items:
        offer = store["offers"][item.item_id]
        price = offer.product.retail_price
        quotation.items.append(
            QuotationItem(
                product_id=offer.product.product_id,
                product_name=offer.product.product_name,
                specification=offer.product.specification,
                quantity=item.quantity,
                unit=offer.unit,
                unit_price=price,
                line_total=(price * item.quantity).quantize(Decimal("0.01")),
            )
        )
    db.session.add(quotation)
    db.session.commit()
    flash(
        f"Quotation requested from {store['name']}. The store will confirm "
        "availability and delivery fees.",
        "success",
    )
    return redirect(
        url_for("main.compare_prices", list_id=comparison_list.list_id)
    )


def _customer_canvass_lists():
    return (
        db.session.execute(
            db.select(CustomerComparisonList)
            .options(selectinload(CustomerComparisonList.items))
            .where(CustomerComparisonList.customer_id == current_user.id)
            .order_by(
                CustomerComparisonList.updated_at.desc(),
                CustomerComparisonList.list_id.desc(),
            )
        )
        .scalars()
        .all()
    )


def _render_canvass_lists_page(
    *,
    selected_list_id=None,
    status=200,
    open_new=False,
    open_add_material=False,
    open_import=False,
    pending_product=None,
    pending_product_id=None,
    import_rows=None,
    import_target_list_id=None,
    import_filename="",
    import_errors=None,
    new_values=None,
    submitted_quantities=None,
    submitted_note=None,
):
    canvass_lists = _customer_canvass_lists()
    if selected_list_id is not None:
        canvass_list = next(
            (
                saved_list
                for saved_list in canvass_lists
                if saved_list.list_id == selected_list_id
            ),
            None,
        )
        if canvass_list is None:
            abort(404)
    else:
        canvass_list = canvass_lists[0] if canvass_lists else None
    return (
        render_template(
            "customer/canvass_lists.html",
            canvass_lists=canvass_lists,
            canvass_list=canvass_list,
            max_items=CUSTOMER_COMPARISON_MAX_ITEMS,
            max_quantity=CUSTOMER_COMPARISON_MAX_QUANTITY,
            open_new=open_new,
            open_add_material=open_add_material,
            open_import=open_import,
            pending_product=pending_product,
            pending_product_id=pending_product_id,
            import_rows=import_rows,
            import_target_list_id=(
                import_target_list_id
                if import_target_list_id is not None
                else (canvass_list.list_id if canvass_list else None)
            ),
            import_filename=import_filename,
            import_errors=import_errors or [],
            new_values=new_values or {},
            submitted_quantities=submitted_quantities or {},
            submitted_note=submitted_note,
        ),
        status,
    )


def _canvass_catalog_categories_statement():
    category_rows = (
        db.select(Category.category_id, Category.category_name)
        .join(User, User.id == Category.owner_id)
        .join(
            Product,
            and_(
                Product.category_id == Category.category_id,
                Product.owner_id == Category.owner_id,
            ),
        )
        .where(
            *_verified_marketplace_owner_filters(),
            Category.status == "active",
            Product.product_status == "active",
            Product.stock_quantity > 0,
        )
        .distinct()
        .subquery()
    )
    return db.select(
        category_rows.c.category_id,
        category_rows.c.category_name,
    ).order_by(
        func.lower(category_rows.c.category_name),
        category_rows.c.category_id,
    )


def _canvass_catalog_categories():
    return db.session.execute(_canvass_catalog_categories_statement()).all()


def _canvass_catalog_results(
    comparison_list,
    search_term,
    selected_category_id,
    page,
):
    categories = _canvass_catalog_categories()
    category_ids = {category_id for category_id, _ in categories}
    if selected_category_id not in category_ids:
        selected_category_id = None

    statement = _comparison_marketplace_product_query()
    if selected_category_id is not None:
        statement = statement.where(Product.category_id == selected_category_id)
    if search_term:
        escaped_term = (
            search_term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        search_pattern = f"%{escaped_term}%"
        statement = statement.where(
            or_(
                Product.product_name.ilike(search_pattern, escape="\\"),
                Product.brand.ilike(search_pattern, escape="\\"),
                Product.specification.ilike(search_pattern, escape="\\"),
                Category.category_name.ilike(search_pattern, escape="\\"),
            )
        )

    rows = db.session.execute(
        statement.order_by(
            func.lower(Product.product_name),
            func.lower(Product.brand),
            func.lower(Product.specification),
            Product.retail_price,
            Product.product_id,
        ).limit(1000)
    ).all()
    existing_keys = {
        _comparison_material_key(
            item.product_name,
            item.brand,
            item.specification,
            item.unit,
        )
        for item in comparison_list.items
    }
    results = []
    seen_keys = set()
    for (
        product,
        category_name,
        unit_abbreviation,
        unit_name,
        owner_store_name,
        details_store_name,
    ) in rows:
        unit = _comparison_unit_label(unit_abbreviation, unit_name)
        material_key = _comparison_material_key(
            product.product_name,
            product.brand,
            product.specification,
            unit,
        )
        if material_key in existing_keys or material_key in seen_keys:
            continue
        seen_keys.add(material_key)
        results.append(
            SimpleNamespace(
                product=product,
                category_name=category_name or "Uncategorized",
                unit=unit,
                store_name=details_store_name or owner_store_name,
            )
        )

    page_count = max(
        1,
        (len(results) + CUSTOMER_MATERIALS_PAGE_SIZE - 1)
        // CUSTOMER_MATERIALS_PAGE_SIZE,
    )
    page = min(page, page_count)
    offset = (page - 1) * CUSTOMER_MATERIALS_PAGE_SIZE
    return (
        categories,
        selected_category_id,
        results[offset : offset + CUSTOMER_MATERIALS_PAGE_SIZE],
        len(results),
        page,
        page_count,
    )


def _canvass_import_unit_key(value):
    unit_key = _comparison_text_key(value)
    unit_aliases = {
        "bags": "bag",
        "pc": "piece",
        "pcs": "piece",
        "pieces": "piece",
        "cubic meter": "cubic meter",
        "cubic meters": "cubic meter",
        "cubic metre": "cubic meter",
        "cubic metres": "cubic meter",
        "m3": "cubic meter",
        "m^3": "cubic meter",
    }
    return unit_aliases.get(unit_key, unit_key)


def _canvass_import_match(row):
    name = _comparison_text_key(row.get("name", ""))
    specification = _comparison_text_key(row.get("specification", ""))
    unit_key = _canvass_import_unit_key(row.get("unit", ""))
    brand_key = _comparison_text_key(row.get("brand", ""))
    if not name or not unit_key:
        return None

    candidates = db.session.execute(
        _comparison_marketplace_product_query().where(
            func.lower(func.trim(Product.product_name)) == name,
        )
    ).all()
    matching_rows = []
    matching_keys = set()
    for candidate in candidates:
        product, _, unit_abbreviation, unit_name, _, _ = candidate
        candidate_units = {
            _canvass_import_unit_key(unit_abbreviation),
            _canvass_import_unit_key(unit_name),
        }
        if unit_key not in candidate_units:
            continue
        if (
            specification
            and _comparison_text_key(product.specification) != specification
        ):
            continue
        if brand_key and _comparison_text_key(product.brand) != brand_key:
            continue
        unit = _comparison_unit_label(unit_abbreviation, unit_name)
        matching_keys.add(
            _comparison_material_key(
                product.product_name,
                product.brand,
                product.specification,
                unit,
            )
        )
        matching_rows.append(candidate)
    if len(matching_keys) != 1 or not matching_rows:
        return None
    return min(
        matching_rows,
        key=lambda candidate: (
            candidate[0].retail_price,
            -candidate[0].stock_quantity,
            candidate[0].product_id,
        ),
    )


def _annotate_canvass_import_rows(rows):
    annotated_rows = []
    for row in rows:
        annotated = {
            "name": (row.get("name") or "").strip()[:150],
            "brand": (row.get("brand") or "").strip()[:100],
            "specification": (row.get("specification") or "").strip()[:150],
            "quantity": (row.get("quantity") or "").strip()[:20],
            "unit": (row.get("unit") or "").strip()[:50],
        }
        try:
            quantity = int(annotated["quantity"])
            valid_quantity = 1 <= quantity <= CUSTOMER_COMPARISON_MAX_QUANTITY
        except ValueError:
            valid_quantity = False
        matched_product = (
            _canvass_import_match(annotated)
            if annotated["name"] and annotated["unit"] and valid_quantity
            else None
        )
        if matched_product is not None:
            product, _, unit_abbreviation, unit_name, _, _ = matched_product
            annotated["match_status"] = "Matched"
            annotated["brand"] = (product.brand or "").strip()
            annotated["specification"] = (product.specification or "").strip()
            annotated["unit"] = _comparison_unit_label(
                unit_abbreviation,
                unit_name,
            )
        else:
            annotated["match_status"] = "No store match"
        annotated_rows.append(annotated)
    return annotated_rows


def _canvass_import_material_key(row, matched_product):
    if matched_product is None:
        return _comparison_material_key(
            row["name"],
            row["brand"],
            row["specification"],
            row["unit"],
        )
    product, _, unit_abbreviation, unit_name, _, _ = matched_product
    return _comparison_material_key(
        product.product_name,
        product.brand,
        product.specification,
        _comparison_unit_label(unit_abbreviation, unit_name),
    )


@main_bp.get("/customer/canvass")
@limiter.limit("60 per minute")
def canvass_lists():
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response

    raw_list_id = request.args.get("list_id", "").strip()
    selected_list_id = None
    if raw_list_id:
        try:
            selected_list_id = int(raw_list_id)
        except ValueError:
            abort(404)
    raw_product_id = request.args.get("add_product_id", "").strip()
    pending_product = None
    pending_product_id = None
    open_new = request.args.get("open_new") == "1"
    open_add_material = False
    if raw_product_id:
        try:
            pending_product_id = int(raw_product_id)
        except ValueError:
            abort(404)
        product_row = db.session.execute(
            _comparison_marketplace_product_query().where(
                Product.product_id == pending_product_id
            )
        ).first()
        if product_row is None:
            abort(404)
        pending_product = product_row[0]
        if _customer_canvass_lists():
            open_add_material = True
        else:
            open_new = True
    return _render_canvass_lists_page(
        selected_list_id=selected_list_id,
        open_new=open_new,
        open_add_material=open_add_material,
        open_import=request.args.get("open_import") == "1",
        pending_product=pending_product,
        pending_product_id=pending_product_id,
    )


@main_bp.post("/customer/canvass/new")
@limiter.limit("20 per minute")
def canvass_create():
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response

    project_name = request.form.get("project_name", "").strip()
    project_location = request.form.get("project_location", "").strip()
    project_description = request.form.get("project_description", "").strip()
    raw_target_date = request.form.get("target_date", "").strip()
    raw_pending_product_id = request.form.get("pending_product_id", "").strip()
    pending_product_id = None
    pending_product_row = None
    if raw_pending_product_id:
        try:
            pending_product_id = int(raw_pending_product_id)
        except ValueError:
            abort(400)
        pending_product_row = db.session.execute(
            _comparison_marketplace_product_query().where(
                Product.product_id == pending_product_id
            )
        ).first()
        if pending_product_row is None:
            abort(404)
    errors = []
    if not project_name or len(project_name) > 150:
        errors.append("Enter a canvass name of 1 to 150 characters.")
    if not project_location or len(project_location) > 150:
        errors.append("Enter a project location of 1 to 150 characters.")
    if len(project_description) > 3000:
        errors.append("Project description must be 3,000 characters or fewer.")
    target_date = None
    if raw_target_date:
        try:
            target_date = date.fromisoformat(raw_target_date)
        except ValueError:
            errors.append("Enter a valid target date.")
    if errors:
        for error in errors:
            flash(error, "warning")
        return _render_canvass_lists_page(
            open_new=True,
            pending_product=pending_product_row[0] if pending_product_row else None,
            pending_product_id=pending_product_id,
            new_values={
                "project_name": project_name,
                "project_location": project_location,
                "project_description": project_description,
                "target_date": raw_target_date,
            },
            status=400,
        )

    canvass_list = CustomerComparisonList(
        customer_id=current_user.id,
        project_name=project_name,
        project_location=project_location,
        project_description=project_description or None,
        target_date=target_date,
    )
    db.session.add(canvass_list)
    if pending_product_row is not None:
        _add_comparison_product(canvass_list, pending_product_row)
    db.session.commit()
    if pending_product_row is not None:
        flash(
            f"{pending_product_row[0].product_name} added to {project_name}.",
            "success",
        )
    else:
        flash(f"{project_name} canvass created.", "success")
    return redirect(url_for("main.canvass_lists", list_id=canvass_list.list_id))


@main_bp.post("/customer/canvass/products/add")
@limiter.limit("30 per minute")
def canvass_add_product():
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response

    try:
        list_id = int(request.form.get("list_id", ""))
        product_id = int(request.form.get("product_id", ""))
    except ValueError:
        abort(400)
    canvass_list = _customer_comparison_list_for_user(list_id)
    if canvass_list is None:
        abort(404)
    product_row = db.session.execute(
        _comparison_marketplace_product_query().where(
            Product.product_id == product_id
        )
    ).first()
    if product_row is None:
        abort(404)

    status, product_name = _add_comparison_product(canvass_list, product_row)
    if status == "added":
        db.session.commit()
        flash(f"{product_name} added to {canvass_list.project_name}.", "success")
    elif status == "duplicate":
        flash(f"{product_name} is already in this canvass.", "info")
    else:
        flash(
            f"A canvass list can contain up to "
            f"{CUSTOMER_COMPARISON_MAX_ITEMS} materials.",
            "warning",
        )
    return redirect(url_for("main.canvass_lists", list_id=list_id))


@main_bp.post("/customer/canvass/<int:list_id>/update")
@limiter.limit("60 per minute")
def canvass_update(list_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    canvass_list = _customer_comparison_list_for_user(list_id)
    if canvass_list is None:
        abort(404)

    project_description = request.form.get("project_description", "").strip()
    errors = []
    if len(project_description) > 3000:
        errors.append("Project note must be 3,000 characters or fewer.")
    quantities = {}
    for item in canvass_list.items:
        raw_quantity = request.form.get(f"quantity_{item.item_id}", "")
        try:
            quantity = int(raw_quantity)
        except (TypeError, ValueError):
            errors.append(f"Enter a whole-number quantity for {item.product_name}.")
            continue
        if not 1 <= quantity <= CUSTOMER_COMPARISON_MAX_QUANTITY:
            errors.append(
                f"Quantity for {item.product_name} must be between 1 and "
                f"{CUSTOMER_COMPARISON_MAX_QUANTITY:,}."
            )
            continue
        quantities[item.item_id] = quantity
    if errors:
        for error in errors:
            flash(error, "warning")
        return _render_canvass_lists_page(
            selected_list_id=list_id,
            status=400,
            submitted_quantities=quantities,
            submitted_note=project_description,
        )

    canvass_list.project_description = project_description or None
    for item in canvass_list.items:
        item.quantity = quantities[item.item_id]
    canvass_list.updated_at = datetime.now(UTC)
    db.session.commit()
    flash("Canvass list updated.", "success")
    return redirect(url_for("main.canvass_lists", list_id=list_id))


@main_bp.post("/customer/canvass/<int:list_id>/items/<int:item_id>/delete")
@limiter.limit("30 per minute")
def canvass_delete_item(list_id, item_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    canvass_list = _customer_comparison_list_for_user(list_id)
    if canvass_list is None:
        abort(404)
    item = next(
        (
            saved_item
            for saved_item in canvass_list.items
            if saved_item.item_id == item_id
        ),
        None,
    )
    if item is None:
        abort(404)
    item_name = item.product_name
    db.session.delete(item)
    canvass_list.updated_at = datetime.now(UTC)
    db.session.commit()
    flash(f"{item_name} removed from the canvass.", "success")
    return redirect(url_for("main.canvass_lists", list_id=list_id))


@main_bp.route(
    "/customer/canvass/<int:list_id>/materials",
    methods=["GET", "POST"],
)
@limiter.limit("30 per minute")
def canvass_add_materials(list_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    canvass_list = _customer_comparison_list_for_user(list_id)
    if canvass_list is None:
        abort(404)

    search_term = request.args.get("q", "").strip()[:100]
    raw_category_id = request.args.get("category", "").strip()
    selected_category_id = None
    if raw_category_id:
        try:
            selected_category_id = int(raw_category_id)
        except ValueError:
            abort(400)
    raw_page = request.args.get("page", "1").strip()
    try:
        page = int(raw_page)
    except ValueError:
        abort(400)
    if page < 1:
        abort(400)

    if request.method == "POST":
        product_ids = list(dict.fromkeys(request.form.getlist("product_ids")))
        if not product_ids:
            flash("Select at least one material to add.", "warning")
            return redirect(url_for("main.canvass_add_materials", list_id=list_id))
        if (
            len(product_ids) > CUSTOMER_COMPARISON_MAX_ITEMS
            or len(canvass_list.items) + len(product_ids)
            > CUSTOMER_COMPARISON_MAX_ITEMS
        ):
            flash(
                f"A canvass list can contain up to "
                f"{CUSTOMER_COMPARISON_MAX_ITEMS} materials.",
                "warning",
            )
            return redirect(url_for("main.canvass_add_materials", list_id=list_id))

        selected_products = []
        for product_id_value in product_ids:
            try:
                product_id = int(product_id_value)
            except ValueError:
                abort(400)
            quantity_value = request.form.get(f"quantity_{product_id}", "")
            try:
                quantity = int(quantity_value)
            except (TypeError, ValueError):
                flash(
                    "Enter a whole-number quantity for each selected material.",
                    "warning",
                )
                return redirect(url_for("main.canvass_add_materials", list_id=list_id))
            if not 1 <= quantity <= CUSTOMER_COMPARISON_MAX_QUANTITY:
                flash(
                    f"Material quantities must be between 1 and "
                    f"{CUSTOMER_COMPARISON_MAX_QUANTITY:,}.",
                    "warning",
                )
                return redirect(url_for("main.canvass_add_materials", list_id=list_id))
            product_row = db.session.execute(
                _comparison_marketplace_product_query().where(
                    Product.product_id == product_id
                )
            ).first()
            if product_row is None:
                flash(
                    "A selected product is no longer available from a verified store.",
                    "warning",
                )
                return redirect(url_for("main.canvass_add_materials", list_id=list_id))
            selected_products.append((product_row, quantity))

        added_count = 0
        duplicate_names = []
        for product_row, quantity in selected_products:
            status, product_name = _add_comparison_product(
                canvass_list,
                product_row,
                quantity=quantity,
            )
            if status == "added":
                added_count += 1
            elif status == "duplicate":
                duplicate_names.append(product_name)
        if added_count:
            db.session.commit()
            flash(
                f"Added {added_count} material"
                f"{'s' if added_count != 1 else ''} to {canvass_list.project_name}.",
                "success",
            )
        if duplicate_names:
            flash(
                f"Already in this list: {', '.join(duplicate_names[:5])}.",
                "info",
            )
        if not added_count and not duplicate_names:
            flash("No materials were added.", "warning")
        return redirect(url_for("main.canvass_lists", list_id=list_id))

    categories, selected_category_id, materials, total_count, page, page_count = (
        _canvass_catalog_results(
            canvass_list,
            search_term,
            selected_category_id,
            page,
        )
    )
    return render_template(
        "customer/canvass_add_materials.html",
        canvass_list=canvass_list,
        categories=categories,
        materials=materials,
        search_term=search_term,
        selected_category_id=selected_category_id,
        total_count=total_count,
        page=page,
        page_count=page_count,
        max_items=CUSTOMER_COMPARISON_MAX_ITEMS,
        max_quantity=CUSTOMER_COMPARISON_MAX_QUANTITY,
        remaining_items=max(
            0,
            CUSTOMER_COMPARISON_MAX_ITEMS - len(canvass_list.items),
        ),
    )


@main_bp.post("/customer/canvass/import/preview")
@limiter.limit("5 per minute")
def canvass_import_preview():
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response

    raw_list_id = request.form.get("target_list_id", "").strip()
    try:
        list_id = int(raw_list_id)
    except ValueError:
        abort(400)
    canvass_list = _customer_comparison_list_for_user(list_id)
    if canvass_list is None:
        abort(404)

    uploaded_file = request.files.get("file")
    if uploaded_file is None or not uploaded_file.filename:
        return _render_canvass_lists_page(
            selected_list_id=list_id,
            open_import=True,
            import_target_list_id=list_id,
            import_errors=["Choose an Excel or PDF material list to import."],
            status=400,
        )
    try:
        contents = uploaded_file.read(5 * 1024 * 1024 + 1)
        rows = parse_canvass_file(uploaded_file.filename, contents)
    except CanvassImportError as exc:
        return _render_canvass_lists_page(
            selected_list_id=list_id,
            open_import=True,
            import_target_list_id=list_id,
            import_errors=[str(exc)],
            status=400,
        )

    return _render_canvass_lists_page(
        selected_list_id=list_id,
        open_import=True,
        import_rows=_annotate_canvass_import_rows(rows),
        import_target_list_id=list_id,
        import_filename=uploaded_file.filename[:150],
    )


@main_bp.post("/customer/canvass/import")
@limiter.limit("10 per minute")
def canvass_import_finalize():
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response

    try:
        list_id = int(request.form.get("target_list_id", ""))
    except ValueError:
        abort(400)
    canvass_list = _customer_comparison_list_for_user(list_id)
    if canvass_list is None:
        abort(404)

    try:
        row_count = int(request.form.get("row_count", ""))
    except ValueError:
        abort(400)
    if not 1 <= row_count <= CUSTOMER_COMPARISON_MAX_ITEMS:
        abort(400)

    rows = []
    errors = []
    for row_index in range(row_count):
        row = {
            "name": request.form.get(f"name_{row_index}", "").strip(),
            "brand": request.form.get(f"brand_{row_index}", "").strip(),
            "specification": request.form.get(
                f"specification_{row_index}",
                "",
            ).strip(),
            "quantity": request.form.get(f"quantity_{row_index}", "").strip(),
            "unit": request.form.get(f"unit_{row_index}", "").strip(),
        }
        if not row["name"] or len(row["name"]) > 150:
            errors.append(
                f"Material {row_index + 1}: enter a name up to 150 characters."
            )
        if len(row["brand"]) > 100:
            errors.append(
                f"Material {row_index + 1}: brand must be 100 characters or fewer."
            )
        if len(row["specification"]) > 150:
            errors.append(
                f"Material {row_index + 1}: specification must be 150 characters or fewer."
            )
        if not row["unit"] or len(row["unit"]) > 50:
            errors.append(
                f"Material {row_index + 1}: enter a unit up to 50 characters."
            )
        try:
            quantity_value = Decimal(row["quantity"])
            if (
                not quantity_value.is_finite()
                or quantity_value != quantity_value.to_integral_value()
            ):
                raise InvalidOperation
            quantity = int(quantity_value)
        except (InvalidOperation, ValueError):
            errors.append(f"Material {row_index + 1}: quantity must be a whole number.")
            quantity = 0
        if not 1 <= quantity <= CUSTOMER_COMPARISON_MAX_QUANTITY:
            errors.append(
                f"Material {row_index + 1}: quantity must be between 1 and "
                f"{CUSTOMER_COMPARISON_MAX_QUANTITY:,}."
            )
        row["quantity"] = str(quantity) if quantity else row["quantity"]
        rows.append(row)

    annotated_rows = _annotate_canvass_import_rows(rows)
    if len(canvass_list.items) + row_count > CUSTOMER_COMPARISON_MAX_ITEMS:
        errors.append(
            f"This list can contain up to {CUSTOMER_COMPARISON_MAX_ITEMS} materials."
        )
    if errors:
        return _render_canvass_lists_page(
            selected_list_id=list_id,
            open_import=True,
            import_rows=annotated_rows,
            import_target_list_id=list_id,
            import_errors=errors,
            status=400,
        )

    existing_keys = {
        _comparison_material_key(
            item.product_name,
            item.brand,
            item.specification,
            item.unit,
        )
        for item in canvass_list.items
    }
    planned_keys = set()
    duplicate_count = 0
    for row in rows:
        matched_product = _canvass_import_match(row)
        key = _canvass_import_material_key(row, matched_product)
        if key in existing_keys or key in planned_keys:
            duplicate_count += 1
            continue
        planned_keys.add(key)

    if len(canvass_list.items) + len(planned_keys) > CUSTOMER_COMPARISON_MAX_ITEMS:
        return _render_canvass_lists_page(
            selected_list_id=list_id,
            open_import=True,
            import_rows=annotated_rows,
            import_target_list_id=list_id,
            import_errors=[
                f"This list can contain up to {CUSTOMER_COMPARISON_MAX_ITEMS} materials."
            ],
            status=400,
        )

    for row in rows:
        matched_product = _canvass_import_match(row)
        if matched_product is not None:
            (
                product,
                category_name,
                _unit_abbreviation,
                _unit_name,
                _owner_store_name,
                _details_store_name,
            ) = matched_product
            brand = (product.brand or "").strip() or None
            category_name = category_name or None
            image_url = product.image_url
            product_id = product.product_id
            product_name = product.product_name.strip()
            specification = (product.specification or "").strip()
            unit = _comparison_unit_label(
                matched_product[2],
                matched_product[3],
            )
        else:
            brand = row["brand"] or None
            category_name = None
            image_url = None
            product_id = None
            product_name = row["name"]
            specification = row["specification"]
            unit = row["unit"]
        key = _canvass_import_material_key(row, matched_product)
        if key in existing_keys:
            continue
        existing_keys.add(key)
        db.session.add(
            CustomerComparisonItem(
                comparison_list=canvass_list,
                product_id=product_id,
                product_name=product_name,
                brand=brand,
                specification=specification,
                unit=unit,
                category_name=category_name,
                image_url=image_url,
                quantity=int(row["quantity"]),
                sort_order=len(canvass_list.items),
            )
        )
    if planned_keys:
        canvass_list.updated_at = datetime.now(UTC)
        db.session.commit()
    if planned_keys:
        flash(
            f"Successfully imported {len(planned_keys)} material"
            f"{'s' if len(planned_keys) != 1 else ''} into "
            f"{canvass_list.project_name}.",
            "success",
        )
    elif duplicate_count:
        flash(
            f"No new materials were imported into {canvass_list.project_name}; "
            "all rows were already in the list.",
            "info",
        )
    if duplicate_count:
        flash(f"Skipped {duplicate_count} duplicate material rows.", "info")
    return redirect(url_for("main.canvass_lists", list_id=list_id))
