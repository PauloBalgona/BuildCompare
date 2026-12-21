import hashlib
import hmac
import json
import time
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from math import asin, ceil, cos, isfinite, radians, sin, sqrt
from types import SimpleNamespace
from urllib.parse import urlencode, urlparse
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
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import and_, case, func, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import csrf, db, limiter
from app.models.catalog import MeasurementUnit, PriceHistory, StockMovement
from app.models.category import Category
from app.models.comparison import CustomerComparisonItem, CustomerComparisonList
from app.models.customer_cart import CustomerCart, CustomerCartItem
from app.models.delivery import Delivery, DeliveryItem
from app.models.order_cases import CODCollection, OrderDispute, OrderDisputeEvidence
from app.models.orders import Order, OrderActivity, OrderItem
from app.models.payments import Payment
from app.models.product import Product
from app.models.quotations import Quotation, QuotationItem
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.services.canvass_import import CanvassImportError, parse_canvass_file
from app.services.order_evidence import (
    OrderEvidenceError,
    delete_private_order_image,
    private_order_image_path,
    save_private_order_image,
)
from app.services.order_workflow import (
    apply_verified_paymongo_refund,
    complete_order_if_ready,
    notify_customer_order_status,
    notify_paid_order,
    record_order_activity,
    send_order_receipt,
)
from app.services.paymongo import (
    PayMongoError,
    create_payment_intent,
    retrieve_payment_intent,
    retrieve_refund,
)
from app.utils.email import send_platform_email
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
CUSTOMER_QUOTATION_PAGE_SIZE = 5
CUSTOMER_COMMERCE_PAGE_SIZE = 5
CUSTOMER_QUOTATION_MAX_STORES = 10
CUSTOMER_QUOTATION_MESSAGE_MAX_LENGTH = 1000
CUSTOMER_CHECKOUT_TIME_SLOTS = (
    "9:00 AM - 12:00 PM",
    "12:00 PM - 3:00 PM",
    "3:00 PM - 6:00 PM",
)
EARTH_RADIUS_KM = 6371.0


def _customer_cart_quantity_rate_limit_key():
    if current_user.is_authenticated:
        return f"customer:{current_user.get_id()}"
    return request.remote_addr or "unknown"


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
    quotation_workflow = (
        customer_dashboard
        and comparison_list is not None
        and request.args.get("flow") == "quotation"
    )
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
        quotation_workflow=quotation_workflow,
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
    return _render_marketplace(customer_dashboard=True)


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

    customer_comparison_lists = db.session.execute(
        db.select(CustomerComparisonList)
        .options(selectinload(CustomerComparisonList.items))
        .where(CustomerComparisonList.customer_id == current_user.id)
        .order_by(
            CustomerComparisonList.updated_at.desc(),
            CustomerComparisonList.list_id.desc(),
        )
    ).scalars().all()
    comparison_lists = [
        saved_list for saved_list in customer_comparison_lists if saved_list.items
    ]
    raw_list_id = request.args.get("list_id", "").strip()
    if raw_list_id:
        try:
            list_id = int(raw_list_id)
        except ValueError:
            abort(404)
        comparison_list = next(
            (
                item
                for item in customer_comparison_lists
                if item.list_id == list_id
            ),
            None,
        )
        if comparison_list is None:
            abort(404)
        if not comparison_list.items:
            return redirect(url_for("main.compare_prices"))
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


