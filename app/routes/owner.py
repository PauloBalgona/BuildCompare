import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from math import ceil
from uuid import uuid4

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from PIL import Image, UnidentifiedImageError
from sqlalchemy import case, func, or_, union
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import selectinload
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models.catalog import (
    Classification,
    MeasurementUnit,
    PriceHistory,
    StockMovement,
)
from app.models.category import Category
from app.models.commerce import (
    Delivery,
    Order,
    Payment,
    Quotation,
    WalkInSale,
)
from app.models.product import Product
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole

owner_bp = Blueprint("owner", __name__, url_prefix="/owner")
PRODUCT_PAGE_SIZE = 7
PRICE_PREVIEW_SIZE = 5
PRICE_PAGE_SIZE = 10
INVENTORY_PREVIEW_SIZE = 5
INVENTORY_PAGE_SIZE = 10
PRODUCT_STATUSES = ("active", "draft", "inactive")
MAX_PRODUCT_IMAGE_SIZE = 5 * 1024 * 1024
PRODUCT_IMAGE_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
}
MAX_CATEGORY_IMAGE_SIZE = 2 * 1024 * 1024
CATEGORY_IMAGE_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
}


@owner_bp.after_request
def prevent_owner_page_caching(response):
    if response.mimetype == "text/html":
        response.headers["Cache-Control"] = (
            "no-store, no-cache, must-revalidate, max-age=0"
        )
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


def _require_approved_owner():
    if (
        not current_user.is_authenticated
        or current_user.role != UserRole.OWNER.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
    ):
        abort(403)
    return current_user.id


def _owned_product_or_404(product_id, owner_id):
    product = db.session.scalar(
        db.select(Product).where(
            Product.product_id == product_id,
            Product.owner_id == owner_id,
        )
    )
    if product is None:
        abort(404)
    return product


def _product_form_values(product=None):
    if product is None:
        return {
            "sku": "",
            "product_name": "",
            "brand": "",
            "category_id": "",
            "classification_id": "",
            "specification": "",
            "measurement_unit_id": "",
            "description": "",
            "retail_price": "0.00",
            "stock_quantity": "0",
            "low_stock_threshold": "10",
            "product_status": "active",
        }
    return {
        "sku": product.sku,
        "product_name": product.product_name,
        "brand": product.brand or "",
        "category_id": str(product.category_id or ""),
        "classification_id": str(product.classification_id or ""),
        "specification": product.specification,
        "measurement_unit_id": str(product.measurement_unit_id or ""),
        "description": product.description or "",
        "retail_price": str(product.retail_price),
        "stock_quantity": str(product.stock_quantity),
        "low_stock_threshold": str(product.low_stock_threshold),
        "product_status": product.product_status,
    }


def _validate_product_form(owner_id, product=None):
    form = request.form
    values = {
        "sku": form.get("sku", "").strip().upper(),
        "product_name": form.get("product_name", "").strip(),
        "brand": form.get("brand", "").strip(),
        "category_id": None,
        "classification_id": None,
        "specification": form.get("specification", "").strip(),
        "measurement_unit_id": None,
        "description": form.get("description", "").strip(),
        "retail_price": None,
        "stock_quantity": None,
        "low_stock_threshold": None,
        "product_status": form.get("product_status", "active").strip().lower(),
    }
    errors = []

    if len(values["sku"]) > 50:
        errors.append("SKU must be 50 characters or fewer.")
    if not values["product_name"] or len(values["product_name"]) > 150:
        errors.append("Product name is required and must be 150 characters or fewer.")
    if len(values["brand"]) > 100:
        errors.append("Brand must be 100 characters or fewer.")
    if len(values["description"]) > 4000:
        errors.append("Description must be 4,000 characters or fewer.")
    if not values["specification"] or len(values["specification"]) > 150:
        errors.append("Specification is required and must be 150 characters or fewer.")
    if values["product_status"] not in PRODUCT_STATUSES:
        errors.append("Choose a valid product status.")

    category_value = form.get("category_id", "").strip()
    if category_value:
        try:
            category_id = int(category_value)
        except ValueError:
            errors.append("Choose a valid category.")
        else:
            category_exists = db.session.scalar(
                db.select(Category.category_id).where(
                    Category.category_id == category_id,
                    Category.owner_id == owner_id,
                    Category.status == "active",
                )
            )
            if category_exists is None:
                errors.append("Choose an active category belonging to your store.")
            else:
                values["category_id"] = category_id
    elif db.session.scalar(
        db.select(Category.category_id)
        .where(Category.owner_id == owner_id, Category.status == "active")
        .limit(1)
    ) is not None:
        errors.append("Choose a category for this product.")

    classification_value = form.get("classification_id", "").strip()
    if classification_value:
        try:
            classification_id = int(classification_value)
        except ValueError:
            errors.append("Choose a valid classification.")
        else:
            classification_exists = db.session.scalar(
                db.select(Classification.classification_id).where(
                    Classification.classification_id == classification_id,
                    Classification.status == "active",
                )
            )
            if classification_exists is None:
                errors.append("Choose an active classification.")
            else:
                values["classification_id"] = classification_id

    unit_value = form.get("measurement_unit_id", "").strip()
    if unit_value:
        try:
            unit_id = int(unit_value)
        except ValueError:
            errors.append("Choose a valid measurement unit.")
        else:
            unit_exists = db.session.scalar(
                db.select(MeasurementUnit.unit_id).where(
                    MeasurementUnit.unit_id == unit_id,
                    MeasurementUnit.status == "active",
                )
            )
            if unit_exists is None:
                errors.append("Choose an active measurement unit.")
            else:
                values["measurement_unit_id"] = unit_id
    elif db.session.scalar(
        db.select(MeasurementUnit.unit_id)
        .where(MeasurementUnit.status == "active")
        .limit(1)
    ) is not None:
        errors.append("Choose a measurement unit.")

    try:
        price = Decimal(form.get("retail_price", "").strip())
        if not price.is_finite() or price < 0 or price > Decimal("9999999999.99"):
            raise InvalidOperation
        rounded_price = price.quantize(Decimal("0.01"))
        if rounded_price != price:
            raise InvalidOperation
        values["retail_price"] = rounded_price
    except (InvalidOperation, ValueError):
        errors.append(
            "Enter a non-negative price with at most 2 decimal places and 10 whole digits."
        )

    for field, label in (
        ("stock_quantity", "Stock quantity"),
        ("low_stock_threshold", "Low-stock threshold"),
    ):
        raw_quantity = form.get(field, "").strip()
        if field == "low_stock_threshold" and not raw_quantity:
            values[field] = 10
            continue
        try:
            quantity = int(raw_quantity)
            if quantity < 0:
                raise ValueError
            values[field] = quantity
        except ValueError:
            errors.append(f"{label} must be a non-negative whole number.")

    if values["sku"]:
        duplicate_query = db.select(Product.product_id).where(
            Product.owner_id == owner_id,
            Product.sku == values["sku"],
        )
        if product is not None:
            duplicate_query = duplicate_query.where(
                Product.product_id != product.product_id
            )
        if db.session.scalar(duplicate_query) is not None:
            errors.append("That SKU is already used by another product in your store.")

    return values, errors


