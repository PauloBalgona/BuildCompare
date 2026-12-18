from decimal import Decimal, InvalidOperation
from math import ceil
from types import SimpleNamespace
from urllib.parse import urlencode

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models.category import Category
from app.models.delivery import Delivery
from app.models.orders import Order
from app.models.product import Product
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.utils.role_redirects import role_dashboard_url

main_bp = Blueprint("main", __name__)
OTHER_CATEGORY_KEY = "__other__"
MARKETPLACE_PAGE_SIZE = 10
CUSTOMER_MATERIALS_PAGE_SIZE = 24
MAX_MARKETPLACE_FILTER_PRICE = Decimal("9999999999.99")
MIN_SEARCH_SUGGESTION_LENGTH = 3
MARKETPLACE_SEARCH_SUGGESTION_LIMIT = 8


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
        mapbox_public_token=current_app.config.get("MAPBOX_PUBLIC_TOKEN", ""),
    )


@main_bp.get("/")
def landing():
    if current_user.is_authenticated:
        return redirect(role_dashboard_url(current_user.role))
    return _render_marketplace()


@main_bp.get("/customer/material-search-suggestions")
@login_required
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
    return _render_marketplace(
        customer_dashboard=customer_dashboard,
        listing_page=listing_page,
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


@main_bp.get("/compare-prices")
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

    return redirect(
        url_for(
            "main.customer_dashboard",
            category=request.args.get("category", ""),
            q=request.args.get("q", ""),
        )
    )