def _customer_comparison_list_for_user(list_id, *, for_update=False):
    statement = (
        db.select(CustomerComparisonList)
        .options(selectinload(CustomerComparisonList.items))
        .where(
            CustomerComparisonList.list_id == list_id,
            CustomerComparisonList.customer_id == current_user.id,
        )
    )
    if for_update:
        statement = statement.with_for_update()
    return db.session.scalar(statement)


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
                store = {
                    "owner_id": owner.id,
                    "name": store_name,
                    "location": location,
                    "is_open": details.is_open if details else None,
                    "hours": (
                        f"{details.operating_days or 'Business hours'} · "
                        f"{opening_time}–{closing_time}"
                        if opening_time and closing_time
                        else details.operating_days
                        if details and details.operating_days
                        else "Hours not provided"
                    ),
                    "email": (
                        (details.email_address or "").strip() if details else ""
                    )
                    or owner.email,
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
    return_to = request.form.get("return_to", "")
    if return_to not in {"", "quotation"}:
        abort(400)
    quotation_workflow = return_to == "quotation"
    search_term = request.form.get("catalog_q", "").strip()[:100]

    def redirect_to_material_list():
        if quotation_workflow:
            return redirect(
                url_for(
                    "main.all_materials",
                    comparison_list_id=list_id,
                    flow="quotation",
                    q=search_term or None,
                )
            )
        return redirect(
            url_for(
                "main.compare_prices_edit",
                list_id=list_id,
                q=search_term or None,
            )
        )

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
        return redirect_to_material_list()

    status, product_name = _add_comparison_product(comparison_list, product_row)
    if status == "full":
        flash(
            f"A comparison list can contain up to "
            f"{CUSTOMER_COMPARISON_MAX_ITEMS} materials.",
            "warning",
        )
        return redirect_to_material_list()
    if status == "duplicate":
        flash("That material is already in this comparison list.", "info")
        return redirect_to_material_list()

    db.session.commit()
    flash(f"{product_name} added to your material list.", "success")
    if quotation_workflow:
        return redirect(
            url_for(
                "main.customer_quotation_request_page",
                list_id=list_id,
            )
        )
    return redirect(
        url_for(
            "main.compare_prices_edit",
            list_id=list_id,
            q=search_term or None,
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


@main_bp.get("/customer/quotations/request/<int:list_id>")
@limiter.limit("30 per minute")
def customer_quotation_request_page(list_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    comparison_list = _customer_comparison_list_for_user(list_id)
    if comparison_list is None:
        abort(404)
    stores, _ = _comparison_store_offers(comparison_list)
    complete_stores = [store for store in stores if store["complete"]]
    return render_template(
        "customer/quotation_request.html",
        comparison_list=comparison_list,
        complete_stores=complete_stores,
        total_quantity=sum(item.quantity for item in comparison_list.items),
        max_stores=CUSTOMER_QUOTATION_MAX_STORES,
        message_max_length=CUSTOMER_QUOTATION_MESSAGE_MAX_LENGTH,
    )


@main_bp.post("/customer/quotations/request/<int:list_id>")
@main_bp.post(
    "/compare-prices/lists/<int:list_id>/request-quotation",
    endpoint="compare_prices_request_quotation",
)
@limiter.limit("10 per minute")
def customer_quotation_request_submit(list_id):
    access_response = _customer_comparison_access_response()
    if access_response:
        return access_response
    comparison_list = _customer_comparison_list_for_user(list_id, for_update=True)
    if comparison_list is None:
        abort(404)
    if not comparison_list.items:
        flash("Add materials to your list before requesting a quotation.", "warning")
        return redirect(
            url_for("main.compare_prices", list_id=comparison_list.list_id)
        )
    selected_store_values = request.form.getlist("store_ids")
    legacy_single_store = (
        not selected_store_values
        and "store_id" in request.form
        and "contact_method" not in request.form
        and "confirm_details" not in request.form
    )
    if legacy_single_store:
        selected_store_values = [request.form.get("store_id", "")]
    if (
        not selected_store_values
        or len(selected_store_values) > CUSTOMER_QUOTATION_MAX_STORES
    ):
        flash(
            f"Choose between 1 and {CUSTOMER_QUOTATION_MAX_STORES} stores.",
            "warning",
        )
        return redirect(
            url_for(
                "main.customer_quotation_request_page",
                list_id=list_id,
            )
        )
    try:
        selected_owner_ids = [int(value) for value in selected_store_values]
    except ValueError:
        abort(400)
    if len(set(selected_owner_ids)) != len(selected_owner_ids):
        abort(400)

    stores, _ = _comparison_store_offers(comparison_list)
    available_stores = {
        store["owner_id"]: store for store in stores if store["complete"]
    }
    selected_stores = [
        available_stores.get(owner_id) for owner_id in selected_owner_ids
    ]
    fulfillment_method = request.form.get("fulfillment_method", "delivery").strip()
    if fulfillment_method not in {"delivery", "pickup"}:
        abort(400)
    if any(store is None for store in selected_stores):
        flash(
            "One or more selected stores can no longer supply every requested "
            "quantity. Refresh the comparison and choose available stores.",
            "warning",
        )
        return redirect(
            url_for("main.compare_prices", list_id=comparison_list.list_id)
        )

    contact_method = request.form.get("contact_method", "web_app").strip()
    if contact_method not in {"web_app", "email"}:
        abort(400)
    if not legacy_single_store and request.form.get("confirm_details") != "on":
        flash(
            "Confirm your materials and quantities before sending the request.",
            "warning",
        )
        return redirect(
            url_for(
                "main.customer_quotation_request_page",
                list_id=list_id,
            )
        )
    customer_message = request.form.get("customer_message", "").strip()
    if len(customer_message) > CUSTOMER_QUOTATION_MESSAGE_MAX_LENGTH:
        abort(400)

    quotations_by_store = []
    for store in selected_stores:
        quotation = Quotation(
            owner_id=store["owner_id"],
            customer_id=current_user.id,
            quotation_number=(
                f"Q-{store['owner_id']}-{uuid4().hex[:16].upper()}"
            ),
            customer_name=current_user.full_name[:150],
            contact_number=current_user.phone,
            email_address=current_user.email,
            project_name=comparison_list.project_name,
            customer_message=customer_message or None,
            fulfillment_method=fulfillment_method,
            subtotal=store["subtotal"],
            delivery_fee=Decimal("0.00"),
            discount=Decimal("0.00"),
            quotation_total=store["subtotal"],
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
        quotations_by_store.append((store, quotation))

    comparison_list.items.clear()
    comparison_list.updated_at = datetime.now(UTC)
    db.session.commit()

    failed_email_stores = []
    if contact_method == "email":
        for store, quotation in quotations_by_store:
            email_context = {
                "store_name": store["name"],
                "customer_name": current_user.full_name,
                "customer_email": current_user.email,
                "customer_phone": current_user.phone,
                "project_name": quotation.project_name,
                "fulfillment_method": quotation.fulfillment_method,
                "customer_message": quotation.customer_message,
                "items": quotation.items,
                "quotation_url": url_for("owner.quotations", _external=True),
            }
            email_sent = send_platform_email(
                store["email"],
                "New quotation request from a BuildCompare customer",
                render_template("emails/customer_quotation_request.txt", **email_context),
                render_template("emails/customer_quotation_request.html", **email_context),
            )
            if not email_sent:
                failed_email_stores.append(store["name"])

    if failed_email_stores:
        current_app.logger.warning(
            "Customer quotation email delivery failed | customer_id=%s store_names=%s",
            current_user.id,
            failed_email_stores,
        )
        flash(
            f"Requests were saved for {len(quotations_by_store)} stores, but email "
            f"delivery failed for {len(failed_email_stores)}. They remain available "
            "in the stores' BuildCompare dashboards.",
            "warning",
        )
    else:
        channel = "by email" if contact_method == "email" else "through BuildCompare"
        flash(
            f"Quotation request sent {channel} to {len(quotations_by_store)} "
            f"{'store' if len(quotations_by_store) == 1 else 'stores'}. "
            "Track responses in Quotations.",
            "success",
        )
    return redirect(
        url_for(
            "main.customer_quotations",
            quotation_id=quotations_by_store[0][1].quotation_id,
        )
    )


def _customer_portal_access_response(feature_name):
    if not current_user.is_authenticated:
        flash(f"Log in to access your {feature_name}.", "info")
        return redirect(url_for("auth.login"))
    if current_user.role != UserRole.CUSTOMER.value:
        flash(
            f"Customer accounts are required to access {feature_name}.",
            "warning",
        )
        return redirect(role_dashboard_url(current_user.role))
    return None


def _commit_customer_quotation_change(quotation_id, action):
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Customer quotation update failed | quotation_id=%s action=%s",
            quotation_id,
            action,
        )
        raise


@main_bp.route("/customer/quotations/request", methods=["GET", "POST"])
@limiter.limit("30 per minute")
def customer_quotation_request_start():
    access_response = _customer_portal_access_response("quotation requests")
    if access_response:
        return access_response

    if request.method == "POST":
        project_name = request.form.get("project_name", "").strip()
        if not project_name or len(project_name) > 150:
            return (
                render_template(
                    "customer/quotation_request_lists.html",
                    comparison_lists=[],
                    project_name=project_name,
                    project_name_error="Enter a project name of 1 to 150 characters.",
                ),
                400,
            )
        comparison_list = CustomerComparisonList(
            customer_id=current_user.id,
            project_name=project_name,
        )
        db.session.add(comparison_list)
        db.session.commit()
        flash("Project created. Add materials to continue your quotation request.", "success")
        return redirect(
            url_for(
                "main.all_materials",
                comparison_list_id=comparison_list.list_id,
                flow="quotation",
            )
        )

    comparison_lists = db.session.scalars(
        db.select(CustomerComparisonList)
        .options(selectinload(CustomerComparisonList.items))
        .where(
            CustomerComparisonList.customer_id == current_user.id,
            CustomerComparisonList.items.any(),
        )
        .order_by(
            CustomerComparisonList.updated_at.desc(),
            CustomerComparisonList.list_id.desc(),
        )
    ).all()
    if not comparison_lists:
        return render_template(
            "customer/quotation_request_lists.html",
            comparison_lists=[],
            project_name="",
            project_name_error=None,
        )
    if len(comparison_lists) == 1:
        return redirect(
            url_for(
                "main.customer_quotation_request_page",
                list_id=comparison_lists[0].list_id,
            )
        )
    return render_template(
        "customer/quotation_request_lists.html",
        comparison_lists=comparison_lists,
    )


@main_bp.get("/customer/quotations")
def customer_quotations():
    access_response = _customer_portal_access_response("quotation requests")
    if access_response:
        return access_response

    status_filter = request.args.get("status", "all").strip().lower()
    valid_filters = {"all", "awaiting", "received", "accepted"}
    if status_filter not in valid_filters:
        abort(400)
    raw_page = request.args.get("page", "1").strip()
    try:
        requested_page = int(raw_page)
    except ValueError:
        abort(400)
    if requested_page < 1:
        abort(400)

    status_counts = dict(
        db.session.execute(
            db.select(Quotation.status, func.count(Quotation.quotation_id))
            .where(Quotation.customer_id == current_user.id)
            .group_by(Quotation.status)
        ).all()
    )
    tab_counts = {
        "all": sum(status_counts.values()),
        "awaiting": status_counts.get("to_review", 0)
        + status_counts.get("draft", 0),
        "received": status_counts.get("sent", 0),
        "accepted": status_counts.get("accepted", 0)
        + status_counts.get("preparing", 0),
    }

    quotation_filters = [Quotation.customer_id == current_user.id]
    if status_filter == "awaiting":
        quotation_filters.append(Quotation.status.in_(("to_review", "draft")))
    elif status_filter == "received":
        quotation_filters.append(Quotation.status == "sent")
    elif status_filter == "accepted":
        quotation_filters.append(Quotation.status.in_(("accepted", "preparing")))

    filtered_count = db.session.scalar(
        db.select(func.count(Quotation.quotation_id)).where(*quotation_filters)
    ) or 0
    page_count = max(
        1,
        (filtered_count + CUSTOMER_QUOTATION_PAGE_SIZE - 1)
        // CUSTOMER_QUOTATION_PAGE_SIZE,
    )
    page = min(requested_page, page_count)
    quotations = db.session.scalars(
        db.select(Quotation)
        .options(
            joinedload(Quotation.owner),
            selectinload(Quotation.items),
        )
        .where(*quotation_filters)
        .order_by(Quotation.created_at.desc(), Quotation.quotation_id.desc())
        .limit(CUSTOMER_QUOTATION_PAGE_SIZE)
        .offset((page - 1) * CUSTOMER_QUOTATION_PAGE_SIZE)
    ).all()

    requested_quotation_id = request.args.get("quotation_id", type=int)
    selected_quotation = next(
        (
            quotation
            for quotation in quotations
            if quotation.quotation_id == requested_quotation_id
        ),
        None,
    )
    if selected_quotation is None and quotations:
        selected_quotation = quotations[0]

    status_labels = {
        "to_review": "Awaiting response",
        "draft": "Preparing response",
        "sent": "Received",
        "accepted": "Accepted",
        "preparing": "Preparing",
        "declined": "Declined",
        "expired": "Expired",
        "cancelled": "Cancelled",
    }
    return render_template(
        "customer/quotations.html",
        quotations=quotations,
        selected_quotation=selected_quotation,
        status_filter=status_filter,
        tab_counts=tab_counts,
        status_labels=status_labels,
        filtered_count=filtered_count,
        page=page,
        page_count=page_count,
        customer_quotation_page_size=CUSTOMER_QUOTATION_PAGE_SIZE,
    )


@main_bp.post("/customer/quotations/<int:quotation_id>/cancel")
@limiter.limit("10 per minute")
def customer_quotation_cancel(quotation_id):
    access_response = _customer_portal_access_response("quotation requests")
    if access_response:
        return access_response
    quotation = db.session.scalar(
        db.select(Quotation)
        .where(
            Quotation.quotation_id == quotation_id,
            Quotation.customer_id == current_user.id,
        )
        .with_for_update()
    )
    if quotation is None:
        abort(404)
    if quotation.status not in {"to_review", "draft", "sent"}:
        flash(
            "This quotation can no longer be cancelled. Contact the store if you need help.",
            "warning",
        )
        return redirect(
            url_for("main.customer_quotations", quotation_id=quotation_id)
        )

    quotation.status = "cancelled"
    _commit_customer_quotation_change(quotation_id, "cancel")
    flash("Quotation request cancelled.", "success")
    return redirect(
        url_for("main.customer_quotations", quotation_id=quotation_id)
    )


@main_bp.post("/customer/quotations/<int:quotation_id>/accept")
@limiter.limit("10 per minute")
def customer_quotation_accept(quotation_id):
    access_response = _customer_portal_access_response("quotation requests")
    if access_response:
        return access_response
    quotation = db.session.scalar(
        db.select(Quotation)
        .options(selectinload(Quotation.items).selectinload(QuotationItem.product))
        .where(
            Quotation.quotation_id == quotation_id,
            Quotation.customer_id == current_user.id,
        )
        .with_for_update()
    )
    if quotation is None:
        abort(404)
    if quotation.status in {"accepted", "preparing"}:
        flash("This quotation has already been accepted.", "info")
        return redirect(url_for("main.customer_cart"))
    if quotation.status != "sent":
        flash(
            "This quotation is not ready to accept. Wait for the store to send its response.",
            "warning",
        )
        return redirect(
            url_for("main.customer_quotations", quotation_id=quotation_id)
        )

    local_today = datetime.now(timezone(timedelta(hours=8))).date()
    if quotation.valid_until and quotation.valid_until < local_today:
        quotation.status = "expired"
        _commit_customer_quotation_change(quotation_id, "expire")
        flash("This quotation has expired. Ask the store for an updated quote.", "warning")
        return redirect(
            url_for("main.customer_quotations", quotation_id=quotation_id)
        )
    if not quotation.items:
        flash(
            "This quotation has no materials to add. Contact the store for help.",
            "warning",
        )
        return redirect(
            url_for("main.customer_quotations", quotation_id=quotation_id)
        )

    owner = db.session.get(User, quotation.owner_id)
    unavailable_items = [
        item
        for item in quotation.items
        if item.product is None
        or item.product.owner_id != quotation.owner_id
        or item.product.product_status != "active"
        or item.product.stock_quantity < item.quantity
    ]
    if (
        owner is None
        or owner.role != UserRole.OWNER.value
        or owner.account_status != AccountStatus.APPROVED.value
        or not owner.is_active
        or unavailable_items
    ):
        flash(
            "This quotation can no longer be accepted because the store or one of its items is unavailable. Contact the store for an updated quote.",
            "warning",
        )
        return redirect(
            url_for("main.customer_quotations", quotation_id=quotation_id)
        )

    db.session.execute(
        db.select(User.id)
        .where(User.id == current_user.id)
        .with_for_update()
    ).scalar_one()
    cart = db.session.scalar(
        db.select(CustomerCart)
        .options(selectinload(CustomerCart.items))
        .where(
            CustomerCart.customer_id == current_user.id,
            CustomerCart.owner_id == quotation.owner_id,
            CustomerCart.status == "active",
        )
        .with_for_update()
    )
    if cart is None:
        cart = CustomerCart(
            customer_id=current_user.id,
            owner_id=quotation.owner_id,
        )
        db.session.add(cart)
    already_added_ids = {
        item.source_quotation_item_id
        for item in cart.items
        if item.source_quotation_item_id is not None
    }
    for quotation_item in quotation.items:
        if quotation_item.quotation_item_id in already_added_ids:
            continue
        cart.items.append(
            CustomerCartItem(
                source_quotation_item=quotation_item,
                product_id=quotation_item.product_id,
                product_name=quotation_item.product_name,
                specification=quotation_item.specification,
                quantity=quotation_item.quantity,
                unit=quotation_item.unit,
                unit_price=quotation_item.unit_price,
                line_total=quotation_item.line_total,
            )
        )
    quotation.status = "accepted"
    _commit_customer_quotation_change(quotation_id, "accept")
    flash(
        "Quotation accepted and its materials were added to your store cart. "
        "This does not place an order or reserve inventory.",
        "success",
    )
    return redirect(url_for("main.customer_cart"))


@main_bp.get("/customer/cart")
def customer_cart():
    access_response = _customer_portal_access_response("your shopping cart")
    if access_response:
        return access_response
    carts = db.session.scalars(
        db.select(CustomerCart)
        .options(
            joinedload(CustomerCart.owner),
            selectinload(CustomerCart.items)
            .selectinload(CustomerCartItem.source_quotation_item)
            .joinedload(QuotationItem.quotation),
            selectinload(CustomerCart.items).joinedload(CustomerCartItem.product),
        )
        .where(
            CustomerCart.customer_id == current_user.id,
            CustomerCart.status == "active",
        )
        .order_by(CustomerCart.updated_at.desc(), CustomerCart.cart_id.desc())
    ).all()

    cart_sections = []
    for cart in carts:
        quote_groups = {}
        for item in cart.items:
            source_item = item.source_quotation_item
            quotation = source_item.quotation if source_item else None
            group_key = quotation.quotation_id if quotation else None
            if group_key not in quote_groups:
                quote_groups[group_key] = {
                    "quotation": quotation,
                    "items": [],
                    "subtotal": Decimal("0.00"),
                }
            quote_groups[group_key]["items"].append(item)
            quote_groups[group_key]["subtotal"] += item.line_total
        summary = _customer_cart_summary(
            cart,
            cart.fulfillment_method or "delivery",
        )
        cart_sections.append(
            {
                "cart": cart,
                "quotes": list(quote_groups.values()),
                "item_count": len(cart.items),
                "total_units": sum(item.quantity for item in cart.items),
                **summary,
            }
        )
    return render_template(
        "customer/cart.html",
        cart_sections=cart_sections,
    )


def _customer_cart_statement(cart_id, customer_id, *, for_update=False):
    statement = (
        db.select(CustomerCart)
        .options(
            joinedload(CustomerCart.owner),
            selectinload(CustomerCart.items).joinedload(CustomerCartItem.product),
            selectinload(CustomerCart.items)
            .selectinload(CustomerCartItem.source_quotation_item)
            .joinedload(QuotationItem.quotation),
        )
        .where(
            CustomerCart.cart_id == cart_id,
            CustomerCart.customer_id == customer_id,
            CustomerCart.status == "active",
        )
    )
    if for_update:
        statement = statement.with_for_update(of=CustomerCart)
    return statement


def _customer_cart_for_user(cart_id, *, for_update=False):
    statement = _customer_cart_statement(
        cart_id,
        current_user.id,
        for_update=for_update,
    )
    cart = db.session.scalar(statement)
    if cart is None:
        abort(404)
    return cart


def _customer_cart_summary(cart, fulfillment_method=None):
    subtotal = sum(
        (Decimal(item.line_total) for item in cart.items),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    quote_groups = {}
    for item in cart.items:
        source_item = item.source_quotation_item
        quotation = source_item.quotation if source_item else None
        if quotation is not None:
            quote_groups.setdefault(quotation.quotation_id, [quotation, Decimal("0.00")])
            quote_groups[quotation.quotation_id][1] += Decimal(item.line_total)

    discount = Decimal("0.00")
    quoted_delivery_fee = Decimal("0.00")
    for quotation, group_subtotal in quote_groups.values():
        if quotation.subtotal:
            group_discount = (
                Decimal(quotation.discount)
                * group_subtotal
                / Decimal(quotation.subtotal)
            ).quantize(Decimal("0.01"))
            discount += min(group_discount, group_subtotal)
        if quotation.fulfillment_method == "delivery":
            quoted_delivery_fee += Decimal(quotation.delivery_fee)

    selected_fulfillment = fulfillment_method or cart.fulfillment_method
    delivery_fee = (
        Decimal(cart.delivery_fee)
        if selected_fulfillment == "delivery" and cart.delivery_fee
        else quoted_delivery_fee
        if selected_fulfillment == "delivery"
        else Decimal("0.00")
    ).quantize(Decimal("0.01"))
    total = max(subtotal - discount, Decimal("0.00")) + delivery_fee
    return {
        "subtotal": subtotal,
        "discount": discount.quantize(Decimal("0.01")),
        "delivery_fee": delivery_fee,
        "total": total.quantize(Decimal("0.01")),
    }


def _paymongo_configuration():
    mode = current_app.config.get("PAYMONGO_MODE", "test")
    if mode not in {"test", "live"}:
        return None
    secret_key = current_app.config.get("PAYMONGO_SECRET_KEY", "")
    public_key = current_app.config.get("PAYMONGO_PUBLIC_KEY", "")
    expected_prefix = "sk_live_" if mode == "live" else "sk_test_"
    expected_public_prefix = "pk_live_" if mode == "live" else "pk_test_"
    webhook_secret = current_app.config.get(
        "PAYMONGO_LIVE_WEBHOOK_SECRET"
        if mode == "live"
        else "PAYMONGO_TEST_WEBHOOK_SECRET",
        "",
    )
    return_base_url = current_app.config.get("PAYMONGO_RETURN_BASE_URL", "")
    parsed_base_url = urlparse(return_base_url)
    if (
        not isinstance(secret_key, str)
        or not secret_key.startswith(expected_prefix)
        or not isinstance(public_key, str)
        or not public_key.startswith(expected_public_prefix)
        or not isinstance(webhook_secret, str)
        or not webhook_secret
        or parsed_base_url.scheme != "https"
        or not parsed_base_url.hostname
        or parsed_base_url.username
        or parsed_base_url.password
        or parsed_base_url.query
        or parsed_base_url.fragment
    ):
        return None
    payment_method_types = tuple(
        method.strip()
        for method in current_app.config.get(
            "PAYMONGO_PAYMENT_METHOD_TYPES",
            "card,gcash,paymaya,qrph",
        ).split(",")
        if method.strip()
    )
    if not payment_method_types:
        return None
    supported_custom_methods = {
        "card",
        "gcash",
        "paymaya",
        "qrph",
        "grab_pay",
        "shopeepay",
        "billease",
    }
    if any(method not in supported_custom_methods for method in payment_method_types):
        current_app.logger.error(
            "PayMongo custom checkout has unsupported payment methods configured."
        )
        return None
    return {
        "mode": mode,
        "secret_key": secret_key,
        "public_key": public_key,
        "webhook_secret": webhook_secret,
        "return_base_url": return_base_url.rstrip("/"),
        "payment_method_types": payment_method_types,
        "timeout": max(
            1,
            min(60, int(current_app.config.get("PAYMONGO_REQUEST_TIMEOUT_SECONDS", 15))),
        ),
    }


def _render_customer_cart_checkout(
    cart,
    stage,
    *,
    form_values=None,
    status=200,
):
    values = dict(form_values or {})
    paymongo_configuration = _paymongo_configuration()
    if stage == "payment":
        values.setdefault(
            "payment_method",
            "paymongo"
            if paymongo_configuration
            else "cod"
            if cart.fulfillment_method == "delivery"
            else "cash",
        )
    summary = _customer_cart_summary(cart, values.get("fulfillment_method"))
    delivery_estimate = _customer_cart_summary(cart, "delivery")
    pickup_estimate = _customer_cart_summary(cart, "pickup")
    today = datetime.now(timezone(timedelta(hours=8))).date()
    store_details = (
        db.session.scalar(
            db.select(StoreDetails).where(StoreDetails.owner_id == cart.owner_id)
        )
        if stage == "delivery"
        else None
    )
    saved_pin_is_valid = (
        cart.delivery_latitude is not None
        and cart.delivery_longitude is not None
        and isfinite(cart.delivery_latitude)
        and isfinite(cart.delivery_longitude)
        and -90 <= cart.delivery_latitude <= 90
        and -180 <= cart.delivery_longitude <= 180
    )
    store_pin_is_valid = (
        store_details is not None
        and store_details.latitude is not None
        and store_details.longitude is not None
        and isfinite(store_details.latitude)
        and isfinite(store_details.longitude)
        and -90 <= store_details.latitude <= 90
        and -180 <= store_details.longitude <= 180
    )
    if saved_pin_is_valid:
        map_center_latitude = cart.delivery_latitude
        map_center_longitude = cart.delivery_longitude
        map_initial_zoom = 16
    elif store_pin_is_valid:
        map_center_latitude = store_details.latitude
        map_center_longitude = store_details.longitude
        map_initial_zoom = 14
    else:
        map_center_latitude = 12.8797
        map_center_longitude = 121.7740
        map_initial_zoom = 5
    return (
        render_template(
            "customer/cart_checkout.html",
            cart=cart,
            stage=stage,
            summary=summary,
            delivery_estimate=delivery_estimate,
            pickup_estimate=pickup_estimate,
            form_values=values,
            paymongo_enabled=paymongo_configuration is not None,
            paymongo_payment_methods=(
                paymongo_configuration["payment_method_types"]
                if paymongo_configuration
                else ()
            ),
            time_slots=CUSTOMER_CHECKOUT_TIME_SLOTS,
            minimum_delivery_date=today.isoformat(),
            maximum_delivery_date=(today + timedelta(days=60)).isoformat(),
            mapbox_public_token=current_app.config.get("MAPBOX_PUBLIC_TOKEN", ""),
            map_center_latitude=map_center_latitude,
            map_center_longitude=map_center_longitude,
            map_initial_zoom=map_initial_zoom,
        ),
        status,
    )


@main_bp.post("/customer/cart/<int:cart_id>/items/<int:item_id>/quantity")
@limiter.limit("120 per minute", key_func=_customer_cart_quantity_rate_limit_key)
def customer_cart_update_quantity(cart_id, item_id):
    access_response = _customer_portal_access_response("your shopping cart")
    if access_response:
        return access_response
    cart = _customer_cart_for_user(cart_id)
    item = next((row for row in cart.items if row.cart_item_id == item_id), None)
    if item is None:
        abort(404)
    try:
        change = int(request.form.get("change", ""))
    except ValueError:
        abort(400)
    if change not in {-1, 1}:
        abort(400)
    quantity = item.quantity + change
    if quantity < 1:
        abort(400)
    cart_product_quantity = sum(
        row.quantity for row in cart.items if row.product_id == item.product_id
    )
    if (
        item.product is None
        or item.product.owner_id != cart.owner_id
        or (
            change == 1
            and (
                item.product.product_status != "active"
                or cart_product_quantity + 1 > item.product.stock_quantity
            )
        )
    ):
        flash("That quantity is no longer available from the store.", "warning")
        return redirect(url_for("main.customer_cart"))

    item.quantity = quantity
    item.line_total = (
        Decimal(item.unit_price) * quantity
    ).quantize(Decimal("0.01"))
    cart.updated_at = datetime.now(UTC)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Customer cart quantity update failed | customer_id=%s cart_id=%s item_id=%s",
            current_user.id,
            cart_id,
            item_id,
        )
        raise
    return redirect(url_for("main.customer_cart"))


@main_bp.post("/customer/cart/<int:cart_id>/items/<int:item_id>/remove")
@limiter.limit("20 per minute")
def customer_cart_remove_item(cart_id, item_id):
    access_response = _customer_portal_access_response("your shopping cart")
    if access_response:
        return access_response
    cart = _customer_cart_for_user(cart_id)
    item = next((row for row in cart.items if row.cart_item_id == item_id), None)
    if item is None:
        abort(404)
    db.session.delete(item)
    if len(cart.items) == 1:
        db.session.delete(cart)
    else:
        cart.updated_at = datetime.now(UTC)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Customer cart item removal failed | customer_id=%s cart_id=%s item_id=%s",
            current_user.id,
            cart_id,
            item_id,
        )
        raise
    flash("Material removed from your cart.", "success")
    return redirect(url_for("main.customer_cart"))


@main_bp.route("/customer/cart/<int:cart_id>/delivery", methods=["GET", "POST"])
@limiter.limit("30 per minute")
def customer_cart_delivery(cart_id):
    access_response = _customer_portal_access_response("delivery and pickup")
    if access_response:
        return access_response
    cart = _customer_cart_for_user(cart_id)
    if not cart.items:
        flash("Your store cart is empty.", "warning")
        return redirect(url_for("main.customer_cart"))

    form_values = {
        "fulfillment_method": cart.fulfillment_method or "delivery",
        "recipient_name": cart.recipient_name or current_user.full_name,
        "contact_number": cart.contact_number or current_user.phone or "",
        "delivery_address": cart.delivery_address or "",
        "delivery_city_municipality": cart.delivery_city_municipality or "",
        "delivery_latitude": (
            str(cart.delivery_latitude) if cart.delivery_latitude is not None else ""
        ),
        "delivery_longitude": (
            str(cart.delivery_longitude) if cart.delivery_longitude is not None else ""
        ),
        "delivery_pin_confirmed": "",
        "delivery_instructions": cart.delivery_instructions or "",
        "delivery_date": (
            cart.delivery_date.isoformat()
            if cart.delivery_date
            else datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        ),
        "time_slot": cart.time_slot or CUSTOMER_CHECKOUT_TIME_SLOTS[0],
    }
    if request.method == "POST":
        form_values = {
            "fulfillment_method": request.form.get(
                "fulfillment_method", ""
            ).strip(),
            "recipient_name": request.form.get("recipient_name", "").strip(),
            "contact_number": request.form.get("contact_number", "").strip(),
            "delivery_address": request.form.get("delivery_address", "").strip(),
            "delivery_city_municipality": request.form.get(
                "delivery_city_municipality", ""
            ).strip(),
            "delivery_latitude": request.form.get("delivery_latitude", "").strip(),
            "delivery_longitude": request.form.get("delivery_longitude", "").strip(),
            "delivery_pin_confirmed": request.form.get(
                "delivery_pin_confirmed", ""
            ).strip(),
            "delivery_instructions": request.form.get(
                "delivery_instructions", ""
            ).strip(),
            "delivery_date": request.form.get("delivery_date", "").strip(),
            "time_slot": request.form.get("time_slot", "").strip(),
        }
        errors = []
        if form_values["fulfillment_method"] not in {"delivery", "pickup"}:
            abort(400)
        if not form_values["recipient_name"] or len(form_values["recipient_name"]) > 150:
            errors.append("Enter the recipient name up to 150 characters.")
        if not 7 <= len(form_values["contact_number"]) <= 50:
            errors.append("Enter a contact number between 7 and 50 characters.")
        if len(form_values["delivery_instructions"]) > 500:
            errors.append("Delivery instructions must be 500 characters or fewer.")

        delivery_date = None
        delivery_latitude = None
        delivery_longitude = None
        if form_values["fulfillment_method"] == "delivery":
            if not form_values["delivery_address"] or len(form_values["delivery_address"]) > 1000:
                errors.append("Enter a street address up to 1,000 characters.")
            if (
                not form_values["delivery_city_municipality"]
                or len(form_values["delivery_city_municipality"]) > 100
            ):
                errors.append("Enter a city or municipality up to 100 characters.")
            try:
                delivery_date = date.fromisoformat(form_values["delivery_date"])
            except ValueError:
                errors.append("Choose a valid delivery date.")
            if delivery_date is not None:
                today = datetime.now(timezone(timedelta(hours=8))).date()
                if not today <= delivery_date <= today + timedelta(days=60):
                    errors.append("Choose a delivery date within the next 60 days.")
            if form_values["time_slot"] not in CUSTOMER_CHECKOUT_TIME_SLOTS:
                errors.append("Choose an available delivery time slot.")
            try:
                delivery_latitude = _customer_store_coordinate(
                    form_values["delivery_latitude"],
                    -90,
                    90,
                )
                delivery_longitude = _customer_store_coordinate(
                    form_values["delivery_longitude"],
                    -180,
                    180,
                )
            except ValueError:
                errors.append("Choose a valid delivery location on the map.")
            else:
                if delivery_latitude is None or delivery_longitude is None:
                    errors.append("Pin the exact delivery location on the map.")
                elif form_values["delivery_pin_confirmed"] != "yes":
                    errors.append("Confirm that the map pin marks the delivery drop-off.")
        if errors:
            for error in errors:
                flash(error, "warning")
            return _render_customer_cart_checkout(
                cart,
                "delivery",
                form_values=form_values,
                status=400,
            )

        cart.fulfillment_method = form_values["fulfillment_method"]
        cart.recipient_name = form_values["recipient_name"]
        cart.contact_number = form_values["contact_number"]
        cart.delivery_address = (
            form_values["delivery_address"]
            if cart.fulfillment_method == "delivery"
            else None
        )
        cart.delivery_city_municipality = (
            form_values["delivery_city_municipality"]
            if cart.fulfillment_method == "delivery"
            else None
        )
        cart.delivery_latitude = (
            delivery_latitude if cart.fulfillment_method == "delivery" else None
        )
        cart.delivery_longitude = (
            delivery_longitude if cart.fulfillment_method == "delivery" else None
        )
        cart.delivery_instructions = (
            form_values["delivery_instructions"] or None
            if cart.fulfillment_method == "delivery"
            else None
        )
        cart.delivery_date = (
            delivery_date if cart.fulfillment_method == "delivery" else None
        )
        cart.time_slot = (
            form_values["time_slot"]
            if cart.fulfillment_method == "delivery"
            else None
        )
        cart.delivery_fee = (
            _customer_cart_summary(cart, "delivery")["delivery_fee"]
            if cart.fulfillment_method == "delivery"
            else Decimal("0.00")
        )
        cart.updated_at = datetime.now(UTC)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Customer checkout details failed | customer_id=%s cart_id=%s",
                current_user.id,
                cart_id,
            )
            raise
        return redirect(url_for("main.customer_cart_payment", cart_id=cart_id))

    return _render_customer_cart_checkout(
        cart,
        "delivery",
        form_values=form_values,
    )


def _create_paymongo_payment_intent_for_order(order_id, customer_id):
    order = db.session.scalar(
        db.select(Order)
        .where(
            Order.order_id == order_id,
            Order.customer_id == customer_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if (
        order is None
        or order.payment_method != "paymongo"
        or order.order_status == "cancelled"
    ):
        abort(404)
    if order.payment_status == "paid":
        return None

    payment = db.session.scalar(
        db.select(Payment)
        .where(
            Payment.order_id == order.order_id,
            Payment.customer_id == customer_id,
        )
        .with_for_update()
    )
    if payment is None or payment.status != "awaiting_payment":
        abort(404)
    if payment.payment_intent_id and payment.provider_client_key:
        return payment
    if payment.checkout_url and not payment.payment_intent_id:
        return payment
    if payment.checkout_session_id:
        raise PayMongoError(
            "This order has an older hosted checkout session. Complete or expire that session before retrying."
        )

    configuration = _paymongo_configuration()
    if configuration is None:
        raise PayMongoError(
            "Custom PayMongo checkout is not configured. Check the matching public key, secret key, webhook secret, and HTTPS return URL."
        )
    intent = create_payment_intent(
        configuration["secret_key"],
        order_id=order.order_id,
        amount=order.amount,
        payment_method_types=configuration["payment_method_types"],
        timeout=configuration["timeout"],
    )
    expected_livemode = configuration["mode"] == "live"
    if intent["livemode"] is not expected_livemode:
        raise PayMongoError(
            "PayMongo returned a Payment Intent for the wrong mode."
        )
    payment.payment_intent_id = intent["id"]
    payment.provider_client_key = intent["client_key"]
    payment.provider_livemode = intent["livemode"]
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "PayMongo Payment Intent could not be saved | order_id=%s",
            order.order_id,
        )
        raise
    return payment


def _create_paymongo_payment_intent_for_cart(cart_id, customer_id):
    cart = db.session.scalar(
        db.select(CustomerCart)
        .options(
            selectinload(CustomerCart.items).joinedload(CustomerCartItem.product),
            selectinload(CustomerCart.items)
            .selectinload(CustomerCartItem.source_quotation_item)
            .joinedload(QuotationItem.quotation),
        )
        .where(
            CustomerCart.cart_id == cart_id,
            CustomerCart.customer_id == customer_id,
            CustomerCart.status == "active",
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if cart is None or not cart.items:
        abort(404)

    configuration = _paymongo_configuration()
    if configuration is None:
        raise PayMongoError(
            "Custom PayMongo checkout is not configured. Check the matching public key, secret key, webhook secret, and HTTPS return URL."
        )

    pending_payment = db.session.scalar(
        db.select(Payment)
        .where(
            Payment.customer_cart_id == cart.cart_id,
            Payment.customer_id == customer_id,
            Payment.order_id.is_(None),
            Payment.status == "awaiting_payment",
        )
        .order_by(Payment.created_at.desc(), Payment.payment_id.desc())
        .with_for_update()
    )
    if (
        pending_payment is not None
        and pending_payment.payment_intent_id
        and pending_payment.provider_client_key
    ):
        return pending_payment

    owner = db.session.get(User, cart.owner_id)
    if (
        owner is None
        or owner.role != UserRole.OWNER.value
        or owner.account_status != AccountStatus.APPROVED.value
        or not owner.is_active
    ):
        raise PayMongoError("This store is currently unavailable.")

    requested_by_product = {}
    for item in cart.items:
        if (
            item.product is None
            or item.product.owner_id != cart.owner_id
            or item.product.product_status != "active"
        ):
            raise PayMongoError(
                f"{item.product_name} is no longer available from this store."
            )
        source_item = item.source_quotation_item
        quotation = source_item.quotation if source_item else None
        if quotation and quotation.status not in {"accepted", "preparing"}:
            raise PayMongoError(
                "One of the accepted quotations is no longer active. Review your cart."
            )
        requested_by_product[item.product_id] = (
            requested_by_product.get(item.product_id, 0) + item.quantity
        )

    products = db.session.scalars(
        db.select(Product)
        .where(Product.product_id.in_(requested_by_product))
        .with_for_update()
    ).all()
    products_by_id = {product.product_id: product for product in products}
    for product_id, quantity in requested_by_product.items():
        product = products_by_id.get(product_id)
        if (
            product is None
            or product.owner_id != cart.owner_id
            or product.product_status != "active"
            or product.stock_quantity < quantity
        ):
            raise PayMongoError(
                "One or more materials no longer have enough stock. Update your cart before placing the order."
            )

    summary = _customer_cart_summary(cart, cart.fulfillment_method)
    checkout_snapshot = {
        "order_id": f"BC-{uuid4().hex[:12].upper()}",
        "cart_id": cart.cart_id,
        "customer_id": customer_id,
        "owner_id": cart.owner_id,
        "customer_name": (cart.recipient_name or current_user.full_name)[:150],
        "customer_contact_number": cart.contact_number,
        "customer_email": current_user.email,
        "fulfillment_method": cart.fulfillment_method,
        "recipient_name": cart.recipient_name,
        "contact_number": cart.contact_number,
        "delivery_address": cart.delivery_address,
        "delivery_city_municipality": cart.delivery_city_municipality,
        "delivery_latitude": cart.delivery_latitude,
        "delivery_longitude": cart.delivery_longitude,
        "delivery_instructions": cart.delivery_instructions,
        "delivery_date": (
            cart.delivery_date.isoformat() if cart.delivery_date else None
        ),
        "time_slot": cart.time_slot,
        "delivery_fee": str(summary["delivery_fee"]),
        "amount": str(summary["total"]),
        "items": [
            {
                "cart_item_id": item.cart_item_id,
                "product_id": item.product_id,
                "product_name": item.product_name,
                "specification": item.specification,
                "quantity": item.quantity,
                "unit": item.unit,
                "unit_price": str(item.unit_price),
                "line_total": str(item.line_total),
            }
            for item in cart.items
        ],
    }

    payment = pending_payment
    if payment is None:
        payment = Payment(
            owner_id=cart.owner_id,
            reference_code=f"PAY-{uuid4().hex[:12].upper()}",
            customer_cart_id=cart.cart_id,
            customer_id=customer_id,
            customer_name=checkout_snapshot["customer_name"],
            collection_method="paymongo",
            amount=summary["total"],
            status="awaiting_payment",
        )
        db.session.add(payment)
    payment.checkout_snapshot = checkout_snapshot
    payment.amount = summary["total"]
    db.session.flush()

    intent = create_payment_intent(
        configuration["secret_key"],
        cart_id=cart.cart_id,
        amount=summary["total"],
        payment_method_types=configuration["payment_method_types"],
        timeout=configuration["timeout"],
    )
    expected_livemode = configuration["mode"] == "live"
    if intent["livemode"] is not expected_livemode:
        raise PayMongoError(
            "PayMongo returned a Payment Intent for the wrong mode."
        )
    payment.payment_intent_id = intent["id"]
    payment.provider_client_key = intent["client_key"]
    payment.provider_livemode = intent["livemode"]
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "PayMongo cart Payment Intent could not be saved | cart_id=%s",
            cart_id,
        )
        raise
    return payment


def _place_customer_order(cart_id, payment_method):
    cart = _customer_cart_for_user(cart_id, for_update=True)
    if not cart.items:
        abort(400)
    if cart.fulfillment_method not in {"delivery", "pickup"}:
        abort(400)
    if (
        cart.fulfillment_method == "delivery"
        and (
            not cart.delivery_address
            or not cart.delivery_city_municipality
            or cart.delivery_latitude is None
            or cart.delivery_longitude is None
            or cart.delivery_date is None
            or cart.time_slot not in CUSTOMER_CHECKOUT_TIME_SLOTS
        )
    ):
        abort(400)
    allowed_payment_methods = (
        {"cod"} if cart.fulfillment_method == "delivery" else {"cash"}
    )
    if payment_method not in allowed_payment_methods:
        abort(400)

    owner = db.session.get(User, cart.owner_id)
    if (
        owner is None
        or owner.role != UserRole.OWNER.value
        or owner.account_status != AccountStatus.APPROVED.value
        or not owner.is_active
    ):
        flash("This store is currently unavailable. Your cart has been kept.", "warning")
        return None

    requested_by_product = {}
    for item in cart.items:
        if (
            item.product is None
            or item.product.owner_id != cart.owner_id
            or item.product.product_status != "active"
        ):
            flash(
                f"{item.product_name} is no longer available from this store.",
                "warning",
            )
            return None
        source_item = item.source_quotation_item
        quotation = source_item.quotation if source_item else None
        if quotation and quotation.status not in {"accepted", "preparing"}:
            flash(
                "One of the accepted quotations is no longer active. Review your cart.",
                "warning",
            )
            return None
        requested_by_product[item.product_id] = (
            requested_by_product.get(item.product_id, 0) + item.quantity
        )

    products = db.session.scalars(
        db.select(Product)
        .where(Product.product_id.in_(requested_by_product))
        .with_for_update()
    ).all()
    products_by_id = {product.product_id: product for product in products}
    for product_id, quantity in requested_by_product.items():
        product = products_by_id.get(product_id)
        if (
            product is None
            or product.owner_id != cart.owner_id
            or product.product_status != "active"
            or product.stock_quantity < quantity
        ):
            flash(
                "One or more materials no longer have enough stock. Update your cart before placing the order.",
                "warning",
            )
            return None

    summary = _customer_cart_summary(cart, cart.fulfillment_method)
    order_id = f"BC-{uuid4().hex[:12].upper()}"
    order = Order(
        order_id=order_id,
        owner_id=cart.owner_id,
        customer_id=current_user.id,
        created_by_id=current_user.id,
        customer_name=(cart.recipient_name or current_user.full_name)[:150],
        customer_contact_number=cart.contact_number,
        customer_email=current_user.email,
        order_source="online",
        amount=summary["total"],
        payment_method=payment_method,
        payment_status="awaiting_payment",
        fulfillment_method=cart.fulfillment_method,
        order_status="to_process",
    )
    record_order_activity(
        order,
        "status",
        to_status="to_process",
        note="Order created; awaiting payment.",
    )
    for item in cart.items:
        order.items.append(
            OrderItem(
                product_id=item.product_id,
                product_name=item.product_name,
                specification=item.specification,
                quantity=item.quantity,
                unit=item.unit,
                unit_price=item.unit_price,
                line_total=item.line_total,
            )
        )
    db.session.add(order)
    db.session.add(
        Payment(
            owner_id=cart.owner_id,
            reference_code=f"PAY-{uuid4().hex[:12].upper()}",
            order_id=order_id,
            customer_id=current_user.id,
            customer_name=order.customer_name,
            collection_method=payment_method,
            amount=summary["total"],
            status="awaiting_payment",
        )
    )

    if cart.fulfillment_method == "delivery":
        delivery = Delivery(
            owner_id=cart.owner_id,
            order_id=order_id,
            customer_name=order.customer_name,
            contact_number=cart.contact_number,
            delivery_address=(
                f"{cart.delivery_address}, {cart.delivery_city_municipality}"
            ),
            delivery_latitude=cart.delivery_latitude,
            delivery_longitude=cart.delivery_longitude,
            delivery_instructions=cart.delivery_instructions,
            delivery_date=cart.delivery_date,
            time_slot=cart.time_slot,
            delivery_fee=summary["delivery_fee"],
            total_amount=summary["total"],
            status="scheduled",
            items=[
                DeliveryItem(
                    product_id=item.product_id,
                    item_name=item.product_name,
                    quantity=item.quantity,
                    unit=item.unit,
                    line_total=item.line_total,
                )
                for item in cart.items
            ],
        )
        db.session.add(delivery)

    for product_id, quantity in requested_by_product.items():
        product = products_by_id[product_id]
        product.stock_quantity -= quantity
        db.session.add(
            StockMovement(
                product_id=product_id,
                quantity_change=-quantity,
                movement_reason="Customer online order",
                reference_notes=order_id,
            )
        )
    cart.status = "submitted"
    cart.updated_at = datetime.now(UTC)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Customer order placement failed | customer_id=%s cart_id=%s order_id=%s",
            current_user.id,
            cart_id,
            order_id,
        )
        raise
    return order


@main_bp.route("/customer/cart/<int:cart_id>/payment", methods=["GET", "POST"])
@limiter.limit("20 per minute")
def customer_cart_payment(cart_id):
    access_response = _customer_portal_access_response("payment")
    if access_response:
        return access_response
    cart = _customer_cart_for_user(cart_id)
    if (
        not cart.items
        or cart.fulfillment_method not in {"delivery", "pickup"}
        or not cart.recipient_name
        or not cart.contact_number
        or (
            cart.fulfillment_method == "delivery"
            and (
                not cart.delivery_address
                or not cart.delivery_city_municipality
                or cart.delivery_latitude is None
                or cart.delivery_longitude is None
                or cart.delivery_date is None
                or cart.time_slot not in CUSTOMER_CHECKOUT_TIME_SLOTS
            )
        )
    ):
        flash("Complete your delivery or pickup details first.", "warning")
        return redirect(
            url_for("main.customer_cart_delivery", cart_id=cart_id)
        )

    offline_payment_method = (
        "cod" if cart.fulfillment_method == "delivery" else "cash"
    )
    allowed_payment_methods = {"paymongo", offline_payment_method}
    if request.method == "POST":
        submitted_method = request.form.get("payment_method", "").strip()
        if submitted_method not in allowed_payment_methods:
            abort(400)
        if submitted_method == "paymongo" and _paymongo_configuration() is None:
            flash(
                "PayMongo checkout is not configured yet. Choose the offline payment option.",
                "warning",
            )
            return _render_customer_cart_checkout(
                cart,
                "payment",
                form_values={"payment_method": offline_payment_method},
                status=503,
            )
        if submitted_method == "paymongo":
            pending_payment = db.session.scalar(
                db.select(Payment).where(
                    Payment.customer_cart_id == cart.cart_id,
                    Payment.customer_id == current_user.id,
                    Payment.order_id.is_(None),
                    Payment.status == "awaiting_payment",
                    Payment.payment_intent_id.is_not(None),
                )
            )
            if pending_payment is not None:
                return redirect(
                    url_for(
                        "main.customer_cart_paymongo_checkout_page",
                        cart_id=cart.cart_id,
                    )
                )
            try:
                _create_paymongo_payment_intent_for_cart(
                    cart.cart_id,
                    current_user.id,
                )
            except PayMongoError as exc:
                db.session.rollback()
                current_app.logger.warning(
                    "PayMongo cart checkout could not be prepared | cart_id=%s error=%s",
                    cart.cart_id,
                    exc,
                )
                flash(
                    "Online checkout could not be prepared. Your cart is unchanged; please review it and try again.",
                    "warning",
                )
                return redirect(
                    url_for("main.customer_cart_payment", cart_id=cart.cart_id)
                )
            return redirect(
                url_for(
                    "main.customer_cart_paymongo_checkout_page",
                    cart_id=cart.cart_id,
                )
            )

        pending_payment = db.session.scalar(
            db.select(Payment).where(
                Payment.customer_cart_id == cart.cart_id,
                Payment.customer_id == current_user.id,
                Payment.order_id.is_(None),
                Payment.status == "awaiting_payment",
                Payment.payment_intent_id.is_not(None),
            )
        )
        if pending_payment is not None:
            flash(
                "Finish the online payment already started before switching to an offline payment method.",
                "warning",
            )
            return redirect(
                url_for(
                    "main.customer_cart_paymongo_checkout_page",
                    cart_id=cart.cart_id,
                )
            )
        order = _place_customer_order(cart_id, submitted_method)
        if order is None:
            return redirect(url_for("main.customer_cart"))
        flash(
            f"Order {order.order_id} was placed. Payment is due "
            f"{'on delivery' if submitted_method == 'cod' else 'at the store'}.",
            "success",
        )
        return redirect(
            url_for("main.customer_order_detail", order_id=order.order_id)
        )

    return _render_customer_cart_checkout(cart, "payment")


@main_bp.post("/customer/orders/<string:order_id>/paymongo-checkout")
@limiter.limit("10 per minute")
def customer_order_paymongo_checkout(order_id):
    access_response = _customer_portal_access_response("payment")
    if access_response:
        return access_response
    try:
        payment = _create_paymongo_payment_intent_for_order(
            order_id,
            current_user.id,
        )
    except PayMongoError as exc:
        db.session.rollback()
        current_app.logger.warning(
            "PayMongo Payment Intent retry failed | order_id=%s error=%s",
            order_id,
            exc,
        )
        flash("Secure online checkout could not be opened. Please try again later.", "warning")
        return redirect(
            url_for("main.customer_order_detail", order_id=order_id)
        )
    if payment:
        if payment.checkout_url and not payment.payment_intent_id:
            return redirect(payment.checkout_url)
        return redirect(
            url_for(
                "main.customer_paymongo_checkout_page",
                order_id=order_id,
            )
        )
    flash("This order is already paid or no longer accepts payment.", "info")
    return redirect(url_for("main.customer_order_detail", order_id=order_id))


@main_bp.get("/customer/orders/<string:order_id>/paymongo")
@limiter.limit("30 per minute")
def customer_paymongo_checkout_page(order_id):
    access_response = _customer_portal_access_response("payment")
    if access_response:
        return access_response
    order = db.session.scalar(
        db.select(Order)
        .options(joinedload(Order.owner), selectinload(Order.items))
        .where(
            Order.order_id == order_id,
            Order.customer_id == current_user.id,
            Order.payment_method == "paymongo",
        )
    )
    payment = db.session.scalar(
        db.select(Payment).where(
            Payment.order_id == order_id,
            Payment.customer_id == current_user.id,
        )
    )
    if order is None or payment is None or order.order_status == "cancelled":
        abort(404)
    if payment.status == "paid":
        return redirect(
            url_for("main.customer_order_detail", order_id=order_id)
        )
    if payment.checkout_url and not payment.payment_intent_id:
        return redirect(payment.checkout_url)
    configuration = _paymongo_configuration()
    if (
        configuration is None
        or not payment.payment_intent_id
        or not payment.provider_client_key
    ):
        flash("Online checkout is not ready. Please try again from your order.", "warning")
        return redirect(
            url_for("main.customer_order_detail", order_id=order_id)
        )
    return _render_paymongo_checkout(
        payment,
        configuration,
        order=order,
    )


def _render_paymongo_checkout(
    payment,
    configuration,
    *,
    order=None,
    cart_checkout=False,
):
    fallback_url = (
        url_for("main.customer_cart_payment", cart_id=payment.customer_cart_id)
        if cart_checkout
        else url_for("main.customer_order_detail", order_id=order.order_id)
    )
    try:
        intent = retrieve_payment_intent(
            configuration["secret_key"],
            payment.payment_intent_id,
            timeout=configuration["timeout"],
        )
    except PayMongoError as exc:
        current_app.logger.warning(
            "PayMongo Payment Intent could not be retrieved | payment_id=%s error=%s",
            payment.payment_id,
            exc,
        )
        flash("We couldn't load payment options. Please try again shortly.", "warning")
        return redirect(fallback_url)
    if intent.get("livemode") is not payment.provider_livemode:
        current_app.logger.error(
            "PayMongo Payment Intent mode mismatch | payment_id=%s",
            payment.payment_id,
        )
        abort(409)
    expected_amount = int(
        (Decimal(payment.amount) * 100).quantize(
            Decimal(1),
            rounding=ROUND_HALF_UP,
        )
    )
    if (
        intent.get("amount") != expected_amount
        or str(intent.get("currency", "")).upper() != "PHP"
    ):
        current_app.logger.error(
            "PayMongo Payment Intent amount or currency mismatch | payment_id=%s",
            payment.payment_id,
        )
        abort(409)
    next_action = intent.get("next_action")
    redirect_url = None
    qr_image_url = None
    if isinstance(next_action, dict):
        redirect_action = next_action.get("redirect")
        candidate_url = (
            redirect_action.get("url")
            if isinstance(redirect_action, dict)
            else None
        )
        parsed_redirect = urlparse(candidate_url or "")
        if (
            parsed_redirect.scheme == "https"
            and parsed_redirect.hostname
            and not parsed_redirect.username
            and not parsed_redirect.password
        ):
            redirect_url = candidate_url
        code_action = next_action.get("code")
        candidate_image = (
            code_action.get("image_url")
            if isinstance(code_action, dict)
            else None
        )
        if (
            isinstance(candidate_image, str)
            and (
                candidate_image.startswith(
                    ("data:image/png;base64,", "data:image/jpeg;base64,")
                )
                or urlparse(candidate_image).scheme == "https"
            )
        ):
            qr_image_url = candidate_image
    if cart_checkout and not isinstance(payment.checkout_snapshot, dict):
        current_app.logger.error(
            "PayMongo cart checkout is missing its checkout snapshot | payment_id=%s",
            payment.payment_id,
        )
        abort(409)
    if cart_checkout:
        return_path = url_for(
            "main.customer_cart_paymongo_return",
            cart_id=payment.customer_cart_id,
            payment_id=payment.payment_id,
        )
        status_url = url_for(
            "main.customer_cart_paymongo_payment_status",
            cart_id=payment.customer_cart_id,
            payment_id=payment.payment_id,
        )
        method_url = url_for(
            "main.customer_cart_paymongo_set_method",
            cart_id=payment.customer_cart_id,
            payment_id=payment.payment_id,
        )
    else:
        return_path = url_for(
            "main.customer_paymongo_return",
            order_id=order.order_id,
        )
        status_url = url_for(
            "main.customer_paymongo_payment_status",
            order_id=order.order_id,
        )
        method_url = url_for(
            "main.customer_paymongo_set_method",
            order_id=order.order_id,
        )
    checkout_snapshot = payment.checkout_snapshot
    if cart_checkout:
        checkout_snapshot = {
            **payment.checkout_snapshot,
            "items": [
                SimpleNamespace(
                    **{
                        **item,
                        "unit_price": Decimal(item["unit_price"]),
                        "line_total": Decimal(item["line_total"]),
                    }
                )
                for item in payment.checkout_snapshot["items"]
            ],
        }
    response = make_response(
        render_template(
            "customer/paymongo_checkout.html",
            order=order,
            payment=payment,
            cart_checkout=cart_checkout,
            checkout_snapshot=checkout_snapshot,
            payment_intent_status=intent.get("status", ""),
            payment_redirect_url=redirect_url,
            payment_qr_image_url=qr_image_url,
            paymongo_public_key=configuration["public_key"],
            payment_method_types=configuration["payment_method_types"],
            return_url=f"{configuration['return_base_url']}{return_path}",
            payment_return_page_url=return_path,
            status_url=status_url,
            method_url=method_url,
        )
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@main_bp.get("/customer/cart/<int:cart_id>/paymongo")
@limiter.limit("30 per minute")
def customer_cart_paymongo_checkout_page(cart_id):
    access_response = _customer_portal_access_response("payment")
    if access_response:
        return access_response
    payment_statement = (
        db.select(Payment)
        .options(joinedload(Payment.owner))
        .where(
            Payment.customer_cart_id == cart_id,
            Payment.customer_id == current_user.id,
            Payment.order_id.is_(None),
            Payment.status == "awaiting_payment",
            Payment.payment_intent_id.is_not(None),
        )
    )
    payment_id = request.args.get("payment_id", type=int)
    if payment_id is not None:
        payment_statement = payment_statement.where(
            Payment.payment_id == payment_id
        )
    else:
        payment_statement = payment_statement.order_by(
            Payment.created_at.desc(),
            Payment.payment_id.desc(),
        )
    payment = db.session.scalar(payment_statement)
    if payment is None:
        abort(404)
    configuration = _paymongo_configuration()
    if configuration is None or not payment.provider_client_key:
        flash("Online checkout is not ready. Your cart is still available.", "warning")
        return redirect(
            url_for("main.customer_cart_payment", cart_id=cart_id)
        )
    return _render_paymongo_checkout(
        payment,
        configuration,
        cart_checkout=True,
    )


@main_bp.get("/customer/cart/<int:cart_id>/paymongo/status")
@limiter.limit("30 per minute")
def customer_cart_paymongo_payment_status(cart_id):
    access_response = _customer_portal_access_response("payment status")
    if access_response:
        return access_response
    payment_statement = db.select(Payment).where(
        Payment.customer_cart_id == cart_id,
        Payment.customer_id == current_user.id,
    )
    payment_id = request.args.get("payment_id", type=int)
    if payment_id is not None:
        payment_statement = payment_statement.where(
            Payment.payment_id == payment_id
        )
    else:
        payment_statement = payment_statement.order_by(
            Payment.created_at.desc(),
            Payment.payment_id.desc(),
        )
    payment = db.session.scalar(payment_statement.with_for_update())
    if payment is None:
        abort(404)
    if payment.status != "paid":
        try:
            _reconcile_paymongo_payment(payment)
        except PayMongoError as exc:
            current_app.logger.warning(
                "PayMongo payment status could not be reconciled | payment_id=%s error=%s",
                payment.payment_id,
                exc,
            )
            response = make_response(
                jsonify(
                    {
                        "status": payment.status,
                        "error": "Payment confirmation is temporarily unavailable.",
                    }
                ),
                503,
            )
            response.headers["Cache-Control"] = "no-store"
            return response
    response = make_response(jsonify({"status": payment.status}), 200)
    response.headers["Cache-Control"] = "no-store"
    return response


@main_bp.post("/customer/cart/<int:cart_id>/paymongo/method")
@limiter.limit("30 per minute")
def customer_cart_paymongo_set_method(cart_id):
    access_response = _customer_portal_access_response("payment")
    if access_response:
        return access_response
    payment_statement = (
        db.select(Payment)
        .where(
            Payment.customer_cart_id == cart_id,
            Payment.customer_id == current_user.id,
            Payment.order_id.is_(None),
            Payment.status == "awaiting_payment",
            Payment.payment_intent_id.is_not(None),
        )
    )
    payment_id = request.args.get("payment_id", type=int)
    if payment_id is not None:
        payment_statement = payment_statement.where(
            Payment.payment_id == payment_id
        )
    else:
        payment_statement = payment_statement.order_by(
            Payment.created_at.desc(),
            Payment.payment_id.desc(),
        )
    payment = db.session.scalar(payment_statement.with_for_update())
    if payment is None:
        abort(404)
    configuration = _paymongo_configuration()
    if configuration is None:
        abort(503)
    method_type = request.form.get("payment_method_type", "").strip()
    if method_type not in configuration["payment_method_types"]:
        abort(400)
    payment.paymongo_method_type = method_type
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "PayMongo cart payment method could not be saved | cart_id=%s",
            cart_id,
        )
        raise
    return "", 204


@main_bp.get("/customer/cart/<int:cart_id>/paymongo/return")
def customer_cart_paymongo_return(cart_id):
    access_response = _customer_portal_access_response("your payment")
    if access_response:
        return access_response
    payment_statement = db.select(Payment).where(
        Payment.customer_cart_id == cart_id,
        Payment.customer_id == current_user.id,
    )
    payment_id = request.args.get("payment_id", type=int)
    if payment_id is not None:
        payment_statement = payment_statement.where(
            Payment.payment_id == payment_id
        )
    else:
        payment_statement = payment_statement.order_by(
            Payment.created_at.desc(),
            Payment.payment_id.desc(),
        )
    payment = db.session.scalar(payment_statement)
    if payment is None:
        abort(404)
    if payment.status == "paid" and payment.order_id:
        flash(
            "PayMongo confirmed your payment. Your order is with the store.",
            "success",
        )
        return redirect(
            url_for("main.customer_order_detail", order_id=payment.order_id)
        )
    flash(
        "Your cart remains available while we wait for PayMongo to confirm payment.",
        "info",
    )
    if payment.order_id:
        return redirect(
            url_for(
                "main.customer_order_detail",
                order_id=payment.order_id,
            )
        )
    return redirect(
        url_for(
            "main.customer_cart_paymongo_checkout_page",
            cart_id=cart_id,
            payment_id=payment.payment_id,
        )
    )


@main_bp.get("/customer/orders/<string:order_id>/paymongo/status")
@limiter.limit("30 per minute")
def customer_paymongo_payment_status(order_id):
    access_response = _customer_portal_access_response("payment status")
    if access_response:
        return access_response
    payment = db.session.scalar(
        db.select(Payment)
        .join(Order, Payment.order_id == Order.order_id)
        .where(
            Order.order_id == order_id,
            Order.customer_id == current_user.id,
            Order.payment_method == "paymongo",
            Payment.customer_id == current_user.id,
        )
        .with_for_update()
    )
    if payment is None:
        abort(404)
    if payment.status != "paid":
        try:
            _reconcile_paymongo_payment(payment)
        except PayMongoError as exc:
            current_app.logger.warning(
                "PayMongo payment status could not be reconciled | payment_id=%s error=%s",
                payment.payment_id,
                exc,
            )
            response = make_response(
                jsonify(
                    {
                        "status": payment.status,
                        "error": "Payment confirmation is temporarily unavailable.",
                    }
                ),
                503,
            )
            response.headers["Cache-Control"] = "no-store"
            return response
    response = make_response(jsonify({"status": payment.status}), 200)
    response.headers["Cache-Control"] = "no-store"
    return response


@main_bp.post("/customer/orders/<string:order_id>/paymongo/method")
@limiter.limit("30 per minute")
def customer_paymongo_set_method(order_id):
    access_response = _customer_portal_access_response("payment")
    if access_response:
        return access_response
    order = db.session.scalar(
        db.select(Order).where(
            Order.order_id == order_id,
            Order.customer_id == current_user.id,
            Order.payment_method == "paymongo",
            Order.order_status != "cancelled",
        )
    )
    payment = db.session.scalar(
        db.select(Payment)
        .where(
            Payment.order_id == order_id,
            Payment.customer_id == current_user.id,
        )
        .with_for_update()
    )
    if (
        order is None
        or payment is None
        or payment.status != "awaiting_payment"
        or not payment.payment_intent_id
    ):
        abort(404)
    configuration = _paymongo_configuration()
    if configuration is None:
        abort(503)
    method_type = request.form.get("payment_method_type", "").strip()
    if method_type not in configuration["payment_method_types"]:
        abort(400)
    payment.paymongo_method_type = method_type
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "PayMongo payment method could not be saved | order_id=%s",
            order_id,
        )
        raise
    return "", 204


@main_bp.get("/customer/orders/<string:order_id>/payment-return")
def customer_paymongo_return(order_id):
    access_response = _customer_portal_access_response("your payment")
    if access_response:
        return access_response
    order = db.session.scalar(
        db.select(Order).where(
            Order.order_id == order_id,
            Order.customer_id == current_user.id,
            Order.payment_method == "paymongo",
        )
    )
    if order is None:
        abort(404)
    if order.payment_status == "paid":
        flash("PayMongo confirmed your payment. Your order is with the store.", "success")
    else:
        flash(
            "Your payment is awaiting PayMongo confirmation. This page will show the updated status after the verified payment notification arrives.",
            "info",
        )
    return redirect(url_for("main.customer_order_detail", order_id=order_id))


def _create_order_from_paid_cart_payment(payment):
    snapshot = payment.checkout_snapshot
    required_keys = {
        "order_id",
        "cart_id",
        "customer_id",
        "owner_id",
        "customer_name",
        "customer_contact_number",
        "customer_email",
        "fulfillment_method",
        "recipient_name",
        "contact_number",
        "delivery_address",
        "delivery_city_municipality",
        "delivery_instructions",
        "delivery_date",
        "time_slot",
        "delivery_fee",
        "amount",
        "items",
    }
    if (
        not isinstance(snapshot, dict)
        or not required_keys.issubset(snapshot)
        or not isinstance(snapshot["items"], list)
        or not snapshot["items"]
        or snapshot["fulfillment_method"] not in {"delivery", "pickup"}
        or any(
            not isinstance(item, dict)
            or not {
                "cart_item_id",
                "product_id",
                "product_name",
                "specification",
                "quantity",
                "unit",
                "unit_price",
                "line_total",
            }.issubset(item)
            for item in snapshot["items"]
        )
    ):
        current_app.logger.error(
            "Paid PayMongo cart payment has an invalid snapshot | payment_id=%s",
            payment.payment_id,
        )
        return None

    try:
        amount = Decimal(snapshot["amount"])
        delivery_fee = Decimal(snapshot["delivery_fee"])
        if (snapshot.get("delivery_latitude") is None) != (
            snapshot.get("delivery_longitude") is None
        ):
            raise ValueError("Incomplete delivery coordinates in checkout snapshot.")
        delivery_latitude = (
            _customer_store_coordinate(
                snapshot["delivery_latitude"],
                -90,
                90,
            )
            if snapshot.get("delivery_latitude") is not None
            else None
        )
        delivery_longitude = (
            _customer_store_coordinate(
                snapshot["delivery_longitude"],
                -180,
                180,
            )
            if snapshot.get("delivery_longitude") is not None
            else None
        )
        delivery_date = (
            date.fromisoformat(snapshot["delivery_date"])
            if snapshot["delivery_date"]
            else None
        )
        order_items = [
            {
                **item,
                "unit_price": Decimal(item["unit_price"]),
                "line_total": Decimal(item["line_total"]),
                "quantity": int(item["quantity"]),
            }
            for item in snapshot["items"]
            if isinstance(item, dict)
        ]
    except (ArithmeticError, KeyError, TypeError, ValueError):
        current_app.logger.exception(
            "Paid PayMongo cart snapshot could not be decoded | payment_id=%s",
            payment.payment_id,
        )
        return None
    if (
        amount != Decimal(payment.amount)
        or amount <= 0
        or delivery_fee < 0
        or len(order_items) != len(snapshot["items"])
        or any(item["quantity"] <= 0 for item in order_items)
        or not isinstance(snapshot["order_id"], str)
        or not snapshot["order_id"].startswith("BC-")
    ):
        current_app.logger.error(
            "Paid PayMongo cart snapshot failed validation | payment_id=%s",
            payment.payment_id,
        )
        return None

    order = Order(
        order_id=snapshot["order_id"],
        owner_id=payment.owner_id,
        customer_id=payment.customer_id,
        created_by_id=payment.customer_id,
        customer_name=snapshot["customer_name"][:150],
        customer_contact_number=snapshot["customer_contact_number"],
        customer_email=snapshot["customer_email"],
        order_source="online",
        amount=amount,
        payment_method="paymongo",
        payment_status="paid",
        fulfillment_method=snapshot["fulfillment_method"],
        order_status="paid",
    )
    product_ids = {
        item["product_id"]
        for item in order_items
        if isinstance(item.get("product_id"), int)
    }
    products = db.session.scalars(
        db.select(Product)
        .where(Product.product_id.in_(product_ids))
        .with_for_update()
    ).all()
    products_by_id = {product.product_id: product for product in products}
    quantities_by_product = {}
    for item in order_items:
        product_id = item.get("product_id")
        product = products_by_id.get(product_id)
        order.items.append(
            OrderItem(
                product_id=(
                    product_id
                    if product is not None and product.owner_id == payment.owner_id
                    else None
                ),
                product_name=item["product_name"][:150],
                specification=(item.get("specification") or "")[:150] or None,
                quantity=item["quantity"],
                unit=(item.get("unit") or "unit")[:50],
                unit_price=item["unit_price"],
                line_total=item["line_total"],
            )
        )
        if product is not None and product.owner_id == payment.owner_id:
            item["order_product_id"] = product_id
            quantities_by_product[product_id] = (
                quantities_by_product.get(product_id, 0) + item["quantity"]
            )
        else:
            item["order_product_id"] = None
    db.session.add(order)
    db.session.flush()
    record_order_activity(
        order,
        "status",
        to_status="paid",
        note="Payment confirmed by PayMongo.",
    )
    record_order_activity(
        order,
        "payment",
        from_status="awaiting_payment",
        to_status="paid",
        note="Payment verified by PayMongo.",
    )

    if snapshot["fulfillment_method"] == "delivery":
        db.session.add(
            Delivery(
                owner_id=payment.owner_id,
                order_id=order.order_id,
                customer_name=order.customer_name,
                contact_number=snapshot["contact_number"],
                delivery_address=(
                    f"{snapshot['delivery_address']}, "
                    f"{snapshot['delivery_city_municipality']}"
                ),
                delivery_latitude=delivery_latitude,
                delivery_longitude=delivery_longitude,
                delivery_instructions=snapshot["delivery_instructions"],
                delivery_date=delivery_date,
                time_slot=snapshot["time_slot"],
                delivery_fee=delivery_fee,
                total_amount=amount,
                status="scheduled",
                items=[
                    DeliveryItem(
                        product_id=item["order_product_id"],
                        item_name=item["product_name"][:150],
                        quantity=item["quantity"],
                        unit=(item.get("unit") or "unit")[:50],
                        line_total=item["line_total"],
                    )
                    for item in order_items
                ],
            )
        )

    for product_id, quantity in quantities_by_product.items():
        product = products_by_id[product_id]
        if product.stock_quantity < quantity:
            current_app.logger.error(
                "Paid PayMongo order exceeds available stock | order_id=%s product_id=%s",
                order.order_id,
                product_id,
            )
            continue
        product.stock_quantity -= quantity
        db.session.add(
            StockMovement(
                product_id=product_id,
                quantity_change=-quantity,
                movement_reason="Paid customer online order",
                reference_notes=order.order_id,
            )
        )

    cart = db.session.scalar(
        db.select(CustomerCart)
        .options(selectinload(CustomerCart.items))
        .where(
            CustomerCart.cart_id == snapshot["cart_id"],
            CustomerCart.customer_id == payment.customer_id,
            CustomerCart.status == "active",
        )
        .with_for_update()
    )
    if cart is not None:
        for saved_item in snapshot["items"]:
            cart_item = next(
                (
                    item
                    for item in cart.items
                    if item.cart_item_id == saved_item["cart_item_id"]
                ),
                None,
            )
            if (
                cart_item is None
                or cart_item.product_id != saved_item["product_id"]
                or Decimal(cart_item.unit_price)
                != Decimal(saved_item["unit_price"])
                or cart_item.quantity < saved_item["quantity"]
            ):
                continue
            remaining_quantity = cart_item.quantity - saved_item["quantity"]
            if remaining_quantity:
                cart_item.quantity = remaining_quantity
                cart_item.line_total = (
                    Decimal(cart_item.unit_price) * remaining_quantity
                ).quantize(Decimal("0.01"))
            else:
                cart.items.remove(cart_item)
                db.session.delete(cart_item)
        db.session.flush()
        if not cart.items:
            cart.status = "submitted"
        cart.updated_at = datetime.now(UTC)

    payment.order_id = order.order_id
    return order


def _finalize_verified_paymongo_payment(
    payment,
    provider_payment_id,
    collection_method,
):
    order = (
        db.session.scalar(
            db.select(Order)
            .where(Order.order_id == payment.order_id)
            .with_for_update()
        )
        if payment.order_id
        else None
    )
    if order is None and not isinstance(payment.checkout_snapshot, dict):
        current_app.logger.error(
            "Verified PayMongo payment has no associated order or cart snapshot | payment_id=%s",
            payment.payment_id,
        )
        raise PayMongoError("The payment record is incomplete.")
    if payment.status not in {"awaiting_payment", "failed"}:
        raise PayMongoError("This payment cannot be finalized in its current state.")
    if order and order.order_status in {"cancelled", "refunded"}:
        raise PayMongoError("A cancelled or refunded order cannot be paid.")

    if order is None:
        order = _create_order_from_paid_cart_payment(payment)
        if order is None:
            db.session.rollback()
            raise PayMongoError("The paid checkout could not be finalized.")
    else:
        previous_status = order.order_status
        if previous_status == "to_process":
            order.order_status = "paid"
            record_order_activity(
                order,
                "status",
                from_status=previous_status,
                to_status="paid",
                note="Payment confirmed by PayMongo.",
            )
    previous_payment_status = order.payment_status
    payment.status = "paid"
    payment.paid_at = datetime.now(UTC)
    payment.provider_payment_id = provider_payment_id
    payment.payment_reference = provider_payment_id[:150]
    payment.collection_method = collection_method[:30]
    order.payment_status = "paid"
    if previous_payment_status != "paid":
        record_order_activity(
            order,
            "payment",
            from_status=previous_payment_status,
            to_status="paid",
            note="Payment verified by PayMongo.",
        )
    payment.checkout_snapshot = None
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "PayMongo payment confirmation could not be saved | order_id=%s",
            order.order_id,
        )
        raise
    send_order_receipt(order, payment)
    notify_paid_order(order)


def _reconcile_paymongo_payment(payment):
    configuration = _paymongo_configuration()
    if configuration is None:
        raise PayMongoError("PayMongo is not configured.")
    if not payment.payment_intent_id or not isinstance(
        payment.provider_livemode,
        bool,
    ):
        raise PayMongoError("The payment record is missing provider details.")
    intent_id = payment.payment_intent_id
    intent = retrieve_payment_intent(
        configuration["secret_key"],
        intent_id,
        timeout=configuration["timeout"],
    )
    if intent.get("status") != "succeeded":
        return
    expected_livemode = payment.provider_livemode
    amount = payment.amount
    if payment.order_id:
        order = db.session.get(Order, payment.order_id)
        if order is None:
            raise PayMongoError("The payment order could not be found.")
        amount = order.amount
    expected_amount = int(
        (Decimal(amount) * 100).quantize(
            Decimal(1),
            rounding=ROUND_HALF_UP,
        )
    )
    if (
        intent.get("id") != intent_id
        or intent.get("livemode") is not expected_livemode
        or intent.get("amount") != expected_amount
        or str(intent.get("currency", "")).upper() != "PHP"
    ):
        current_app.logger.error(
            "PayMongo Payment Intent details did not match the payment record | payment_id=%s",
            payment.payment_id,
        )
        raise PayMongoError("The PayMongo payment details did not match the order.")

    payments = intent.get("payments")
    paid_payments = [
        item
        for item in payments
        if isinstance(item, dict)
        and isinstance(item.get("attributes"), dict)
        and item["attributes"].get("status") == "paid"
    ] if isinstance(payments, list) else []
    if len(paid_payments) != 1:
        raise PayMongoError("PayMongo has not confirmed a single paid transaction.")
    paid_payment = paid_payments[0]
    paid_attributes = paid_payment["attributes"]
    provider_payment_id = paid_payment.get("id")
    try:
        paid_amount = int(paid_attributes["amount"])
    except (KeyError, TypeError, ValueError) as exc:
        raise PayMongoError("PayMongo returned invalid payment details.") from exc
    if (
        not isinstance(provider_payment_id, str)
        or not provider_payment_id
        or paid_amount != expected_amount
        or str(paid_attributes.get("currency", "")).upper() != "PHP"
        or paid_attributes.get("livemode") is not expected_livemode
    ):
        raise PayMongoError("The PayMongo transaction did not match the order.")
    source = paid_attributes.get("source")
    source_type = (
        source.get("type")
        if isinstance(source, dict) and isinstance(source.get("type"), str)
        else None
    )
    collection_method = payment.paymongo_method_type or source_type or "paymongo"
    _finalize_verified_paymongo_payment(
        payment,
        provider_payment_id,
        collection_method,
    )


def _process_paymongo_payment_event(event, *, expected_livemode):
    payment_object = event.get("data")
    attributes = (
        payment_object.get("attributes")
        if isinstance(payment_object, dict)
        else None
    )
    if not isinstance(attributes, dict):
        abort(400)
    event_livemode = event.get("livemode", attributes.get("livemode"))
    if event_livemode is not expected_livemode:
        abort(400)
    if event.get("type") == "payment.failed":
        return {"received": True}, 200
    if event.get("type") != "payment.paid":
        return {"received": True}, 200

    intent_id = attributes.get("payment_intent_id")
    provider_payment_id = payment_object.get("id")
    try:
        event_amount = int(attributes["amount"])
    except (KeyError, TypeError, ValueError):
        abort(400)
    if (
        not isinstance(intent_id, str)
        or not isinstance(provider_payment_id, str)
        or not provider_payment_id
        or str(attributes.get("currency", "")).upper() != "PHP"
        or attributes.get("status") != "paid"
    ):
        abort(400)

    payment = db.session.scalar(
        db.select(Payment)
        .where(Payment.payment_intent_id == intent_id)
        .with_for_update()
    )
    if payment is None:
        current_app.logger.error(
            "PayMongo payment event references an unknown Payment Intent | intent_id=%s",
            intent_id,
        )
        return {"received": True}, 200
    order = (
        db.session.scalar(
            db.select(Order)
            .where(Order.order_id == payment.order_id)
            .with_for_update()
        )
        if payment.order_id
        else None
    )
    if order is None and not isinstance(payment.checkout_snapshot, dict):
        current_app.logger.error(
            "PayMongo payment event has no associated order or cart snapshot | intent_id=%s",
            intent_id,
        )
        return {"error": "Payment record is incomplete."}, 503
    if payment.provider_livemode is not expected_livemode:
        current_app.logger.error(
            "PayMongo payment event mode did not match the stored payment | intent_id=%s",
            intent_id,
        )
        abort(400)
    expected_amount = int(
        Decimal(order.amount if order is not None else payment.amount)
        * 100
    )
    if event_amount != expected_amount:
        current_app.logger.error(
            "PayMongo payment event amount did not match the record | payment_id=%s",
            payment.payment_id,
        )
        abort(400)

    configuration = _paymongo_configuration()
    if configuration is None:
        return {"error": "PayMongo is not configured."}, 503
    try:
        intent = retrieve_payment_intent(
            configuration["secret_key"],
            intent_id,
            timeout=configuration["timeout"],
        )
    except PayMongoError as exc:
        current_app.logger.warning(
            "PayMongo Payment Intent verification failed | intent_id=%s error=%s",
            intent_id,
            exc,
        )
        return {"error": "Payment verification is temporarily unavailable."}, 503
    if (
        intent.get("status") != "succeeded"
        or intent.get("livemode") is not expected_livemode
        or intent.get("amount") != expected_amount
        or str(intent.get("currency", "")).upper() != "PHP"
    ):
        current_app.logger.error(
            "PayMongo Payment Intent state did not match paid event | intent_id=%s",
            intent_id,
        )
        abort(400)
    if payment.status == "paid":
        if (
            payment.provider_payment_id != provider_payment_id
            or order is None
        ):
            current_app.logger.critical(
                "A paid PayMongo payment has inconsistent order or provider state | payment_id=%s",
                payment.payment_id,
            )
            return {"error": "Payment order finalization is incomplete."}, 503
        return {"received": True}, 200
    if payment.status not in {"awaiting_payment", "failed"}:
        abort(409)
    source = attributes.get("source")
    source_type = (
        source.get("type")
        if isinstance(source, dict) and isinstance(source.get("type"), str)
        else None
    )
    collection_method = payment.paymongo_method_type or source_type or "paymongo"
    try:
        _finalize_verified_paymongo_payment(
            payment,
            provider_payment_id,
            collection_method,
        )
    except PayMongoError:
        return {"error": "The paid checkout could not be finalized."}, 503
    return {"received": True}, 200


def _process_paymongo_webhook(raw_body, signature_header, *, expected_livemode):
    secret_name = (
        "PAYMONGO_LIVE_WEBHOOK_SECRET"
        if expected_livemode
        else "PAYMONGO_TEST_WEBHOOK_SECRET"
    )
    webhook_secret = current_app.config.get(secret_name, "")
    if not webhook_secret:
        abort(503)
    if len(raw_body) > 262_144:
        abort(413)

    signature_parts = {}
    for part in (signature_header or "").split(","):
        key, separator, value = part.strip().partition("=")
        if separator:
            signature_parts[key] = value
    timestamp = signature_parts.get("t", "")
    signature = signature_parts.get("li" if expected_livemode else "te", "")
    try:
        timestamp_seconds = int(timestamp)
    except ValueError:
        abort(400)
    if abs(int(time.time()) - timestamp_seconds) > 300:
        abort(400)
    signed_payload = timestamp.encode("ascii") + b"." + raw_body
    expected_signature = hmac.new(
        webhook_secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()
    if not signature or not hmac.compare_digest(signature, expected_signature):
        abort(400)

    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        abort(400)
    event = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(event, dict):
        abort(400)
    if event.get("type") == "refund.updated":
        return _process_paymongo_refund_event(
            event,
            expected_livemode=expected_livemode,
        )
    if event.get("type") in {"payment.paid", "payment.failed"}:
        return _process_paymongo_payment_event(
            event,
            expected_livemode=expected_livemode,
        )
    if event.get("type") != "checkout_session.payment.paid":
        return {"received": True}, 200


    session = event.get("data")
    attributes = session.get("attributes") if isinstance(session, dict) else None
    if not isinstance(attributes, dict):
        abort(400)
    event_livemode = event.get("livemode", attributes.get("livemode"))
    if event_livemode is not expected_livemode:
        abort(400)
    session_id = session.get("id")
    order_id = attributes.get("reference_number")
    if not isinstance(session_id, str) or not isinstance(order_id, str):
        abort(400)

    payments = attributes.get("payments")
    if not isinstance(payments, list):
        abort(400)
    paid_payments = [
        item
        for item in payments
        if isinstance(item, dict)
        and isinstance(item.get("attributes"), dict)
        and item["attributes"].get("status") == "paid"
    ]
    if len(paid_payments) != 1:
        abort(400)
    paid_payment = paid_payments[0]
    paid_attributes = paid_payment["attributes"]
    try:
        paid_amount = int(paid_attributes["amount"])
    except (KeyError, TypeError, ValueError):
        abort(400)
    currency = paid_attributes.get("currency")
    if not isinstance(currency, str) or currency.upper() != "PHP":
        abort(400)

    order = db.session.scalar(
        db.select(Order)
        .where(Order.order_id == order_id)
        .with_for_update()
    )
    if order is None:
        current_app.logger.error(
            "PayMongo webhook references an unknown order | session_id=%s order_id=%s",
            session_id,
            order_id,
        )
        return {"received": True}, 200
    payment = db.session.scalar(
        db.select(Payment)
        .where(
            Payment.checkout_session_id == session_id,
            Payment.order_id == order_id,
            Payment.owner_id == order.owner_id,
        )
        .with_for_update()
    )
    if payment is None:
        current_app.logger.error(
            "PayMongo webhook references an unknown Checkout Session | session_id=%s order_id=%s",
            session_id,
            order_id,
        )
        return {"received": True}, 200
    if (
        order.payment_method != "paymongo"
        or payment.provider_livemode is not expected_livemode
        or paid_amount != int(Decimal(order.amount) * 100)
    ):
        current_app.logger.error(
            "PayMongo webhook data did not match the stored order | session_id=%s order_id=%s",
            session_id,
            order_id,
        )
        abort(400)

    provider_payment_id = paid_payment.get("id")
    if not isinstance(provider_payment_id, str) or not provider_payment_id:
        abort(400)
    if payment.status == "paid":
        if payment.provider_payment_id != provider_payment_id:
            current_app.logger.critical(
                "A second PayMongo payment was reported for one order | order_id=%s",
                order_id,
            )
        return {"received": True}, 200
    if payment.status != "awaiting_payment":
        abort(409)

    source = paid_attributes.get("source")
    collection_method = (
        source.get("type")
        if isinstance(source, dict) and isinstance(source.get("type"), str)
        else "paymongo"
    )
    try:
        _finalize_verified_paymongo_payment(
            payment,
            provider_payment_id,
            collection_method,
        )
    except PayMongoError:
        current_app.logger.exception(
            "PayMongo Checkout Session could not be finalized | order_id=%s",
            order_id,
        )
        return {"error": "The paid checkout could not be finalized."}, 503
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "PayMongo payment confirmation could not be saved | order_id=%s",
            order_id,
        )
        raise
    return {"received": True}, 200


def _process_paymongo_refund_event(event, *, expected_livemode):
    refund_data = event.get("data")
    attributes = (
        refund_data.get("attributes") if isinstance(refund_data, dict) else None
    )
    refund_id = refund_data.get("id") if isinstance(refund_data, dict) else None
    event_livemode = event.get(
        "livemode",
        attributes.get("livemode") if isinstance(attributes, dict) else None,
    )
    if (
        not isinstance(refund_id, str)
        or not isinstance(attributes, dict)
        or not isinstance(attributes.get("payment_id"), str)
        or event_livemode is not expected_livemode
    ):
        abort(400)

    payment = db.session.scalar(
        db.select(Payment)
        .where(
            Payment.provider_refund_id == refund_id,
            Payment.provider_payment_id == attributes["payment_id"],
        )
        .with_for_update()
    )
    if payment is None:
        current_app.logger.warning(
            "PayMongo refund event has no matching refund request | refund_id=%s",
            refund_id,
        )
        return {"received": True}, 200
    if payment.provider_livemode is not expected_livemode:
        abort(400)

    configuration = _paymongo_configuration()
    if configuration is None:
        return {"error": "PayMongo is not configured."}, 503
    try:
        refund = retrieve_refund(
            configuration["secret_key"],
            refund_id,
            timeout=configuration["timeout"],
        )
    except PayMongoError as exc:
        current_app.logger.warning(
            "PayMongo refund verification failed | refund_id=%s error=%s",
            refund_id,
            exc,
        )
        return {"error": "Refund verification is temporarily unavailable."}, 503
    if (
        refund.get("id") != refund_id
        or refund.get("payment_id") != payment.provider_payment_id
        or refund.get("livemode") is not expected_livemode
        or refund.get("currency", "PHP").upper() != "PHP"
    ):
        current_app.logger.error(
            "PayMongo refund state did not match the stored payment | refund_id=%s",
            refund_id,
        )
        abort(400)

    order = db.session.scalar(
        db.select(Order)
        .where(Order.order_id == payment.order_id)
        .with_for_update()
    )
    payment.order = order
    try:
        changed = apply_verified_paymongo_refund(payment, refund)
        db.session.commit()
    except ValueError:
        db.session.rollback()
        current_app.logger.exception(
            "Verified PayMongo refund did not match order state | refund_id=%s",
            refund_id,
        )
        abort(409)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "PayMongo refund update could not be saved | refund_id=%s",
            refund_id,
        )
        return {"error": "The refund update could not be saved."}, 503
    if changed and refund["status"] == "succeeded":
        notify_customer_order_status(order)
    return {"received": True}, 200