def _validate_product_image():
    image = request.files.get("image")
    if image is None or not image.filename:
        return None, None

    filename = secure_filename(image.filename)
    extension = os.path.splitext(filename)[1].lower()
    expected_format = PRODUCT_IMAGE_FORMATS.get(extension)
    if expected_format is None:
        return None, "Product image must be a JPG or PNG file."

    image.stream.seek(0, os.SEEK_END)
    file_size = image.stream.tell()
    image.stream.seek(0)
    if file_size <= 0 or file_size > MAX_PRODUCT_IMAGE_SIZE:
        return None, "Product image must be larger than 0 bytes and no more than 5 MB."

    try:
        with Image.open(image.stream) as opened_image:
            if opened_image.format != expected_format:
                return None, "Product image content does not match its file extension."
            width, height = opened_image.size
            if width < 1 or height < 1 or width * height > 25_000_000:
                return None, "Product image dimensions are too large."
            opened_image.verify()
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError):
        return None, "Product image is invalid or could not be read."
    finally:
        image.stream.seek(0)

    return image, None


def _save_product_image(image):
    filename = secure_filename(image.filename)
    extension = os.path.splitext(filename)[1].lower()
    stored_name = f"{uuid4().hex}{extension}"
    upload_folder = current_app.config.get(
        "PRODUCT_UPLOAD_FOLDER",
        os.path.join(current_app.static_folder, "uploads", "products"),
    )
    os.makedirs(upload_folder, exist_ok=True)
    image.save(os.path.join(upload_folder, stored_name))
    return f"uploads/products/{stored_name}"


def _delete_product_image(image_url):
    if not image_url or not image_url.startswith("uploads/products/"):
        return
    upload_folder = current_app.config.get(
        "PRODUCT_UPLOAD_FOLDER",
        os.path.join(current_app.static_folder, "uploads", "products"),
    )
    image_path = os.path.join(upload_folder, os.path.basename(image_url))
    try:
        os.remove(image_path)
    except FileNotFoundError:
        pass


def _cleanup_product_image(image_url, owner_id, product_id=None):
    if not image_url:
        return
    try:
        _delete_product_image(image_url)
    except OSError:
        current_app.logger.exception(
            "Could not remove product image | owner_id=%s product_id=%s",
            owner_id,
            product_id,
        )


def _validate_category_image():
    image = request.files.get("image")
    if image is None or not image.filename:
        return None, None

    filename = secure_filename(image.filename)
    extension = os.path.splitext(filename)[1].lower()
    expected_format = CATEGORY_IMAGE_FORMATS.get(extension)
    if expected_format is None:
        return None, "Category image must be a JPG or PNG file."

    image.stream.seek(0, os.SEEK_END)
    file_size = image.stream.tell()
    image.stream.seek(0)
    if file_size <= 0 or file_size > MAX_CATEGORY_IMAGE_SIZE:
        return None, "Category image must be larger than 0 bytes and no more than 2 MB."

    try:
        with Image.open(image.stream) as opened_image:
            if opened_image.format != expected_format:
                return None, "Category image content does not match its file extension."
            width, height = opened_image.size
            if width < 1 or height < 1 or width * height > 25_000_000:
                return None, "Category image dimensions are too large."
            opened_image.verify()
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError):
        return None, "Category image is invalid or could not be read."
    finally:
        image.stream.seek(0)

    return image, None


def _save_category_image(image):
    filename = secure_filename(image.filename)
    extension = os.path.splitext(filename)[1].lower()
    stored_name = f"{uuid4().hex}{extension}"
    upload_folder = current_app.config.get(
        "CATEGORY_UPLOAD_FOLDER",
        os.path.join(current_app.static_folder, "uploads", "categories"),
    )
    os.makedirs(upload_folder, exist_ok=True)
    image.save(os.path.join(upload_folder, stored_name))
    return f"uploads/categories/{stored_name}"


def _delete_category_image(image_url):
    if not image_url or not image_url.startswith("uploads/categories/"):
        return
    upload_folder = current_app.config.get(
        "CATEGORY_UPLOAD_FOLDER",
        os.path.join(current_app.static_folder, "uploads", "categories"),
    )
    image_path = os.path.join(upload_folder, os.path.basename(image_url))
    try:
        os.remove(image_path)
    except FileNotFoundError:
        pass


def _cleanup_category_image(image_url, owner_id, category_id=None):
    if not image_url:
        return
    try:
        _delete_category_image(image_url)
    except OSError:
        current_app.logger.exception(
            "Could not remove category image | owner_id=%s category_id=%s",
            owner_id,
            category_id,
        )


def _generate_product_sku(owner_id):
    return f"BC-{owner_id}-{uuid4().hex.upper()}"


def _record_price_change(product, new_price, changed_by_id, reason):
    if product.retail_price == new_price:
        return False
    db.session.add(
        PriceHistory(
            product_id=product.product_id,
            old_price=product.retail_price,
            new_price=new_price,
            reason=reason or None,
            changed_by_id=changed_by_id,
        )
    )
    product.retail_price = new_price
    return True


def _record_stock_movement(product, quantity_change, reason, reference_notes=None):
    if quantity_change == 0:
        return False
    db.session.add(
        StockMovement(
            product_id=product.product_id,
            quantity_change=quantity_change,
            movement_reason=reason,
            reference_notes=reference_notes or None,
        )
    )
    return True


def _owner_local_time(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone(timedelta(hours=8)))


def _product_search_filter(owner_id, search_term):
    escaped_search = (
        search_term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    )
    pattern = f"{escaped_search}%"
    dialect = db.session.get_bind().dialect.name
    fields = (
        Product.product_name,
        Product.sku,
        Product.brand,
        Product.specification,
    )
    search_queries = []
    for field in fields:
        if dialect == "sqlite":
            predicate = field.collate("NOCASE").like(pattern, escape="\\")
        elif dialect == "postgresql":
            predicate = func.lower(field).like(pattern.lower(), escape="\\")
        else:
            predicate = field.like(pattern, escape="\\")
        search_queries.append(
            db.select(Product.product_id).where(
                Product.owner_id == owner_id,
                predicate,
            )
        )

    matching_products = union(*search_queries).subquery()
    return Product.product_id.in_(db.select(matching_products.c.product_id))


def _render_product_form(product=None, values=None, errors=None, status=200):
    owner_id = current_user.id
    categories = db.session.scalars(
        db.select(Category)
        .where(Category.owner_id == owner_id, Category.status == "active")
        .order_by(Category.category_name)
    ).all()
    measurement_units = db.session.scalars(
        db.select(MeasurementUnit)
        .where(MeasurementUnit.status == "active")
        .order_by(MeasurementUnit.unit_name)
    ).all()
    classifications = db.session.scalars(
        db.select(Classification)
        .where(Classification.status == "active")
        .order_by(Classification.classification_name)
    ).all()
    form_values = values or _product_form_values(product)
    try:
        stock_quantity = max(0, int(form_values.get("stock_quantity", 0)))
        low_stock_threshold = max(0, int(form_values.get("low_stock_threshold", 10)))
    except (TypeError, ValueError):
        stock_quantity, low_stock_threshold = 0, 10
    if stock_quantity == 0:
        availability = "Out of stock"
    elif stock_quantity <= low_stock_threshold:
        availability = "Low stock"
    else:
        availability = "In stock"
    product_updated_at = None
    if product is not None and product.updated_at is not None:
        updated_at = product.updated_at
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        product_updated_at = updated_at.astimezone(
            timezone(timedelta(hours=8))
        ).strftime("%d %b %Y, %I:%M %p")
    return (
        render_template(
            "owner/product_form.html",
            current_year=datetime.now(timezone.utc).year,
            pending_quotations_count=db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            ) or 0,
            product=product,
            form_values=form_values,
            errors=errors or [],
            categories=categories,
            classifications=classifications,
            measurement_units=measurement_units,
            availability=availability,
            product_updated_at=product_updated_at,
            search_term="",
        ),
        status,
    )