@main_bp.post("/webhooks/paymongo/test")
@csrf.exempt
def paymongo_test_webhook():
    return _process_paymongo_webhook(
        request.get_data(cache=False),
        request.headers.get("Paymongo-Signature", ""),
        expected_livemode=False,
    )


@main_bp.post("/webhooks/paymongo/live")
@csrf.exempt
def paymongo_live_webhook():
    return _process_paymongo_webhook(
        request.get_data(cache=False),
        request.headers.get("Paymongo-Signature", ""),
        expected_livemode=True,
    )


def _customer_commerce_page(total_count):
    page_count = max(
        1,
        (total_count + CUSTOMER_COMMERCE_PAGE_SIZE - 1)
        // CUSTOMER_COMMERCE_PAGE_SIZE,
    )
    page = min(
        max(1, request.args.get("page", 1, type=int) or 1),
        page_count,
    )
    return page, page_count


@main_bp.get("/customer/orders")
def customer_orders():
    access_response = _customer_portal_access_response("your orders")
    if access_response:
        return access_response
    order_filters = (Order.customer_id == current_user.id,)
    total_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(*order_filters)
    ) or 0
    page, page_count = _customer_commerce_page(total_count)
    orders = db.session.scalars(
        db.select(Order)
        .options(joinedload(Order.owner), selectinload(Order.items))
        .where(*order_filters)
        .order_by(Order.created_at.desc(), Order.order_id.desc())
        .limit(CUSTOMER_COMMERCE_PAGE_SIZE)
        .offset((page - 1) * CUSTOMER_COMMERCE_PAGE_SIZE)
    ).all()
    requested_order_id = request.args.get("order_id", "").strip()[:20]
    selected_order = next(
        (order for order in orders if order.order_id == requested_order_id),
        orders[0] if orders else None,
    )
    delivery = None
    payment = None
    if selected_order:
        delivery = db.session.scalar(
            db.select(Delivery).where(
                Delivery.order_id == selected_order.order_id,
                Delivery.owner_id == selected_order.owner_id,
            )
        )
        payment = db.session.scalar(
            db.select(Payment).where(
                Payment.order_id == selected_order.order_id,
                Payment.customer_id == current_user.id,
            )
        )
    return render_template(
        "customer/orders.html",
        orders=orders,
        selected_order=selected_order,
        delivery=delivery,
        payment=payment,
        page=page,
        page_count=page_count,
        total_count=total_count,
        customer_commerce_page_size=CUSTOMER_COMMERCE_PAGE_SIZE,
    )