def _sum_sales(owner_id, start, end):
    walk_in_total = db.session.scalar(
        db.select(func.coalesce(func.sum(WalkInSale.total_amount), 0)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start,
            WalkInSale.created_at < end,
        )
    )
    online_total = db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.owner_id == owner_id,
            Payment.order_id.is_not(None),
            Payment.status == "paid",
            func.coalesce(Payment.paid_at, Payment.created_at) >= start,
            func.coalesce(Payment.paid_at, Payment.created_at) < end,
        )
    )
    return walk_in_total + online_total


def _sales_by_day(owner_id, start, end):
    walk_in_rows = db.session.execute(
        db.select(
            func.date(WalkInSale.created_at),
            func.sum(WalkInSale.total_amount),
        )
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start,
            WalkInSale.created_at < end,
        )
        .group_by(func.date(WalkInSale.created_at))
    ).all()
    online_sale_at = func.coalesce(Payment.paid_at, Payment.created_at)
    online_rows = db.session.execute(
        db.select(func.date(online_sale_at), func.sum(Payment.amount))
        .where(
            Payment.owner_id == owner_id,
            Payment.order_id.is_not(None),
            Payment.status == "paid",
            online_sale_at >= start,
            online_sale_at < end,
        )
        .group_by(func.date(online_sale_at))
    ).all()

    totals = {}
    for day, amount in walk_in_rows + online_rows:
        day_key = day.isoformat() if hasattr(day, "isoformat") else str(day)
        totals[day_key] = totals.get(day_key, 0) + amount
    return totals


@owner_bp.get("/dashboard")
@login_required
def dashboard():
    owner_id = _require_approved_owner()
    now = datetime.now(timezone.utc)
    start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_tomorrow = start_of_today + timedelta(days=1)
    start_of_week = start_of_today - timedelta(days=6)

    sales_today = _sum_sales(owner_id, start_of_today, start_of_tomorrow)
    open_orders_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(
            Order.owner_id == owner_id,
            Order.order_status.in_(Order.OPEN_STATUSES),
        )
    )
    pending_quotations_count = db.session.scalar(
        db.select(func.count(Quotation.quotation_id)).where(
            Quotation.owner_id == owner_id,
            Quotation.status == "to_review",
        )
    )
    low_stock_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
            Product.stock_quantity <= Product.low_stock_threshold,
        )
    )
    unassigned_deliveries_count = db.session.scalar(
        db.select(func.count(Delivery.delivery_id)).where(
            Delivery.owner_id == owner_id,
            Delivery.driver_id.is_(None),
            Delivery.status == "scheduled",
        )
    )
    product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
    )
    category_count = db.session.scalar(
        db.select(func.count(Category.category_id)).where(
            Category.owner_id == owner_id,
            Category.status == "active",
        )
    )
    team_member_count = db.session.scalar(
        db.select(func.count(User.id)).where(
            User.owner_id == owner_id,
            User.role == UserRole.STAFF.value,
            User.is_active.is_(True),
            User.account_status == AccountStatus.APPROVED.value,
        )
    )

    sales_by_date = _sales_by_day(owner_id, start_of_week, start_of_tomorrow)
    chart_days = []
    for day_offset in range(7):
        chart_date = start_of_week.date() + timedelta(days=day_offset)
        chart_days.append(
            {
                "label": chart_date.strftime("%a"),
                "date": chart_date.strftime("%b %d"),
                "amount": sales_by_date.get(chart_date.isoformat(), 0),
            }
        )
    chart_max = max((day["amount"] for day in chart_days), default=0) or 0
    for chart_day in chart_days:
        chart_day["height"] = (
            round(float(chart_day["amount"]) / float(chart_max) * 100)
            if chart_max
            else 0
        )

    search_term = request.args.get("q", "").strip()[:100]
    orders_query = db.select(Order).where(Order.owner_id == owner_id)
    if search_term:
        orders_query = orders_query.where(
            or_(
                Order.order_id.ilike(f"%{search_term}%"),
                Order.customer_name.ilike(f"%{search_term}%"),
            )
        )
    recent_orders = db.session.scalars(
        orders_query.order_by(Order.created_at.desc(), Order.order_id.desc()).limit(5)
    ).all()
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )

    return render_template(
        "owner/dashboard.html",
        current_year=now.year,
        store=store,
        sales_today=sales_today or 0,
        chart_max=chart_max,
        chart_days=chart_days,
        open_orders_count=open_orders_count or 0,
        pending_quotations_count=pending_quotations_count or 0,
        low_stock_count=low_stock_count or 0,
        unassigned_deliveries_count=unassigned_deliveries_count or 0,
        product_count=product_count or 0,
        category_count=category_count or 0,
        team_member_count=team_member_count or 0,
        recent_orders=recent_orders,
        search_term=search_term,
    )


@owner_bp.get("/products")
@login_required
def products():
    owner_id = _require_approved_owner()
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "active").strip().lower()
    if status_filter not in (*PRODUCT_STATUSES, "all"):
        abort(400)

    category_value = request.args.get("category", "all").strip()
    category_id = None
    if category_value != "all":
        try:
            category_id = int(category_value)
        except ValueError:
            abort(400)
        category_exists = db.session.scalar(
            db.select(Category.category_id).where(
                Category.category_id == category_id,
                Category.owner_id == owner_id,
                Category.status == "active",
            )
        )
        if category_exists is None:
            abort(404)

    base_filters = [Product.owner_id == owner_id]
    if status_filter != "all":
        base_filters.append(Product.product_status == status_filter)
    if search_term:
        base_filters.append(_product_search_filter(owner_id, search_term))

    product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(*base_filters)
    ) or 0
    category_count_rows = db.session.execute(
        db.select(Product.category_id, func.count(Product.product_id))
        .where(*base_filters, Product.category_id.is_not(None))
        .group_by(Product.category_id)
    ).all()
    category_counts = {
        category_id_value: count
        for category_id_value, count in category_count_rows
    }
    categories = db.session.scalars(
        db.select(Category)
        .where(Category.owner_id == owner_id, Category.status == "active")
        .order_by(Category.category_name)
    ).all()
    category_tabs = [
        (category, category_counts.get(category.category_id, 0))
        for category in categories
        if category_counts.get(category.category_id, 0)
    ][:4]

    list_filters = list(base_filters)
    if category_id is not None:
        list_filters.append(Product.category_id == category_id)
    filtered_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(*list_filters)
    ) or 0
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    total_pages = max(1, ceil(filtered_count / PRODUCT_PAGE_SIZE))
    page = min(requested_page, total_pages)
    product_rows = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.category), selectinload(Product.measurement_unit))
        .where(*list_filters)
        .order_by(Product.updated_at.desc(), Product.product_id.desc())
        .limit(PRODUCT_PAGE_SIZE)
        .offset((page - 1) * PRODUCT_PAGE_SIZE)
    ).all()

    return render_template(
        "owner/products.html",
        current_year=datetime.now(timezone.utc).year,
        products=product_rows,
        categories=categories,
        category_tabs=category_tabs,
        category_counts=category_counts,
        product_count=product_count,
        filtered_count=filtered_count,
        page=page,
        total_pages=total_pages,
        page_numbers=list(range(max(1, page - 1), min(total_pages, page + 1) + 1)),
        page_size=PRODUCT_PAGE_SIZE,
        first_result=(page - 1) * PRODUCT_PAGE_SIZE + 1 if filtered_count else 0,
        last_result=min(page * PRODUCT_PAGE_SIZE, filtered_count),
        selected_category=category_id,
        status_filter=status_filter,
        search_term=search_term,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        ) or 0,
    )