@main_bp.get("/customer/orders/<string:order_id>")
def customer_order_detail(order_id):
    access_response = _customer_portal_access_response("your order")
    if access_response:
        return access_response
    order = db.session.scalar(
        db.select(Order)
        .options(
            joinedload(Order.owner),
            selectinload(Order.items),
            selectinload(Order.activities).selectinload(OrderActivity.actor),
        )
        .where(
            Order.order_id == order_id,
            Order.customer_id == current_user.id,
        )
    )
    if order is None:
        abort(404)
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(selectinload(Delivery.items), joinedload(Delivery.driver))
        .where(
            Delivery.order_id == order.order_id,
            Delivery.owner_id == order.owner_id,
        )
        .order_by(Delivery.created_at.desc(), Delivery.delivery_id.desc())
        .limit(1)
    )
    payment = db.session.scalar(
        db.select(Payment)
        .where(
            Payment.order_id == order.order_id,
            Payment.customer_id == current_user.id,
        )
        .order_by(Payment.created_at.desc(), Payment.payment_id.desc())
        .limit(1)
    )
    cod_collection = db.session.scalar(
        db.select(CODCollection)
        .where(
            CODCollection.order_id == order.order_id,
            CODCollection.owner_id == order.owner_id,
        )
        .order_by(CODCollection.created_at.desc(), CODCollection.collection_id.desc())
        .limit(1)
    )
    disputes = db.session.scalars(
        db.select(OrderDispute)
        .options(selectinload(OrderDispute.evidence))
        .where(
            OrderDispute.order_id == order.order_id,
            OrderDispute.customer_id == current_user.id,
        )
        .order_by(OrderDispute.created_at.desc(), OrderDispute.dispute_id.desc())
    ).all()
    return render_template(
        "customer/order_detail.html",
        order=order,
        delivery=delivery,
        payment=payment,
        cod_collection=cod_collection,
        disputes=disputes,
        has_open_dispute=any(
            dispute.status in {"open", "escalated"} for dispute in disputes
        ),
        customer_activities=[
            activity
            for activity in order.activities
            if activity.event_type in {"status", "payment", "refund"}
        ],
    )