@owner_bp.route("/products/new", methods=["GET", "POST"])
@login_required
def product_create():
    owner_id = _require_approved_owner()
    if request.method == "POST":
        values, errors = _validate_product_form(owner_id)
        image_upload, image_error = _validate_product_image()
        if image_error:
            errors.append(image_error)
        if errors:
            return _render_product_form(values=request.form, errors=errors, status=400)

        values["sku"] = values["sku"] or _generate_product_sku(owner_id)
        image_url = _save_product_image(image_upload) if image_upload else None
        product = Product(owner_id=owner_id, image_url=image_url, **values)
        db.session.add(product)
        try:
            db.session.flush()
            _record_stock_movement(
                product,
                product.stock_quantity,
                "Initial stock",
            )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            _cleanup_product_image(image_url, owner_id)
            current_app.logger.exception(
                "Product creation failed due to a database constraint | owner_id=%s",
                owner_id,
            )
            return _render_product_form(
                values=request.form,
                errors=["The product could not be saved. Check its SKU and try again."],
                status=400,
            )
        except SQLAlchemyError:
            db.session.rollback()
            _cleanup_product_image(image_url, owner_id)
            current_app.logger.exception(
                "Product creation failed due to a database error | owner_id=%s",
                owner_id,
            )
            raise

        flash("Product added to your catalog.", "success")
        return redirect(url_for("owner.products"))

    return _render_product_form()


@owner_bp.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
@login_required
def product_edit(product_id):
    owner_id = _require_approved_owner()
    product = _owned_product_or_404(product_id, owner_id)
    if request.method == "POST":
        values, errors = _validate_product_form(owner_id, product)
        remove_image_value = request.form.get("remove_image", "0")
        if remove_image_value not in {"0", "1"}:
            errors.append("Choose a valid product image action.")
        remove_image = remove_image_value == "1"
        image_upload, image_error = _validate_product_image()
        if image_error:
            errors.append(image_error)
        if errors:
            return _render_product_form(
                product=product,
                values=request.form,
                errors=errors,
                status=400,
            )

        values["sku"] = values["sku"] or _generate_product_sku(owner_id)
        previous_image_url = product.image_url
        image_url = (
            _save_product_image(image_upload)
            if image_upload
            else None if remove_image else previous_image_url
        )
        previous_stock_quantity = product.stock_quantity
        for field, value in values.items():
            if field != "retail_price":
                setattr(product, field, value)
        _record_stock_movement(
            product,
            product.stock_quantity - previous_stock_quantity,
            "Updated from product details",
        )
        _record_price_change(
            product,
            values["retail_price"],
            current_user.id,
            "Updated from product details",
        )
        product.image_url = image_url
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            if image_upload:
                _cleanup_product_image(image_url, owner_id, product_id)
            current_app.logger.exception(
                "Product update failed due to a database constraint | owner_id=%s product_id=%s",
                owner_id,
                product_id,
            )
            return _render_product_form(
                product=product,
                values=request.form,
                errors=["The product could not be saved. Check its SKU and try again."],
                status=400,
            )
        except SQLAlchemyError:
            db.session.rollback()
            if image_upload:
                _cleanup_product_image(image_url, owner_id, product_id)
            current_app.logger.exception(
                "Product update failed due to a database error | owner_id=%s product_id=%s",
                owner_id,
                product_id,
            )
            raise

        if previous_image_url and previous_image_url != image_url:
            _cleanup_product_image(previous_image_url, owner_id, product_id)
        flash("Product updated.", "success")
        return redirect(url_for("owner.products"))

    return _render_product_form(product=product)


@owner_bp.post("/products/<int:product_id>/delete")
@login_required
def product_delete(product_id):
    owner_id = _require_approved_owner()
    product = _owned_product_or_404(product_id, owner_id)
    product.product_status = "inactive"
    db.session.commit()
    flash("Product removed from the active catalog. Its order history was kept.", "success")
    return redirect(url_for("owner.products"))


def _render_prices_page(
    owner_id,
    search_term="",
    show_all=False,
    page=1,
    modal_open=False,
    modal_product=None,
    form_values=None,
    errors=None,
    status=200,
):
    now = datetime.now(timezone.utc)
    month_start = datetime(now.year, now.month, 1, tzinfo=timezone.utc)
    if now.month == 12:
        next_month_start = datetime(now.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        next_month_start = datetime(now.year, now.month + 1, 1, tzinfo=timezone.utc)
    updated_this_month = db.session.scalar(
        db.select(func.count(PriceHistory.price_history_id))
        .join(Product, PriceHistory.product_id == Product.product_id)
        .where(
            Product.owner_id == owner_id,
            PriceHistory.changed_at >= month_start,
            PriceHistory.changed_at < next_month_start,
        )
    ) or 0
    percent_change = (
        (PriceHistory.new_price - PriceHistory.old_price)
        * 100
        / PriceHistory.old_price
    )
    average_change_value = db.session.scalar(
        db.select(func.avg(percent_change))
        .join(Product, PriceHistory.product_id == Product.product_id)
        .where(
            Product.owner_id == owner_id,
            PriceHistory.changed_at >= month_start,
            PriceHistory.changed_at < next_month_start,
            PriceHistory.old_price > 0,
        )
    )
    average_price_change = (
        Decimal(str(average_change_value))
        if average_change_value is not None
        else Decimal("0")
    )
    price_record_count = db.session.scalar(
        db.select(func.count(PriceHistory.price_history_id))
        .join(Product, PriceHistory.product_id == Product.product_id)
        .where(Product.owner_id == owner_id)
    ) or 0
    latest_month_update = db.session.scalar(
        db.select(PriceHistory.changed_at)
        .join(Product, PriceHistory.product_id == Product.product_id)
        .where(
            Product.owner_id == owner_id,
            PriceHistory.changed_at >= month_start,
            PriceHistory.changed_at < next_month_start,
        )
        .order_by(
            PriceHistory.changed_at.desc(),
            PriceHistory.price_history_id.desc(),
        )
        .limit(1)
    )
    latest_month_update = _owner_local_time(latest_month_update)
    if latest_month_update is None:
        updated_month_caption = "No price changes this month"
    elif latest_month_update.date() == _owner_local_time(now).date():
        updated_month_caption = (
            f"Last update today at {latest_month_update.strftime('%I:%M %p').lstrip('0')}"
        )
    else:
        updated_month_caption = (
            f"Last update {latest_month_update.strftime('%d %b, %I:%M %p').lstrip('0')}"
        )

    product_filters = [
        Product.owner_id == owner_id,
        Product.product_status == "active",
    ]
    if search_term:
        escaped_search = (
            search_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        product_pattern = f"%{escaped_search}%"
        product_filters.append(
            or_(
                Product.product_name.ilike(product_pattern, escape="\\"),
                Product.sku.ilike(product_pattern, escape="\\"),
            )
        )
    filtered_product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(*product_filters)
    ) or 0
    active_product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
    ) or 0
    page_size = PRICE_PAGE_SIZE if show_all else PRICE_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_product_count / page_size))
    page = min(max(1, page), total_pages) if show_all else 1
    latest_price_updates = (
        db.select(
            PriceHistory.product_id.label("product_id"),
            func.max(PriceHistory.changed_at).label("last_price_update"),
        )
        .join(Product, PriceHistory.product_id == Product.product_id)
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
        .group_by(PriceHistory.product_id)
        .subquery()
    )
    product_rows = db.session.execute(
        db.select(Product, latest_price_updates.c.last_price_update)
        .options(selectinload(Product.measurement_unit))
        .outerjoin(
            latest_price_updates,
            latest_price_updates.c.product_id == Product.product_id,
        )
        .where(*product_filters)
        .order_by(
            case(
                (latest_price_updates.c.last_price_update.is_(None), 1),
                else_=0,
            ),
            latest_price_updates.c.last_price_update.desc(),
            Product.product_id.desc(),
        )
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    price_rows = [
        {
            "product": product,
            "updated_at": _owner_local_time(last_price_update),
        }
        for product, last_price_update in product_rows
    ]
    history_records = db.session.scalars(
        db.select(PriceHistory)
        .join(Product, PriceHistory.product_id == Product.product_id)
        .options(
            selectinload(PriceHistory.product),
            selectinload(PriceHistory.changed_by),
        )
        .where(Product.owner_id == owner_id)
        .order_by(
            PriceHistory.changed_at.desc(),
            PriceHistory.price_history_id.desc(),
        )
        .limit(5)
    ).all()
    price_history = [
        {
            "product_name": record.product.product_name,
            "changed_by": (
                record.changed_by.full_name if record.changed_by else "Store owner"
            ),
            "old_price": record.old_price,
            "new_price": record.new_price,
            "reason": record.reason or "Price update",
            "changed_at": _owner_local_time(record.changed_at),
        }
        for record in history_records
    ]
    products_for_picker = db.session.scalars(
        db.select(Product)
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
        .order_by(Product.product_name, Product.product_id)
    ).all()
    if form_values is None:
        form_values = {
            "product_id": str(modal_product.product_id) if modal_product else "",
            "retail_price": (
                str(modal_product.retail_price) if modal_product else ""
            ),
            "reason": "",
        }
    return (
        render_template(
            "owner/prices.html",
            current_year=now.year,
            pending_quotations_count=db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            ) or 0,
            search_term=search_term,
            priced_product_count=active_product_count,
            updated_this_month=updated_this_month,
            updated_month_caption=updated_month_caption,
            average_price_change=average_price_change,
            price_record_count=price_record_count,
            price_rows=price_rows,
            price_history=price_history,
            products_for_picker=products_for_picker,
            filtered_product_count=filtered_product_count,
            show_all=show_all,
            page=page,
            total_pages=total_pages,
            page_numbers=(
                list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
                if show_all
                else []
            ),
            modal_open=modal_open,
            modal_product=modal_product,
            price_form_values=form_values,
            price_form_errors=errors or [],
            price_return_url=url_for(
                "owner.prices",
                q=search_term or None,
                view="all" if show_all else None,
                page=page if show_all else None,
            ),
            price_form_action=url_for(
                "owner.prices",
                q=search_term or None,
                view="all" if show_all else None,
                page=page if show_all else None,
            ),
        ),
        status,
    )