@main_bp.post("/customer/orders/<string:order_id>/confirm-receipt")
def customer_confirm_order_receipt(order_id):
    access_response = _customer_portal_access_response("your order")
    if access_response:
        return access_response

    order = db.session.scalar(
        db.select(Order)
        .where(
            Order.order_id == order_id,
            Order.customer_id == current_user.id,
        )
        .with_for_update()
    )
    if order is None:
        abort(404)
    delivery = db.session.scalar(
        db.select(Delivery)
        .where(
            Delivery.order_id == order.order_id,
            Delivery.owner_id == order.owner_id,
        )
        .order_by(Delivery.created_at.desc(), Delivery.delivery_id.desc())
        .limit(1)
        .with_for_update()
    )
    if (
        order.order_status != "delivered"
        or delivery is None
        or delivery.status != "delivered"
        or not delivery.receiver_name
        or not delivery.proof_of_delivery_key
        or not delivery.items
        or any(
            item.delivered_quantity is None
            or item.delivered_quantity < 0
            or item.delivered_quantity > item.quantity
            for item in delivery.items
        )
    ):
        abort(400)

    if delivery.customer_confirmed_at is not None:
        flash("You have already confirmed receipt of this delivery.", "info")
        return redirect(url_for("main.customer_order_detail", order_id=order_id))

    delivery.customer_confirmed_at = datetime.now(UTC)
    order.updated_at = datetime.now(UTC)
    record_order_activity(
        order,
        "note",
        actor_id=current_user.id,
        note="Customer confirmed delivery receipt.",
    )
    completed = complete_order_if_ready(
        order,
        delivery,
        actor_id=current_user.id,
    )
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Customer delivery confirmation failed | order_id=%s customer_id=%s",
            order_id,
            current_user.id,
        )
        raise
    if completed:
        notify_customer_order_status(order)
    flash(
        "Receipt confirmed. Your order is complete."
        if completed
        else "Receipt confirmed. The store will finish payment verification if needed.",
        "success",
    )
    return redirect(url_for("main.customer_order_detail", order_id=order_id))


@main_bp.post("/customer/orders/<string:order_id>/disputes")
def customer_create_order_dispute(order_id):
    access_response = _customer_portal_access_response("your order")
    if access_response:
        return access_response

    issue_types = {
        "missing_items",
        "damaged_items",
        "wrong_items",
        "delivery_issue",
        "payment_issue",
        "other",
    }
    issue_type = request.form.get("issue_type", "").strip()
    description = request.form.get("description", "").strip()
    uploads = [
        upload
        for upload in request.files.getlist("evidence")
        if upload and upload.filename
    ]
    if issue_type not in issue_types or not description or len(description) > 3000:
        flash("Choose an issue type and add a description of up to 3,000 characters.", "warning")
        return redirect(url_for("main.customer_order_detail", order_id=order_id))
    if len(uploads) > 4:
        flash("Attach no more than four evidence images.", "warning")
        return redirect(url_for("main.customer_order_detail", order_id=order_id))

    order = db.session.scalar(
        db.select(Order)
        .where(
            Order.order_id == order_id,
            Order.customer_id == current_user.id,
        )
        .with_for_update()
    )
    if order is None:
        abort(404)
    if order.order_status not in {"delivered", "completed"}:
        abort(400)
    active_dispute = db.session.scalar(
        db.select(OrderDispute.dispute_id).where(
            OrderDispute.order_id == order.order_id,
            OrderDispute.customer_id == current_user.id,
            OrderDispute.status.in_(("open", "escalated")),
        )
    )
    if active_dispute:
        flash("There is already an open dispute for this order.", "warning")
        return redirect(url_for("main.customer_order_detail", order_id=order_id))

    saved_keys = []
    try:
        dispute = OrderDispute(
            owner_id=order.owner_id,
            order_id=order.order_id,
            customer_id=current_user.id,
            issue_type=issue_type,
            description=description,
            status="open",
        )
        db.session.add(dispute)
        db.session.flush()
        for upload in uploads:
            storage_key, content_type, file_size = save_private_order_image(upload)
            saved_keys.append(storage_key)
            dispute.evidence.append(
                OrderDisputeEvidence(
                    storage_key=storage_key,
                    content_type=content_type,
                    file_size=file_size,
                )
            )
        record_order_activity(
            order,
            "note",
            actor_id=current_user.id,
            note=f"Customer opened dispute #{dispute.dispute_id}: {issue_type}.",
        )
        order.updated_at = datetime.now(UTC)
        db.session.commit()
    except OrderEvidenceError as exc:
        db.session.rollback()
        for storage_key in saved_keys:
            delete_private_order_image(storage_key)
        flash(str(exc), "warning")
        return redirect(url_for("main.customer_order_detail", order_id=order_id))
    except SQLAlchemyError:
        db.session.rollback()
        for storage_key in saved_keys:
            delete_private_order_image(storage_key)
        current_app.logger.exception(
            "Customer order dispute could not be saved | order_id=%s customer_id=%s",
            order_id,
            current_user.id,
        )
        raise

    from app.services.order_workflow import notify_owner_order_dispute

    notify_owner_order_dispute(
        dispute,
        url_for("owner.order_view", order_id=order.order_id, _external=True),
    )
    flash("Your issue was sent to the store for review.", "success")
    return redirect(url_for("main.customer_order_detail", order_id=order_id))