@owner_bp.route("/prices", methods=["GET", "POST"])
@login_required
def prices():
    owner_id = _require_approved_owner()
    search_term = request.args.get("q", "").strip()[:100]
    show_all = request.args.get("view") == "all"
    page = request.args.get("page", 1, type=int) or 1
    if request.method == "POST":
        form_values = request.form
        product_value = request.form.get("product_id", "").strip()
        price_value = request.form.get("retail_price", "").strip()
        reason = request.form.get("reason", "").strip()
        errors = []
        product = None
        try:
            product_id = int(product_value)
        except ValueError:
            errors.append("Choose a product.")
        else:
            product = db.session.scalar(
                db.select(Product).where(
                    Product.product_id == product_id,
                    Product.owner_id == owner_id,
                    Product.product_status == "active",
                )
            )
            if product is None:
                errors.append("Choose an active product from your store.")
        try:
            new_price = Decimal(price_value)
            if (
                not new_price.is_finite()
                or new_price < 0
                or new_price > Decimal("9999999999.99")
                or new_price.quantize(Decimal("0.01")) != new_price
            ):
                raise InvalidOperation
            new_price = new_price.quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            errors.append("Enter a valid price with no more than 2 decimal places.")
            new_price = None
        if len(reason) > 255:
            errors.append("Reason must be 255 characters or fewer.")
        if errors:
            return _render_prices_page(
                owner_id,
                search_term=search_term,
                show_all=show_all,
                page=page,
                modal_open=True,
                modal_product=product,
                form_values=form_values,
                errors=errors,
                status=400,
            )
        if product is None or new_price is None:
            abort(400)
        if not _record_price_change(product, new_price, current_user.id, reason):
            flash("Price is unchanged; no history record was created.", "info")
            return redirect(
                url_for(
                    "owner.prices",
                    q=search_term or None,
                    view="all" if show_all else None,
                    page=page if show_all else None,
                )
            )
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Price update failed | owner_id=%s product_id=%s",
                owner_id,
                product.product_id,
            )
            raise
        flash("Price updated and added to your price history.", "success")
        return redirect(
            url_for(
                "owner.prices",
                q=search_term or None,
                view="all" if show_all else None,
                page=page if show_all else None,
            )
        )

    modal_product = None
    edit_product_id = request.args.get("edit_price", type=int)
    open_update_modal = request.args.get("update_price") == "1"
    if edit_product_id is not None:
        modal_product = db.session.scalar(
            db.select(Product).where(
                Product.product_id == edit_product_id,
                Product.owner_id == owner_id,
                Product.product_status == "active",
            )
        )
        if modal_product is None:
            abort(404)
    return _render_prices_page(
        owner_id,
        search_term=search_term,
        show_all=show_all,
        page=page,
        modal_open=modal_product is not None or open_update_modal,
        modal_product=modal_product,
    )