@main_bp.get("/customer/orders/<string:order_id>/delivery-proof")
def customer_delivery_proof(order_id):
    access_response = _customer_portal_access_response("your order")
    if access_response:
        return access_response
    delivery = db.session.scalar(
        db.select(Delivery)
        .join(Order, Order.order_id == Delivery.order_id)
        .where(
            Order.order_id == order_id,
            Order.customer_id == current_user.id,
            Delivery.owner_id == Order.owner_id,
        )
        .order_by(Delivery.created_at.desc(), Delivery.delivery_id.desc())
        .limit(1)
    )
    if delivery is None or delivery.proof_of_delivery_key is None:
        abort(404)
    try:
        proof_path = private_order_image_path(delivery.proof_of_delivery_key)
    except FileNotFoundError:
        abort(404)
    response = send_file(proof_path, conditional=True, max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@main_bp.get(
    "/customer/orders/<string:order_id>/disputes/<int:dispute_id>/evidence/<int:evidence_id>"
)
def customer_order_dispute_evidence(order_id, dispute_id, evidence_id):
    access_response = _customer_portal_access_response("your order")
    if access_response:
        return access_response
    evidence = db.session.scalar(
        db.select(OrderDisputeEvidence)
        .join(OrderDispute)
        .where(
            OrderDispute.dispute_id == dispute_id,
            OrderDispute.order_id == order_id,
            OrderDispute.customer_id == current_user.id,
            OrderDisputeEvidence.evidence_id == evidence_id,
        )
    )
    if evidence is None:
        abort(404)
    try:
        evidence_path = private_order_image_path(evidence.storage_key)
    except FileNotFoundError:
        abort(404)
    response = send_file(
        evidence_path,
        mimetype=evidence.content_type,
        conditional=True,
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@main_bp.get("/customer/deliveries")
def customer_deliveries():
    access_response = _customer_portal_access_response("delivery and pickup")
    if access_response:
        return access_response
    order_filters = (
        Order.customer_id == current_user.id,
        Order.fulfillment_method.in_(("delivery", "pickup")),
        Order.order_status != "cancelled",
    )
    total_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(*order_filters)
    ) or 0
    page, page_count = _customer_commerce_page(total_count)
    orders = db.session.scalars(
        db.select(Order)
        .options(
            joinedload(Order.owner),
            selectinload(Order.items),
        )
        .where(*order_filters)
        .order_by(Order.created_at.desc(), Order.order_id.desc())
        .limit(CUSTOMER_COMMERCE_PAGE_SIZE)
        .offset((page - 1) * CUSTOMER_COMMERCE_PAGE_SIZE)
    ).all()
    deliveries = (
        db.session.scalars(
            db.select(Delivery).where(
                Delivery.order_id.in_([order.order_id for order in orders])
            )
        ).all()
        if orders
        else []
    )
    deliveries_by_order = {delivery.order_id: delivery for delivery in deliveries}
    requested_order_id = request.args.get("order_id", "").strip()[:20]
    selected_order = next(
        (order for order in orders if order.order_id == requested_order_id),
        orders[0] if orders else None,
    )
    return render_template(
        "customer/deliveries.html",
        orders=orders,
        deliveries_by_order=deliveries_by_order,
        selected_order=selected_order,
        selected_delivery=(
            deliveries_by_order.get(selected_order.order_id)
            if selected_order
            else None
        ),
        page=page,
        page_count=page_count,
        total_count=total_count,
        customer_commerce_page_size=CUSTOMER_COMMERCE_PAGE_SIZE,
    )


@main_bp.get("/customer/payments")
def customer_payments():
    access_response = _customer_portal_access_response("your payments")
    if access_response:
        return access_response
    payment_filters = (Payment.customer_id == current_user.id,)
    total_count = db.session.scalar(
        db.select(func.count(Payment.payment_id)).where(*payment_filters)
    ) or 0
    page, page_count = _customer_commerce_page(total_count)
    payments = db.session.scalars(
        db.select(Payment)
        .options(
            joinedload(Payment.owner),
            selectinload(Payment.order).selectinload(Order.items),
        )
        .where(*payment_filters)
        .order_by(Payment.created_at.desc(), Payment.payment_id.desc())
        .limit(CUSTOMER_COMMERCE_PAGE_SIZE)
        .offset((page - 1) * CUSTOMER_COMMERCE_PAGE_SIZE)
    ).all()
    requested_payment_id = request.args.get("payment_id", type=int)
    selected_payment = next(
        (
            payment
            for payment in payments
            if payment.payment_id == requested_payment_id
        ),
        payments[0] if payments else None,
    )
    return render_template(
        "customer/payments.html",
        payments=payments,
        selected_payment=selected_payment,
        page=page,
        page_count=page_count,
        total_count=total_count,
        customer_commerce_page_size=CUSTOMER_COMMERCE_PAGE_SIZE,
    )


@main_bp.post(
    "/customer/cart/<int:cart_id>/quotations/<int:quotation_id>/remove"
)
@limiter.limit("20 per minute")
def customer_cart_remove_quotation(cart_id, quotation_id):
    access_response = _customer_portal_access_response("your shopping cart")
    if access_response:
        return access_response
    cart = db.session.scalar(
        db.select(CustomerCart)
        .options(
            selectinload(CustomerCart.items).selectinload(
                CustomerCartItem.source_quotation_item
            )
        )
        .where(
            CustomerCart.cart_id == cart_id,
            CustomerCart.customer_id == current_user.id,
            CustomerCart.status == "active",
        )
    )
    if cart is None:
        abort(404)
    items_to_remove = [
        item
        for item in cart.items
        if item.source_quotation_item
        and item.source_quotation_item.quotation_id == quotation_id
    ]
    if not items_to_remove:
        abort(404)
    for item in items_to_remove:
        db.session.delete(item)
    if len(items_to_remove) == len(cart.items):
        db.session.delete(cart)
    else:
        cart.updated_at = datetime.now(UTC)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Customer cart update failed | customer_id=%s cart_id=%s quotation_id=%s",
            current_user.id,
            cart_id,
            quotation_id,
        )
        raise
    flash("Quotation materials removed from your cart.", "success")
    return redirect(url_for("main.customer_cart"))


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