def _render_inventory_page(
    owner_id,
    search_term="",
    stock_filter="all",
    show_all=False,
    page=1,
    modal_open=False,
    modal_product=None,
    form_values=None,
    errors=None,
    status=200,
):
    now = datetime.now(timezone.utc)
    active_product_filters = [
        Product.owner_id == owner_id,
        Product.product_status == "active",
    ]
    all_product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(*active_product_filters)
    ) or 0
    low_stock_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            *active_product_filters,
            Product.stock_quantity > 0,
            Product.stock_quantity <= Product.low_stock_threshold,
        )
    ) or 0
    out_of_stock_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            *active_product_filters,
            Product.stock_quantity == 0,
        )
    ) or 0
    total_stock_value = db.session.scalar(
        db.select(func.sum(Product.retail_price * Product.stock_quantity)).where(
            *active_product_filters
        )
    )
    total_stock_value = (
        Decimal(str(total_stock_value))
        if total_stock_value is not None
        else Decimal("0.00")
    )
    escaped_search = (
        search_term.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
    search_pattern = f"%{escaped_search}%"
    product_filters = list(active_product_filters)
    if stock_filter == "low":
        product_filters.extend(
            (
                Product.stock_quantity > 0,
                Product.stock_quantity <= Product.low_stock_threshold,
            )
        )
    elif stock_filter == "out":
        product_filters.append(Product.stock_quantity == 0)
    if search_term:
        product_filters.append(
            or_(
                Product.product_name.ilike(search_pattern, escape="\\"),
                Product.sku.ilike(search_pattern, escape="\\"),
            )
        )

    if stock_filter == "history":
        history_filters = [
            Product.owner_id == owner_id,
            Product.product_status == "active",
        ]
        if search_term:
            history_filters.append(
                or_(
                    Product.product_name.ilike(search_pattern, escape="\\"),
                    Product.sku.ilike(search_pattern, escape="\\"),
                    StockMovement.movement_reason.ilike(
                        search_pattern,
                        escape="\\",
                    ),
                )
            )
        filtered_count = db.session.scalar(
            db.select(func.count(StockMovement.movement_id))
            .join(Product, StockMovement.product_id == Product.product_id)
            .where(*history_filters)
        ) or 0
    else:
        filtered_count = db.session.scalar(
            db.select(func.count(Product.product_id)).where(*product_filters)
        ) or 0
    page_size = INVENTORY_PAGE_SIZE if show_all else INVENTORY_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_count / page_size))
    page = min(max(1, page), total_pages) if show_all else 1
    if stock_filter == "history":
        inventory_rows = db.session.scalars(
            db.select(StockMovement)
            .join(Product, StockMovement.product_id == Product.product_id)
            .options(
                selectinload(StockMovement.product).selectinload(Product.category),
                selectinload(StockMovement.product).selectinload(
                    Product.measurement_unit
                ),
            )
            .where(*history_filters)
            .order_by(
                StockMovement.created_at.desc(),
                StockMovement.movement_id.desc(),
            )
            .limit(page_size)
            .offset((page - 1) * page_size)
        ).all()
    else:
        inventory_rows = db.session.scalars(
            db.select(Product)
            .options(
                selectinload(Product.category),
                selectinload(Product.measurement_unit),
            )
            .where(*product_filters)
            .order_by(Product.product_name, Product.product_id)
            .limit(page_size)
            .offset((page - 1) * page_size)
        ).all()
    recent_movements = db.session.scalars(
        db.select(StockMovement)
        .join(Product, StockMovement.product_id == Product.product_id)
        .options(
            selectinload(StockMovement.product).selectinload(Product.category),
            selectinload(StockMovement.product).selectinload(
                Product.measurement_unit
            ),
        )
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
        .order_by(
            StockMovement.created_at.desc(),
            StockMovement.movement_id.desc(),
        )
        .limit(5)
    ).all()
    movement_rows = [
        {
            "movement": movement,
            "created_at": _owner_local_time(movement.created_at),
        }
        for movement in recent_movements
    ]
    products_for_picker = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.measurement_unit))
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
        .order_by(Product.product_name, Product.product_id)
    ).all()
    if form_values is None:
        selected_product = modal_product or (
            products_for_picker[0] if products_for_picker else None
        )
        form_values = {
            "product_id": (
                str(selected_product.product_id) if selected_product else ""
            ),
            "quantity": "",
            "reason": "Supplier delivery",
            "reference_notes": "",
        }
        modal_product = selected_product
    return (
        render_template(
            "owner/inventory.html",
            current_year=now.year,
            pending_quotations_count=db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            ) or 0,
            search_term=search_term,
            all_product_count=all_product_count,
            total_stock_value=total_stock_value,
            low_stock_count=low_stock_count,
            out_of_stock_count=out_of_stock_count,
            stock_filter=stock_filter,
            show_all=show_all,
            page=page,
            total_pages=total_pages,
            page_numbers=(
                list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
                if show_all
                else []
            ),
            filtered_count=filtered_count,
            inventory_rows=inventory_rows,
            movement_rows=movement_rows,
            products_for_picker=products_for_picker,
            modal_open=modal_open,
            modal_product=modal_product,
            form_values=form_values,
            form_errors=errors or [],
            inventory_return_url=url_for(
                "owner.inventory",
                q=search_term or None,
                stock=stock_filter if stock_filter != "all" else None,
                view="all" if show_all else None,
                page=page if show_all else None,
            ),
            inventory_form_action=url_for(
                "owner.inventory",
                q=search_term or None,
                stock=stock_filter if stock_filter != "all" else None,
                view="all" if show_all else None,
                page=page if show_all else None,
            ),
        ),
        status,
    )


@owner_bp.route("/inventory", methods=["GET", "POST"])
@login_required
def inventory():
    owner_id = _require_approved_owner()
    search_term = request.args.get("q", "").strip()[:100]
    stock_filter = request.args.get("stock", "all").strip().lower()
    if stock_filter not in {"all", "low", "out", "history"}:
        abort(400)
    show_all = request.args.get("view") == "all"
    page = request.args.get("page", 1, type=int) or 1

    if request.method == "POST":
        form_values = request.form
        product_value = request.form.get("product_id", "").strip()
        quantity_value = request.form.get("quantity", "").strip()
        reason = request.form.get("reason", "").strip()
        reference_notes = request.form.get("reference_notes", "").strip()
        errors = []
        product = None
        try:
            product_id = int(product_value)
        except ValueError:
            errors.append("Choose an active product from your store.")
        else:
            product = db.session.scalar(
                db.select(Product).where(
                    Product.product_id == product_id,
                    Product.owner_id == owner_id,
                    Product.product_status == "active",
                )
            )
            if product is None:
                errors.append("Choose an active product from your store.")
        try:
            quantity = int(quantity_value)
            if quantity < 1:
                errors.append("Quantity to add must be at least 1.")
            elif quantity > 2_147_483_647 - (product.stock_quantity if product else 0):
                errors.append("The resulting stock quantity is too large.")
        except ValueError:
            errors.append("Enter a whole-number quantity to add.")
            quantity = None
        if not reason or len(reason) > 100:
            errors.append("Movement reason is required and must be 100 characters or fewer.")
        if len(reference_notes) > 255:
            errors.append("Reference notes must be 255 characters or fewer.")
        if errors:
            return _render_inventory_page(
                owner_id,
                search_term=search_term,
                stock_filter=stock_filter,
                show_all=show_all,
                page=page,
                modal_open=True,
                modal_product=product,
                form_values=form_values,
                errors=errors,
                status=400,
            )
        if product is None or quantity is None:
            abort(400)
        product.stock_quantity += quantity
        _record_stock_movement(product, quantity, reason, reference_notes)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Stock addition failed | owner_id=%s product_id=%s",
                owner_id,
                product.product_id,
            )
            raise
        flash("Stock added and movement recorded.", "success")
        return redirect(
            url_for(
                "owner.inventory",
                q=search_term or None,
                stock=stock_filter if stock_filter != "all" else None,
                view="all" if show_all else None,
                page=page if show_all else None,
            )
        )

    modal_product = None
    modal_product_id = request.args.get("add_stock_product", type=int)
    if modal_product_id is not None:
        modal_product = db.session.scalar(
            db.select(Product).where(
                Product.product_id == modal_product_id,
                Product.owner_id == owner_id,
                Product.product_status == "active",
            )
        )
        if modal_product is None:
            abort(404)
    modal_open = (
        request.args.get("add_stock") == "1" or modal_product is not None
    )
    return _render_inventory_page(
        owner_id,
        search_term=search_term,
        stock_filter=stock_filter,
        show_all=show_all,
        page=page,
        modal_open=modal_open,
        modal_product=modal_product,
    )


MANAGED_CATALOG_TYPES = {
    "category": (Category, "category_id", "category_name", "Category"),
    "unit": (MeasurementUnit, "unit_id", "unit_name", "Measurement unit"),
    "classification": (
        Classification,
        "classification_id",
        "classification_name",
        "Classification",
    ),
}


def _managed_catalog_type(catalog_type):
    try:
        return MANAGED_CATALOG_TYPES[catalog_type]
    except KeyError:
        abort(404)


def _managed_catalog_values(catalog_type, item=None):
    if catalog_type == "category":
        return {
            "name": item.category_name if item else "",
            "description": item.description or "" if item else "",
            "image_url": item.image_url if item else None,
            "status": item.status if item else "active",
        }
    if catalog_type == "unit":
        return {
            "name": item.unit_name if item else "",
            "abbreviation": item.abbreviation if item else "",
            "measurement_type": item.measurement_type if item else "",
            "conversion_value": str(item.conversion_value) if item else "1.0000",
            "status": item.status if item else "active",
        }
    return {
        "name": item.classification_name if item else "",
        "description": item.description or "" if item else "",
        "status": item.status if item else "active",
    }


def _validate_managed_catalog_form(catalog_type, owner_id, item=None):
    model, id_attribute, name_attribute, label = _managed_catalog_type(catalog_type)
    form = request.form
    values = {
        "name": form.get("name", "").strip(),
        "status": form.get("status", "active").strip().lower(),
    }
    errors = []
    max_name_length = 50 if catalog_type == "unit" else 150
    if not values["name"] or len(values["name"]) > max_name_length:
        errors.append(
            f"{label} name is required and must be {max_name_length} characters or fewer."
        )
    if values["status"] not in {"active", "inactive"}:
        errors.append("Choose a valid status.")

    if catalog_type == "unit":
        values["abbreviation"] = form.get("abbreviation", "").strip()
        values["measurement_type"] = form.get("measurement_type", "").strip()
        if not values["abbreviation"] or len(values["abbreviation"]) > 20:
            errors.append(
                "Abbreviation is required and must be 20 characters or fewer."
            )
        if not values["measurement_type"] or len(values["measurement_type"]) > 50:
            errors.append(
                "Measurement type is required and must be 50 characters or fewer."
            )
        try:
            conversion_value = Decimal(form.get("conversion_value", "").strip())
            if (
                not conversion_value.is_finite()
                or conversion_value <= 0
                or conversion_value > Decimal("999999.9999")
                or conversion_value.as_tuple().exponent < -4
            ):
                raise InvalidOperation
            values["conversion_value"] = conversion_value
        except (InvalidOperation, ValueError):
            errors.append(
                "Conversion value must be positive and have no more than 4 decimal places."
            )
    else:
        values["description"] = form.get("description", "").strip()
        if len(values["description"]) > 2000:
            errors.append("Description must be 2,000 characters or fewer.")
        if catalog_type == "classification":
            raw_category_ids = form.getlist("category_ids")
            category_ids = []
            for raw_category_id in raw_category_ids:
                try:
                    category_id = int(raw_category_id)
                except ValueError:
                    errors.append("Choose valid categories.")
                    continue
                if category_id <= 0:
                    errors.append("Choose valid categories.")
                    continue
                if category_id not in category_ids:
                    category_ids.append(category_id)
            if not category_ids:
                errors.append("Select one or more categories.")
            elif len(category_ids) != len(raw_category_ids):
                errors.append("Choose valid categories.")
            else:
                owned_category_count = db.session.scalar(
                    db.select(func.count(Category.category_id)).where(
                        Category.owner_id == owner_id,
                        Category.category_id.in_(category_ids),
                    )
                ) or 0
                if owned_category_count != len(category_ids):
                    errors.append("Choose categories that belong to your store.")
            values["category_ids"] = category_ids
        if catalog_type == "category":
            remove_image = form.get("remove_image", "0")
            if remove_image not in {"0", "1"}:
                errors.append("Choose a valid category image action.")
            image_upload, image_error = _validate_category_image()
            if image_error:
                errors.append(image_error)
            values["image_url"] = (
                item.image_url
                if item and remove_image == "0"
                else None
            )
            values["_image_upload"] = image_upload

    if values["name"]:
        name_column = getattr(model, name_attribute)
        id_column = getattr(model, id_attribute)
        duplicate_query = db.select(id_column).where(
            func.lower(name_column) == values["name"].lower()
        )
        if catalog_type == "category":
            duplicate_query = duplicate_query.where(Category.owner_id == owner_id)
        if item is not None:
            item_id = getattr(item, id_attribute)
            duplicate_query = duplicate_query.where(id_column != item_id)
        if db.session.scalar(duplicate_query) is not None:
            errors.append(f"A {label.lower()} with this name already exists.")

    return values, errors


def _managed_catalog_item_or_404(catalog_type, item_id, owner_id):
    model, id_attribute, _, _ = _managed_catalog_type(catalog_type)
    id_column = getattr(model, id_attribute)
    query = db.select(model).where(id_column == item_id)
    if catalog_type == "category":
        query = query.where(Category.owner_id == owner_id)
    item = db.session.scalar(query)
    if item is None:
        abort(404)
    return item


def _catalog_modal_from_query(owner_id):
    for catalog_type in MANAGED_CATALOG_TYPES:
        if request.args.get(f"add_{catalog_type}") == "1":
            return catalog_type, None
        item_id = request.args.get(f"edit_{catalog_type}", type=int)
        if item_id is not None:
            return (
                catalog_type,
                _managed_catalog_item_or_404(catalog_type, item_id, owner_id),
            )
    return None, None


def _save_managed_catalog_item(catalog_type, owner_id, item, values):
    if item is None:
        model, _, _, _ = _managed_catalog_type(catalog_type)
        item = model(owner_id=owner_id) if catalog_type == "category" else model()

    selected_category_ids = (
        values.pop("category_ids", [])
        if catalog_type == "classification"
        else None
    )
    field_map = {
        "category": {
            "name": "category_name",
            "description": "description",
            "image_url": "image_url",
            "status": "status",
        },
        "unit": {
            "name": "unit_name",
            "abbreviation": "abbreviation",
            "measurement_type": "measurement_type",
            "conversion_value": "conversion_value",
            "status": "status",
        },
        "classification": {
            "name": "classification_name",
            "description": "description",
            "status": "status",
        },
    }
    for form_field, model_field in field_map[catalog_type].items():
        setattr(item, model_field, values[form_field])
    if catalog_type == "classification":
        other_owner_categories = [
            category for category in item.categories
            if category.owner_id != owner_id
        ]
        selected_categories = db.session.scalars(
            db.select(Category).where(
                Category.owner_id == owner_id,
                Category.category_id.in_(selected_category_ids),
            )
        ).all()
        item.categories = other_owner_categories + selected_categories
    db.session.add(item)
    db.session.commit()


@owner_bp.get("/categories")
@login_required
def categories():
    owner_id = _require_approved_owner()
    category_search = request.args.get("q", "").strip()[:100]
    modal_catalog_type, modal_item = _catalog_modal_from_query(owner_id)
    return _render_categories_page(
        owner_id,
        category_search=category_search,
        modal_catalog_type=modal_catalog_type,
        modal_item=modal_item,
    )


def _render_categories_page(
    owner_id,
    category_search="",
    modal_catalog_type=None,
    modal_item=None,
    form_values=None,
    errors=None,
    status=200,
):
    if modal_catalog_type is None:
        modal_catalog_type, modal_item = _catalog_modal_from_query(owner_id)

    category_query = db.select(Category).where(Category.owner_id == owner_id)
    if category_search:
        escaped_search = (
            category_search.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        category_query = category_query.where(
            Category.category_name.ilike(f"%{escaped_search}%", escape="\\")
        )
    categories = db.session.scalars(
        category_query.order_by(Category.category_name)
    ).all()
    active_category_count = db.session.scalar(
        db.select(func.count(Category.category_id)).where(
            Category.owner_id == owner_id,
            Category.status == "active",
        )
    ) or 0
    category_listing_counts = dict(
        db.session.execute(
            db.select(Product.category_id, func.count(Product.product_id))
            .where(
                Product.owner_id == owner_id,
                Product.product_status == "active",
                Product.category_id.is_not(None),
            )
            .group_by(Product.category_id)
        ).all()
    )
    measurement_units = db.session.scalars(
        db.select(MeasurementUnit).order_by(
            MeasurementUnit.status,
            MeasurementUnit.unit_name,
        )
    ).all()
    classifications = db.session.scalars(
        db.select(Classification).order_by(
            Classification.status,
            Classification.classification_name,
        )
    ).all()
    classification_listing_counts = dict(
        db.session.execute(
            db.select(Product.classification_id, func.count(Product.product_id))
            .where(
                Product.owner_id == owner_id,
                Product.product_status == "active",
                Product.classification_id.is_not(None),
            )
            .group_by(Product.classification_id)
        ).all()
    )
    category_return_url = url_for(
        "owner.categories",
        q=category_search or None,
    )
    classification_category_options = db.session.scalars(
        db.select(Category)
        .where(Category.owner_id == owner_id)
        .order_by(Category.category_name)
    ).all()
    catalog_dialogs = {}
    for catalog_type in MANAGED_CATALOG_TYPES:
        item = modal_item if modal_catalog_type == catalog_type else None
        item_id = (
            getattr(item, MANAGED_CATALOG_TYPES[catalog_type][1])
            if item is not None
            else None
        )
        if item_id is None:
            form_action = url_for(
                "owner.catalog_item_create",
                catalog_type=catalog_type,
                q=category_search or None,
            )
        else:
            form_action = url_for(
                "owner.catalog_item_edit",
                catalog_type=catalog_type,
                item_id=item_id,
                q=category_search or None,
            )
        listing_count = 0
        if catalog_type == "category" and item is not None:
            listing_count = db.session.scalar(
                db.select(func.count(Product.product_id)).where(
                    Product.owner_id == owner_id,
                    Product.category_id == item.category_id,
                    Product.product_status == "active",
                )
            ) or 0
        if catalog_type == "classification":
            if modal_catalog_type == catalog_type and form_values is not None:
                selected_category_ids = form_values.getlist("category_ids")
            else:
                selected_category_ids = [
                    str(category.category_id)
                    for category in item.categories
                    if category.owner_id == owner_id
                ] if item is not None else []
            selected_category_names = [
                category.category_name
                for category in classification_category_options
                if str(category.category_id) in selected_category_ids
            ]
        else:
            selected_category_ids = []
            selected_category_names = []
        catalog_dialogs[catalog_type] = {
            "item": item,
            "values": (
                form_values
                if modal_catalog_type == catalog_type and form_values is not None
                else _managed_catalog_values(catalog_type, item)
            ),
            "errors": errors or [] if modal_catalog_type == catalog_type else [],
            "action": form_action,
            "auto_open": modal_catalog_type == catalog_type,
            "listing_count": listing_count,
            "selected_category_ids": selected_category_ids,
            "selected_category_names": selected_category_names,
        }
    return (
        render_template(
            "owner/categories.html",
            current_year=datetime.now(timezone.utc).year,
            pending_quotations_count=db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            ) or 0,
            categories=categories,
            category_search=category_search,
            active_category_count=active_category_count,
            category_listing_counts=category_listing_counts,
            measurement_units=measurement_units,
            classifications=classifications,
            classification_listing_counts=classification_listing_counts,
            classification_category_options=classification_category_options,
            category_dialog=catalog_dialogs["category"],
            unit_dialog=catalog_dialogs["unit"],
            classification_dialog=catalog_dialogs["classification"],
            category_return_url=category_return_url,
            search_term="",
        ),
        status,
    )


@owner_bp.route("/catalog/<string:catalog_type>/new", methods=["GET", "POST"])
@login_required
def catalog_item_create(catalog_type):
    owner_id = _require_approved_owner()
    _managed_catalog_type(catalog_type)
    if request.method == "POST":
        values, errors = _validate_managed_catalog_form(catalog_type, owner_id)
        if errors:
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                form_values=request.form,
                errors=errors,
                status=400,
            )
        image_upload = values.pop("_image_upload", None)
        image_url = (
            _save_category_image(image_upload)
            if catalog_type == "category" and image_upload
            else None
        )
        if catalog_type == "category":
            values["image_url"] = image_url
        try:
            _save_managed_catalog_item(catalog_type, owner_id, None, values)
        except IntegrityError:
            db.session.rollback()
            _cleanup_category_image(image_url, owner_id)
            current_app.logger.warning(
                "Duplicate catalog item rejected | owner_id=%s catalog_type=%s",
                owner_id,
                catalog_type,
            )
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                form_values=request.form,
                errors=[
                    f"A {_managed_catalog_type(catalog_type)[3].lower()} "
                    "with this name already exists."
                ],
                status=400,
            )
        except SQLAlchemyError:
            db.session.rollback()
            _cleanup_category_image(image_url, owner_id)
            current_app.logger.exception(
                "Catalog item creation failed | owner_id=%s catalog_type=%s",
                owner_id,
                catalog_type,
            )
            raise
        flash(f"{_managed_catalog_type(catalog_type)[3]} added.", "success")
        return redirect(url_for("owner.categories"))
    return redirect(
        url_for(
            "owner.categories",
            **{f"add_{catalog_type}": 1},
            q=request.args.get("q") or None,
        )
    )


@owner_bp.route(
    "/catalog/<string:catalog_type>/<int:item_id>/edit",
    methods=["GET", "POST"],
)
@login_required
def catalog_item_edit(catalog_type, item_id):
    owner_id = _require_approved_owner()
    _managed_catalog_type(catalog_type)
    item = _managed_catalog_item_or_404(catalog_type, item_id, owner_id)
    if request.method == "POST":
        values, errors = _validate_managed_catalog_form(
            catalog_type,
            owner_id,
            item,
        )
        if errors:
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                modal_item=item,
                form_values=request.form,
                errors=errors,
                status=400,
            )
        image_upload = values.pop("_image_upload", None)
        previous_image_url = item.image_url if catalog_type == "category" else None
        image_url = (
            _save_category_image(image_upload)
            if catalog_type == "category" and image_upload
            else values.get("image_url")
        )
        if catalog_type == "category":
            values["image_url"] = image_url
        try:
            _save_managed_catalog_item(catalog_type, owner_id, item, values)
        except IntegrityError:
            db.session.rollback()
            if image_upload:
                _cleanup_category_image(image_url, owner_id, item_id)
            current_app.logger.warning(
                "Duplicate catalog item rejected | owner_id=%s catalog_type=%s item_id=%s",
                owner_id,
                catalog_type,
                item_id,
            )
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                modal_item=item,
                form_values=request.form,
                errors=[
                    f"A {_managed_catalog_type(catalog_type)[3].lower()} "
                    "with this name already exists."
                ],
                status=400,
            )
        except SQLAlchemyError:
            db.session.rollback()
            if image_upload:
                _cleanup_category_image(image_url, owner_id, item_id)
            current_app.logger.exception(
                "Catalog item update failed | owner_id=%s catalog_type=%s item_id=%s",
                owner_id,
                catalog_type,
                item_id,
            )
            raise
        if (
            catalog_type == "category"
            and previous_image_url
            and previous_image_url != image_url
        ):
            _cleanup_category_image(previous_image_url, owner_id, item_id)
        flash(f"{_managed_catalog_type(catalog_type)[3]} updated.", "success")
        return redirect(url_for("owner.categories"))
    return redirect(
        url_for(
            "owner.categories",
            **{f"edit_{catalog_type}": item_id},
            q=request.args.get("q") or None,
        )
    )
