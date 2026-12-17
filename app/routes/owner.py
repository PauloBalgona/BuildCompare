import csv
import json
import os
from datetime import UTC, date, datetime, timedelta, timezone
from datetime import time as datetime_time
from decimal import Decimal, InvalidOperation
from email.utils import parseaddr
from io import StringIO
from math import ceil, isfinite
from uuid import uuid4

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required
from PIL import Image, UnidentifiedImageError
from sqlalchemy import and_, case, func, or_, union
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload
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
    DeliveryItem,
    Driver,
    Order,
    OrderItem,
    Payment,
    Quotation,
    QuotationItem,
    WalkInSale,
    WalkInSaleItem,
)
from app.models.product import Product
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.realtime import publish_delivery_status
from app.services import product_image_storage
from app.services.delivery_routing import DeliveryRoutingError, geocode_address
from app.services.delivery_tracking import fresh_driver_location
from app.utils.email import send_platform_email
from app.utils.password_validation import validate_strong_password
from app.utils.team_invites import generate_team_invite_token
from app.utils.team_permissions import (
    DELIVERY_PERMISSION_KEYS,
    STAFF_PERMISSION_KEYS,
    TEAM_PERMISSION_DESCRIPTIONS,
    TEAM_PERMISSION_LABELS,
    default_team_permissions,
    has_team_permission,
    team_permissions_for,
)

owner_bp = Blueprint("owner", __name__, url_prefix="/owner")


@owner_bp.app_errorhandler(403)
def handle_disabled_staff_permission(error):
    if not getattr(g, "disabled_staff_permission", None):
        return error
    flash(
        "Your access to this section was updated. Choose an available feature from your workspace.",
        "warning",
    )
    return redirect(url_for("owner.team_workspace"))


PRODUCT_PAGE_SIZE = 7
PRICE_PREVIEW_SIZE = 5
PRICE_PAGE_SIZE = 10
INVENTORY_PREVIEW_SIZE = 5
INVENTORY_PAGE_SIZE = 10
ORDER_PREVIEW_SIZE = 5
ORDER_PAGE_SIZE = 10
PAYMENT_PREVIEW_SIZE = 5
PAYMENT_PAGE_SIZE = 10
DELIVERY_PREVIEW_SIZE = 10
DELIVERY_PAGE_SIZE = 10
QUOTATION_PREVIEW_SIZE = 6
QUOTATION_PAGE_SIZE = 10
PAYMENT_STATUS_LABELS = {
    "awaiting_payment": "Awaiting payment",
    "paid": "Paid",
    "partial": "Partial",
    "failed": "Failed",
}
DELIVERY_STATUS_LABELS = {
    "scheduled": "Scheduled",
    "out_for_delivery": "Out for delivery",
    "delivered": "Delivered",
    "cancelled": "Cancelled",
}
PAYMENT_METHOD_LABELS = {
    "cod": "COD",
    "cash": "Cash",
    "gcash": "GCash",
    "maya": "Maya",
    "card": "Card",
    "bank_transfer": "Bank transfer",
}
WALK_IN_PREVIEW_SIZE = 5
WALK_IN_PAGE_SIZE = 10
WALK_IN_PAYMENT_METHODS = ("cash", "gcash", "maya", "card", "bank_transfer")
MAX_WALK_IN_AMOUNT = Decimal("9999999999.99")
REPORT_TIMEZONE = timezone(timedelta(hours=8))
ORDER_STATUS_LABELS = {
    "to_process": "To process",
    "preparing": "Preparing",
    "out_for_delivery": "Out for delivery",
    "delivered": "Completed",
    "cancelled": "Cancelled",
}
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
MAX_STORE_IMAGE_SIZE = 5 * 1024 * 1024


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


def _require_approved_store_staff(permission=None):
    if current_user.role == UserRole.OWNER.value:
        return _require_approved_owner()
    if (
        not current_user.is_authenticated
        or current_user.role != UserRole.STAFF.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or current_user.owner_id is None
    ):
        abort(403)

    owner = db.session.scalar(
        db.select(User).where(
            User.id == current_user.owner_id,
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        )
    )
    if owner is None:
        abort(403)
    if permission and not has_team_permission(current_user, permission):
        g.disabled_staff_permission = permission
        abort(403)
    return owner.id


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
            if values["category_id"] is None:
                errors.append("Choose a category before selecting a classification.")
            else:
                classification_exists = db.session.scalar(
                    db.select(Classification.classification_id).where(
                        Classification.classification_id == classification_id,
                        Classification.status == "active",
                        Classification.categories.any(
                            Category.category_id == values["category_id"]
                        ),
                    )
                )
                if classification_exists is None:
                    errors.append(
                        "Choose a classification assigned to the selected category."
                    )
                else:
                    values["classification_id"] = classification_id

    unit_value = form.get("measurement_unit_id", "").strip()
    if unit_value:
        try:
            unit_id = int(unit_value)
        except ValueError:
            errors.append("Choose a valid measurement unit.")
        else:
            if values["category_id"] is None:
                errors.append("Choose a category before selecting a measurement unit.")
            else:
                unit_exists = db.session.scalar(
                    db.select(MeasurementUnit.unit_id).where(
                        MeasurementUnit.unit_id == unit_id,
                        MeasurementUnit.status == "active",
                        MeasurementUnit.categories.any(
                            Category.category_id == values["category_id"]
                        ),
                    )
                )
                if unit_exists is None:
                    errors.append(
                        "Choose a measurement unit assigned to the selected category."
                    )
                else:
                    values["measurement_unit_id"] = unit_id
    elif values["category_id"] is not None and db.session.scalar(
        db.select(MeasurementUnit.unit_id)
        .where(
            MeasurementUnit.status == "active",
            MeasurementUnit.categories.any(
                Category.category_id == values["category_id"]
            ),
        )
        .limit(1)
    ) is not None:
        errors.append("Choose a measurement unit assigned to the selected category.")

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
            if quantity < 0 or quantity > 2_147_483_647:
                raise ValueError
            values[field] = quantity
        except ValueError:
            errors.append(
                f"{label} must be a whole number between 0 and 2,147,483,647."
            )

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

    if values["product_name"] and values["specification"]:
        duplicate_product_query = db.select(Product.product_id).where(
            Product.owner_id == owner_id,
            func.lower(Product.product_name) == values["product_name"].lower(),
            func.lower(func.coalesce(Product.brand, ""))
            == values["brand"].lower(),
            func.lower(Product.specification) == values["specification"].lower(),
            (
                Product.category_id.is_(None)
                if values["category_id"] is None
                else Product.category_id == values["category_id"]
            ),
            (
                Product.classification_id.is_(None)
                if values["classification_id"] is None
                else Product.classification_id == values["classification_id"]
            ),
            (
                Product.measurement_unit_id.is_(None)
                if values["measurement_unit_id"] is None
                else Product.measurement_unit_id == values["measurement_unit_id"]
            ),
        )
        if product is not None:
            duplicate_product_query = duplicate_product_query.where(
                Product.product_id != product.product_id
            )
        if db.session.scalar(duplicate_product_query) is not None:
            errors.append(
                "A product with the same name, brand, specification, category, "
                "classification, and measurement unit already exists."
            )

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
    return product_image_storage.upload_product_image(image)


def _delete_product_image(image_url):
    if product_image_storage.is_supabase_product_image(image_url):
        product_image_storage.delete_product_image(image_url)
        return
    if not image_url or not image_url.startswith("uploads/products/"):
        return
    upload_folder = os.path.join(current_app.static_folder, "uploads", "products")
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
    except (OSError, product_image_storage.ProductImageStorageError):
        current_app.logger.exception(
            "Could not remove product image | owner_id=%s product_id=%s",
            owner_id,
            product_id,
        )


def _validate_image_upload(field_name, label, max_size, accepted_formats):
    image = request.files.get(field_name)
    if image is None or not image.filename:
        return None, None

    filename = secure_filename(image.filename)
    extension = os.path.splitext(filename)[1].lower()
    expected_format = accepted_formats.get(extension)
    if expected_format is None:
        return None, f"{label} image must be a JPG or PNG file."

    image.stream.seek(0, os.SEEK_END)
    file_size = image.stream.tell()
    image.stream.seek(0)
    if file_size <= 0 or file_size > max_size:
        max_size_mb = max_size // (1024 * 1024)
        return (
            None,
            f"{label} image must be larger than 0 bytes and no more than "
            f"{max_size_mb} MB.",
        )

    try:
        with Image.open(image.stream) as opened_image:
            if opened_image.format != expected_format:
                return (
                    None,
                    f"{label} image content does not match its file extension.",
                )
            width, height = opened_image.size
            if width < 1 or height < 1 or width * height > 25_000_000:
                return None, f"{label} image dimensions are too large."
            opened_image.verify()
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError):
        return None, f"{label} image is invalid or could not be read."
    finally:
        image.stream.seek(0)

    return image, None


def _validate_category_image():
    return _validate_image_upload(
        "image",
        "Category",
        MAX_CATEGORY_IMAGE_SIZE,
        CATEGORY_IMAGE_FORMATS,
    )


def _validate_store_image():
    return _validate_image_upload(
        "store_image",
        "Store",
        MAX_STORE_IMAGE_SIZE,
        CATEGORY_IMAGE_FORMATS,
    )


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


def _save_store_image(image):
    extension = os.path.splitext(secure_filename(image.filename))[1].lower()
    stored_name = f"{uuid4().hex}{extension}"
    upload_folder = current_app.config.get(
        "STORE_IMAGE_UPLOAD_FOLDER",
        os.path.join(current_app.static_folder, "uploads", "stores"),
    )
    os.makedirs(upload_folder, exist_ok=True)
    image_path = os.path.join(upload_folder, stored_name)
    try:
        image.save(image_path)
    except OSError:
        try:
            os.remove(image_path)
        except FileNotFoundError:
            pass
        raise
    return f"uploads/stores/{stored_name}"


def _delete_store_image(image_url):
    if not image_url or not image_url.startswith("uploads/stores/"):
        return
    upload_folder = current_app.config.get(
        "STORE_IMAGE_UPLOAD_FOLDER",
        os.path.join(current_app.static_folder, "uploads", "stores"),
    )
    image_path = os.path.join(upload_folder, os.path.basename(image_url))
    try:
        os.remove(image_path)
    except FileNotFoundError:
        pass


def _cleanup_store_image(image_url, owner_id):
    if not image_url:
        return
    try:
        _delete_store_image(image_url)
    except OSError:
        current_app.logger.exception(
            "Could not remove store image | owner_id=%s",
            owner_id,
        )


def _generate_product_sku(owner_id):
    return f"BC-{owner_id}-{uuid4().hex.upper()}"


def _generate_quotation_number(owner_id):
    return f"Q-{owner_id}-{uuid4().hex[:16].upper()}"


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
    category_ids = [category.category_id for category in categories]
    if category_ids:
        measurement_units = db.session.scalars(
            db.select(MeasurementUnit)
            .options(selectinload(MeasurementUnit.categories))
            .where(
                MeasurementUnit.status == "active",
                MeasurementUnit.categories.any(
                    Category.category_id.in_(category_ids)
                ),
            )
            .order_by(MeasurementUnit.unit_name)
        ).all()
        classifications = db.session.scalars(
            db.select(Classification)
            .options(selectinload(Classification.categories))
            .where(
                Classification.status == "active",
                Classification.categories.any(
                    Category.category_id.in_(category_ids)
                ),
            )
            .order_by(Classification.classification_name)
        ).all()
    else:
        measurement_units = []
        classifications = []
    measurement_unit_category_ids = {
        unit.unit_id: [
            str(category.category_id)
            for category in unit.categories
            if category.owner_id == owner_id and category.status == "active"
        ]
        for unit in measurement_units
    }
    classification_category_ids = {
        classification.classification_id: [
            str(category.category_id)
            for category in classification.categories
            if category.owner_id == owner_id and category.status == "active"
        ]
        for classification in classifications
    }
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
            "staff/product_form.html",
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
            classification_category_ids=classification_category_ids,
            measurement_unit_category_ids=measurement_unit_category_ids,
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
            Payment.status.in_(("paid", "partial")),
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
            Payment.status.in_(("paid", "partial")),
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


@owner_bp.route("/account-settings", methods=["GET", "POST"])
@login_required
def account_settings():
    owner_id = _require_approved_owner()
    form_values = {
        "first_name": current_user.first_name,
        "last_name": current_user.last_name,
        "phone": current_user.phone or "",
    }
    errors = []
    error_action = ""

    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "profile":
            error_action = action
            form_values = {
                "first_name": request.form.get("first_name", "").strip(),
                "last_name": request.form.get("last_name", "").strip(),
                "phone": request.form.get("phone", "").strip(),
            }
            if not form_values["first_name"] or len(form_values["first_name"]) > 100:
                errors.append("First name is required and must be 100 characters or fewer.")
            if not form_values["last_name"] or len(form_values["last_name"]) > 100:
                errors.append("Last name is required and must be 100 characters or fewer.")
            if len(form_values["phone"]) > 30:
                errors.append("Phone number must be 30 characters or fewer.")

            if not errors:
                current_user.first_name = form_values["first_name"]
                current_user.last_name = form_values["last_name"]
                current_user.phone = form_values["phone"] or None
                try:
                    db.session.commit()
                except SQLAlchemyError:
                    db.session.rollback()
                    current_app.logger.exception(
                        "Owner account profile update failed | user_id=%s",
                        owner_id,
                    )
                    raise
                flash("Your account details were updated.", "success")
                return redirect(url_for("owner.account_settings"))
        elif action == "password":
            error_action = action
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")
            if not all((current_password, new_password, confirm_password)):
                errors.append("Complete all password fields to change your password.")
            elif not current_user.check_password(current_password):
                errors.append("Your current password is incorrect.")
            else:
                password_error = validate_strong_password(new_password)
                if password_error:
                    errors.append(password_error)
                elif new_password != confirm_password:
                    errors.append("New passwords do not match.")

            if not errors:
                current_user.set_password(new_password)
                current_user.auth_version += 1
                try:
                    db.session.commit()
                except SQLAlchemyError:
                    db.session.rollback()
                    current_app.logger.exception(
                        "Owner account password update failed | user_id=%s",
                        owner_id,
                    )
                    raise
                session["_auth_version"] = current_user.auth_version
                session["_user_id"] = current_user.get_id()
                flash("Your password was updated.", "success")
                return redirect(url_for("owner.account_settings", _anchor="password-security"))
        else:
            abort(400, description="Choose a valid account settings action.")

    return render_template(
        "owner/account_settings.html",
        **_owner_layout_context(owner_id),
        form_values=form_values,
        errors=errors,
        error_action=error_action,
    ), 400 if errors else 200


def _team_account_status(user):
    if user.role == UserRole.OWNER.value:
        return "Active"
    if user.account_status == AccountStatus.PENDING.value:
        return "Invited"
    return "Active" if user.is_active else "Inactive"


def _render_team_access_page(
    owner_id,
    *,
    active_filter="all",
    search_term="",
    create_open=False,
    invite_values=None,
    errors=None,
    status=200,
):
    owner = db.session.get(User, owner_id)
    members = db.session.scalars(
        db.select(User)
        .where(
            User.owner_id == owner_id,
            User.role.in_((UserRole.STAFF.value, UserRole.DELIVERY.value)),
        )
        .order_by(User.first_name, User.last_name, User.id)
    ).all()
    accounts = [owner, *members]
    account_rows = [
        {
            "user": account,
            "status": _team_account_status(account),
            "is_owner": account.id == owner_id,
        }
        for account in accounts
    ]
    counts = {
        "all": len(account_rows),
        "staff": sum(row["user"].role == UserRole.STAFF.value for row in account_rows),
        "delivery": sum(
            row["user"].role == UserRole.DELIVERY.value for row in account_rows
        ),
        "invited": sum(row["status"] == "Invited" for row in account_rows),
        "active": sum(row["status"] == "Active" for row in account_rows),
    }
    if active_filter == "staff":
        account_rows = [
            row for row in account_rows if row["user"].role == UserRole.STAFF.value
        ]
    elif active_filter == "delivery":
        account_rows = [
            row for row in account_rows if row["user"].role == UserRole.DELIVERY.value
        ]
    elif active_filter == "invited":
        account_rows = [row for row in account_rows if row["status"] == "Invited"]

    if search_term:
        normalized_term = search_term.casefold()
        account_rows = [
            row
            for row in account_rows
            if normalized_term
            in " ".join(
                (
                    row["user"].full_name,
                    row["user"].email,
                    row["user"].role,
                )
            ).casefold()
        ]

    return (
        render_template(
            "owner/team_access.html",
            **_owner_layout_context(owner_id),
            accounts=account_rows,
            counts=counts,
            active_filter=active_filter,
            search_term=search_term,
            create_open=create_open,
            invite_values=invite_values
            or {"first_name": "", "last_name": "", "email": "", "phone": "", "role": "staff"},
            form_errors=errors or [],
        ),
        status,
    )


def _send_team_invitation(user, owner):
    token = generate_team_invite_token(
        current_app.config["SECRET_KEY"],
        user.id,
        owner.id,
        user.auth_version,
    )
    invite_link = url_for(
        "auth.accept_team_invitation",
        token=token,
        _external=True,
    )
    role_label = "staff" if user.role == UserRole.STAFF.value else "delivery driver"
    store_name = owner.store_name or owner.full_name
    text_body = (
        f"Hi {user.first_name},\n\n"
        f"{owner.full_name} invited you to join {store_name} on BuildCompare "
        f"as a {role_label}.\n\n"
        f"Set your password and activate your account using this link "
        f"(valid for 7 days):\n{invite_link}\n\n"
        "If you were not expecting this invitation, you can ignore this email."
    )
    html_body = render_template(
        "emails/team_invitation.html",
        user=user,
        owner=owner,
        store_name=store_name,
        role_label=role_label,
        invite_link=invite_link,
    )
    return send_platform_email(
        user.email,
        f"Invitation to join {store_name} on BuildCompare",
        text_body,
        html_body,
    )


@owner_bp.route("/team", methods=["GET", "POST"])
@login_required
def team_access():
    owner_id = _require_approved_owner()
    active_filter = request.args.get("filter", "all").strip().lower()
    if active_filter not in {"all", "staff", "delivery", "invited"}:
        abort(400)
    search_term = request.args.get("q", "").strip()[:100]

    if request.method == "POST":
        invite_values = {
            "first_name": request.form.get("first_name", "").strip(),
            "last_name": request.form.get("last_name", "").strip(),
            "email": request.form.get("email", "").strip().lower(),
            "phone": request.form.get("phone", "").strip(),
            "role": request.form.get("role", "").strip().lower(),
        }
        errors = []
        if not invite_values["first_name"] or len(invite_values["first_name"]) > 100:
            errors.append("First name is required and must be 100 characters or fewer.")
        if not invite_values["last_name"] or len(invite_values["last_name"]) > 100:
            errors.append("Last name is required and must be 100 characters or fewer.")
        parsed_email = parseaddr(invite_values["email"])[1]
        if (
            not invite_values["email"]
            or len(invite_values["email"]) > 255
            or parsed_email.casefold() != invite_values["email"].casefold()
            or "@" not in invite_values["email"]
        ):
            errors.append("Enter a valid email address.")
        if len(invite_values["phone"]) > 30:
            errors.append("Phone number must be 30 characters or fewer.")
        if invite_values["role"] not in {
            UserRole.STAFF.value,
            UserRole.DELIVERY.value,
        }:
            errors.append("Choose Staff or Delivery driver.")
        if not errors and db.session.scalar(
            db.select(User.id).where(User.email == invite_values["email"])
        ):
            errors.append("An account already exists with that email address.")

        if errors:
            return _render_team_access_page(
                owner_id,
                active_filter=active_filter,
                search_term=search_term,
                create_open=True,
                invite_values=invite_values,
                errors=errors,
                status=400,
            )

        member = User(
            first_name=invite_values["first_name"],
            last_name=invite_values["last_name"],
            email=invite_values["email"],
            phone=invite_values["phone"] or None,
            role=invite_values["role"],
            account_status=AccountStatus.PENDING.value,
            owner_id=owner_id,
            is_active=False,
            team_permissions=default_team_permissions(invite_values["role"]),
        )
        member.set_password(uuid4().hex)
        db.session.add(member)
        try:
            db.session.flush()
            if member.role == UserRole.DELIVERY.value:
                db.session.add(
                    Driver(
                        owner_id=owner_id,
                        user_id=member.id,
                        driver_name=member.full_name,
                        phone_number=member.phone,
                    )
                )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return _render_team_access_page(
                owner_id,
                active_filter=active_filter,
                search_term=search_term,
                create_open=True,
                invite_values=invite_values,
                errors=["An account already exists with that email address."],
                status=409,
            )
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Team invitation account creation failed | owner_id=%s",
                owner_id,
            )
            raise

        owner = db.session.get(User, owner_id)
        if _send_team_invitation(member, owner):
            flash(f"Invitation sent to {member.email}.", "success")
        else:
            flash(
                f"The account for {member.email} was created, but the invitation email could not be sent. Check email settings and resend the invite.",
                "warning",
            )
        return redirect(url_for("owner.team_access", filter=active_filter))

    return _render_team_access_page(
        owner_id,
        active_filter=active_filter,
        search_term=search_term,
        create_open=request.args.get("create") == "1",
    )


@owner_bp.route("/team/<int:member_id>", methods=["GET", "POST"])
@login_required
def team_member_manage(member_id):
    owner_id = _require_approved_owner()
    member = db.session.scalar(
        db.select(User).where(
            User.id == member_id,
            User.owner_id == owner_id,
            User.role.in_((UserRole.STAFF.value, UserRole.DELIVERY.value)),
        )
    )
    if member is None:
        abort(404)

    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "change_role":
            role = request.form.get("role", "").strip().lower()
            if role not in {UserRole.STAFF.value, UserRole.DELIVERY.value}:
                flash("Choose Staff or Delivery driver.", "danger")
                return redirect(url_for("owner.team_member_manage", member_id=member.id))
            if role == UserRole.STAFF.value and member.role == UserRole.DELIVERY.value:
                driver = db.session.scalar(
                    db.select(Driver).where(Driver.user_id == member.id)
                )
                if driver and db.session.scalar(
                    db.select(Delivery.delivery_id).where(
                        Delivery.driver_id == driver.driver_id,
                        Delivery.status.in_(("scheduled", "out_for_delivery")),
                    ).limit(1)
                ):
                    flash(
                        "Reassign or complete this driver's active deliveries before changing their role.",
                        "warning",
                    )
                    return redirect(
                        url_for("owner.team_member_manage", member_id=member.id)
                    )
                if driver:
                    driver.availability_status = "offline"
            member.role = role
            member.team_permissions = default_team_permissions(role)
            member.auth_version += 1
            if role == UserRole.DELIVERY.value:
                driver = db.session.scalar(
                    db.select(Driver).where(Driver.user_id == member.id)
                )
                if driver is None:
                    db.session.add(
                        Driver(
                            owner_id=owner_id,
                            user_id=member.id,
                            driver_name=member.full_name,
                            phone_number=member.phone,
                        )
                    )
                elif driver.availability_status == "offline":
                    driver.availability_status = "available"
        elif action == "save_permissions":
            permission_keys = tuple(default_team_permissions(member.role))
            selected_permissions = set(request.form.getlist("permission"))
            if selected_permissions - set(permission_keys):
                abort(400)
            updated_permissions = {
                permission: permission in selected_permissions
                for permission in permission_keys
            }
            if team_permissions_for(member) != updated_permissions:
                member.auth_version += 1
            member.team_permissions = updated_permissions
        elif action in {"deactivate", "activate"}:
            if member.account_status != AccountStatus.APPROVED.value:
                flash("Pending invitations must be accepted before access can be changed.", "warning")
                return redirect(url_for("owner.team_member_manage", member_id=member.id))
            if action == "deactivate" and member.role == UserRole.DELIVERY.value:
                driver = db.session.scalar(
                    db.select(Driver).where(Driver.user_id == member.id)
                )
                if driver and db.session.scalar(
                    db.select(Delivery.delivery_id).where(
                        Delivery.driver_id == driver.driver_id,
                        Delivery.status.in_(("scheduled", "out_for_delivery")),
                    ).limit(1)
                ):
                    flash(
                        "Reassign or complete this driver's active deliveries before deactivating the account.",
                        "warning",
                    )
                    return redirect(
                        url_for("owner.team_member_manage", member_id=member.id)
                    )
                if driver:
                    driver.availability_status = "offline"
            member.is_active = action == "activate"
            if action == "deactivate":
                member.auth_version += 1
            if action == "activate" and member.role == UserRole.DELIVERY.value:
                driver = db.session.scalar(
                    db.select(Driver).where(Driver.user_id == member.id)
                )
                if driver and driver.availability_status == "offline":
                    driver.availability_status = "available"
        else:
            abort(400)

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Team member update failed | owner_id=%s member_id=%s action=%s",
                owner_id,
                member.id,
                action,
            )
            raise
        flash("Team member access updated.", "success")
        return redirect(url_for("owner.team_access"))

    permission_keys = (
        STAFF_PERMISSION_KEYS
        if member.role == UserRole.STAFF.value
        else DELIVERY_PERMISSION_KEYS
    )
    member_permissions = team_permissions_for(member)
    permission_rows = [
        {
            "key": permission,
            "label": TEAM_PERMISSION_LABELS[permission],
            "description": TEAM_PERMISSION_DESCRIPTIONS[permission],
            "enabled": permission in default_team_permissions(member.role),
            "checked": member_permissions.get(permission, False),
        }
        for permission in permission_keys
    ]
    return render_template(
        "owner/team_member_manage.html",
        **_owner_layout_context(owner_id),
        member=member,
        status_label=_team_account_status(member),
        permission_rows=permission_rows,
    )


@owner_bp.post("/team/<int:member_id>/resend")
@login_required
def team_member_resend_invite(member_id):
    owner_id = _require_approved_owner()
    member = db.session.scalar(
        db.select(User).where(
            User.id == member_id,
            User.owner_id == owner_id,
            User.role.in_((UserRole.STAFF.value, UserRole.DELIVERY.value)),
            User.account_status == AccountStatus.PENDING.value,
            User.is_active.is_(False),
        )
    )
    if member is None:
        abort(404)

    member.auth_version += 1
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Team invitation rotation failed | owner_id=%s member_id=%s",
            owner_id,
            member_id,
        )
        raise

    owner = db.session.get(User, owner_id)
    if _send_team_invitation(member, owner):
        flash(f"Invitation resent to {member.email}.", "success")
    else:
        flash(
            f"The invitation for {member.email} could not be sent. Check email settings and try again.",
            "warning",
        )
    return redirect(url_for("owner.team_access", filter="invited"))


def _staff_live_version(owner_id, member):
    if member.role == UserRole.OWNER.value:
        permissions = {
            "products": True,
            "inventory": True,
            "quotations": True,
            "orders": True,
            "walk_in_sales": True,
            "payments": True,
            "delivery_coordinations": True,
        }
    else:
        permissions = team_permissions_for(member)
    expressions = [
        db.select(User.updated_at).where(User.id == member.id).scalar_subquery(),
        db.select(User.role).where(User.id == member.id).scalar_subquery(),
        db.select(User.account_status).where(User.id == member.id).scalar_subquery(),
        db.select(User.is_active).where(User.id == member.id).scalar_subquery(),
    ]
    add_store_state = db.select(
        func.max(StoreDetails.updated_at)
    ).where(StoreDetails.owner_id == owner_id).scalar_subquery()
    expressions.append(add_store_state)

    def add_owner_model_state(
        model,
        primary_key,
        timestamp_column=None,
        extra_filter=None,
    ):
        state_columns = [
            func.count(primary_key),
            func.max(primary_key),
        ]
        if timestamp_column is not None:
            state_columns.append(func.max(timestamp_column))
        filters = [model.owner_id == owner_id]
        if extra_filter is not None:
            filters.append(extra_filter)
        aggregate = db.select(*state_columns).where(*filters).subquery()
        expressions.extend(
            db.select(aggregate.c[column_index]).scalar_subquery()
            for column_index in range(len(state_columns))
        )

    if permissions.get("products") or permissions.get("inventory"):
        add_owner_model_state(Product, Product.product_id, Product.updated_at)
    if member.role == UserRole.OWNER.value:
        add_owner_model_state(
            User,
            User.id,
            User.updated_at,
            and_(
                User.owner_id == owner_id,
                User.role.in_((UserRole.STAFF.value, UserRole.DELIVERY.value)),
            ),
        )
        add_owner_model_state(Category, Category.category_id, Category.updated_at)
        price_history_state = (
            db.select(
                func.count(PriceHistory.price_history_id),
                func.max(PriceHistory.price_history_id),
                func.max(PriceHistory.changed_at),
            )
            .join(Product, Product.product_id == PriceHistory.product_id)
            .where(Product.owner_id == owner_id)
            .subquery()
        )
        expressions.extend(
            db.select(price_history_state.c[column_index]).scalar_subquery()
            for column_index in range(3)
        )
    if permissions.get("orders"):
        add_owner_model_state(Order, Order.order_id, Order.updated_at)
    elif permissions.get("delivery_coordinations"):
        add_owner_model_state(
            Order,
            Order.order_id,
            Order.updated_at,
            Order.order_id.in_(
                db.select(Delivery.order_id).where(Delivery.owner_id == owner_id)
            ),
        )
    elif member.role == UserRole.DELIVERY.value and permissions.get("assigned_deliveries"):
        driver_id = db.session.scalar(
            db.select(Driver.driver_id).where(
                Driver.owner_id == owner_id,
                Driver.user_id == member.id,
            )
        )
        if driver_id is not None:
            add_owner_model_state(
                Order,
                Order.order_id,
                Order.updated_at,
                Order.order_id.in_(
                    db.select(Delivery.order_id).where(
                        Delivery.owner_id == owner_id,
                        Delivery.driver_id == driver_id,
                    )
                ),
            )

    if permissions.get("quotations"):
        add_owner_model_state(
            Quotation,
            Quotation.quotation_id,
            Quotation.updated_at,
        )
    if permissions.get("payments"):
        add_owner_model_state(Payment, Payment.payment_id, Payment.created_at)
    if permissions.get("delivery_coordinations"):
        add_owner_model_state(Delivery, Delivery.delivery_id, Delivery.updated_at)
        active_driver_filter = or_(
            Driver.user_id.is_(None),
            and_(
                User.role == UserRole.DELIVERY.value,
                User.account_status == AccountStatus.APPROVED.value,
                User.is_active.is_(True),
            ),
        )
        expressions.extend(
            db.select(func.count(Driver.driver_id))
            .outerjoin(User, Driver.user_id == User.id)
            .where(
                Driver.owner_id == owner_id,
                active_driver_filter,
                Driver.availability_status == status,
            )
            .scalar_subquery()
            for status in ("available", "on_delivery", "offline")
        )
    elif member.role == UserRole.DELIVERY.value and permissions.get("assigned_deliveries"):
        driver_id = db.session.scalar(
            db.select(Driver.driver_id).where(
                Driver.owner_id == owner_id,
                Driver.user_id == member.id,
            )
        )
        if driver_id is not None:
            add_owner_model_state(
                Delivery,
                Delivery.delivery_id,
                Delivery.updated_at,
                Delivery.driver_id == driver_id,
            )

    if permissions.get("inventory"):
        movement_state = (
            db.select(
                func.count(StockMovement.movement_id),
                func.max(StockMovement.movement_id),
                func.max(StockMovement.created_at),
            )
            .join(Product, Product.product_id == StockMovement.product_id)
            .where(Product.owner_id == owner_id)
            .subquery()
        )
        expressions.extend(
            db.select(movement_state.c[column_index]).scalar_subquery()
            for column_index in range(3)
        )

    if permissions.get("walk_in_sales"):
        add_owner_model_state(
            WalkInSale,
            WalkInSale.sale_id,
            WalkInSale.created_at,
        )
        expressions.extend(
            db.select(func.sum(column))
            .where(WalkInSale.owner_id == owner_id)
            .scalar_subquery()
            for column in (
                WalkInSale.total_amount,
                WalkInSale.amount_received,
                WalkInSale.change_due,
            )
        )
        sale_item_state = (
            db.select(
                func.count(WalkInSaleItem.sale_item_id),
                func.max(WalkInSaleItem.sale_item_id),
                func.sum(WalkInSaleItem.quantity),
                func.sum(WalkInSaleItem.line_total),
            )
            .join(WalkInSale, WalkInSale.sale_id == WalkInSaleItem.sale_id)
            .where(WalkInSale.owner_id == owner_id)
            .subquery()
        )
        expressions.extend(
            db.select(sale_item_state.c[column_index]).scalar_subquery()
            for column_index in range(4)
        )
        expressions.extend(
            db.select(
                func.sum(case((WalkInSale.status == status, 1), else_=0))
            )
            .where(WalkInSale.owner_id == owner_id)
            .scalar_subquery()
            for status in ("unsaved", "completed", "cancelled")
        )

    values = db.session.execute(db.select(*expressions)).one()
    serialized_values = [
        (
            value.isoformat()
            if hasattr(value, "isoformat")
            else str(value)
            if isinstance(value, Decimal)
            else value
        )
        for value in values
    ]
    return json.dumps(
        {
            "member": {
                "permissions": permissions,
                "name": member.full_name,
                "phone": member.phone,
                "updated_at": (
                    member.updated_at.isoformat() if member.updated_at else None
                ),
                "role": member.role,
                "account_status": member.account_status,
                "is_active": member.is_active,
            },
            "owner_data": serialized_values,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


@owner_bp.get("/team/live-state")
@login_required
def team_live_state():
    if current_user.role not in {UserRole.STAFF.value, UserRole.DELIVERY.value}:
        abort(403)
    owner_id = _require_approved_store_staff()
    return jsonify(version=_staff_live_version(owner_id, current_user))


@owner_bp.get("/live-state")
@login_required
def owner_live_state():
    owner_id = _require_approved_owner()
    return jsonify(version=_staff_live_version(owner_id, current_user))


@owner_bp.get("/team/workspace")
@login_required
def team_workspace():
    if current_user.role == UserRole.STAFF.value:
        owner_id = _require_approved_store_staff()
        permissions = team_permissions_for(current_user)
        search_term = request.args.get("q", "").strip()[:100]
        today = datetime.now(REPORT_TIMEZONE).date()
        today_start = datetime.combine(
            today,
            datetime_time.min,
            tzinfo=REPORT_TIMEZONE,
        ).astimezone(timezone.utc)
        tomorrow_start = today_start + timedelta(days=1)

        open_orders = []
        open_order_count = 0
        if permissions.get("orders"):
            order_query = db.select(Order).where(
                Order.owner_id == owner_id,
                Order.order_status.in_(Order.OPEN_STATUSES),
            )
            if search_term:
                escaped_search = (
                    search_term.replace("\\", "\\\\")
                    .replace("%", "\\%")
                    .replace("_", "\\_")
                )
                search_pattern = f"%{escaped_search}%"
                order_query = order_query.where(
                    or_(
                        Order.order_id.ilike(search_pattern, escape="\\"),
                        Order.customer_name.ilike(search_pattern, escape="\\"),
                    )
                )
            open_order_count = db.session.scalar(
                db.select(func.count(Order.order_id)).where(
                    Order.owner_id == owner_id,
                    Order.order_status.in_(Order.OPEN_STATUSES),
                )
            ) or 0
            open_orders = db.session.scalars(
                order_query.order_by(
                    Order.created_at.desc(),
                    Order.order_id.desc(),
                ).limit(5)
            ).all()

        low_stock_products = []
        low_stock_count = 0
        if permissions.get("inventory"):
            low_stock_filter = (
                Product.owner_id == owner_id,
                Product.product_status == "active",
                Product.stock_quantity <= Product.low_stock_threshold,
            )
            low_stock_count = db.session.scalar(
                db.select(func.count(Product.product_id)).where(*low_stock_filter)
            ) or 0
            low_stock_products = db.session.scalars(
                db.select(Product)
                .options(joinedload(Product.measurement_unit))
                .where(*low_stock_filter)
                .order_by(
                    Product.stock_quantity.asc(),
                    Product.product_name.asc(),
                )
                .limit(5)
            ).all()

        pending_quotations_count = (
            db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            )
            or 0
            if permissions.get("quotations")
            else 0
        )
        walk_in_sales_today = (
            db.session.scalar(
                db.select(func.count(WalkInSale.sale_id)).where(
                    WalkInSale.owner_id == owner_id,
                    WalkInSale.status == "completed",
                    WalkInSale.created_at >= today_start,
                    WalkInSale.created_at < tomorrow_start,
                )
            )
            or 0
            if permissions.get("walk_in_sales")
            else 0
        )
        payment_records_today = (
            db.session.scalar(
                db.select(func.count(Payment.payment_id)).where(
                    Payment.owner_id == owner_id,
                    Payment.created_at >= today_start,
                    Payment.created_at < tomorrow_start,
                )
            )
            or 0
            if permissions.get("payments")
            else 0
        )
        active_delivery_count = (
            db.session.scalar(
                db.select(func.count(Delivery.delivery_id)).where(
                    Delivery.owner_id == owner_id,
                    Delivery.status.in_(("scheduled", "out_for_delivery")),
                )
            )
            or 0
            if permissions.get("delivery_coordinations")
            else 0
        )
        store = db.session.scalar(
            db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
        )
        layout_context = {
            "current_year": datetime.now(UTC).year,
            "store": store,
            "staff_live_version": _staff_live_version(owner_id, current_user),
        }
        return render_template(
            "staff/team_workspace.html",
            **layout_context,
            role="staff",
            permissions=permissions,
            deliveries=[],
            search_term=search_term,
            dashboard_date=datetime.now(REPORT_TIMEZONE).strftime("%A, %d %B %Y"),
            dashboard_date_iso=datetime.now(REPORT_TIMEZONE).date().isoformat(),
            open_order_count=open_order_count,
            open_orders=open_orders,
            low_stock_count=low_stock_count,
            low_stock_products=low_stock_products,
            pending_quotations_count=pending_quotations_count,
            walk_in_sales_today=walk_in_sales_today,
            payment_records_today=payment_records_today,
            active_delivery_count=active_delivery_count,
        )
    if (
        current_user.role != UserRole.DELIVERY.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or current_user.owner_id is None
    ):
        abort(403)

    owner = db.session.scalar(
        db.select(User).where(
            User.id == current_user.owner_id,
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        )
    )
    driver = db.session.scalar(
        db.select(Driver).where(
            Driver.user_id == current_user.id,
            Driver.owner_id == current_user.owner_id,
        )
    )
    if owner is None or driver is None:
        abort(403)
    permissions = team_permissions_for(current_user)
    deliveries = []
    total_count = 0
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    total_pages = 1
    page = 1
    if permissions.get("assigned_deliveries", False):
        delivery_filters = (
            Delivery.owner_id == owner.id,
            Delivery.driver_id == driver.driver_id,
            Delivery.status.in_(("scheduled", "out_for_delivery")),
        )
        total_count = db.session.scalar(
            db.select(func.count(Delivery.delivery_id)).where(*delivery_filters)
        ) or 0
        total_pages = max(1, ceil(total_count / DELIVERY_PAGE_SIZE))
        page = min(requested_page, total_pages)
        deliveries = db.session.scalars(
            db.select(Delivery)
            .options(joinedload(Delivery.order))
            .where(*delivery_filters)
            .order_by(Delivery.delivery_date, Delivery.delivery_id)
            .limit(DELIVERY_PAGE_SIZE)
            .offset((page - 1) * DELIVERY_PAGE_SIZE)
        ).all()
    return render_template(
        "delivery/team_workspace.html",
        **_owner_layout_context(owner.id),
        role="delivery",
        permissions=permissions,
        deliveries=deliveries,
        total_count=total_count,
        page=page,
        total_pages=total_pages,
        page_numbers=range(
            max(1, page - 2),
            min(total_pages, page + 2) + 1,
        ),
    )


@owner_bp.route("/team/account", methods=["GET", "POST"])
@login_required
def team_account():
    if (
        current_user.role not in {UserRole.STAFF.value, UserRole.DELIVERY.value}
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or current_user.owner_id is None
    ):
        abort(403)
    owner = db.session.scalar(
        db.select(User).where(
            User.id == current_user.owner_id,
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        )
    )
    if owner is None:
        abort(403)

    errors = []
    form_values = {
        "first_name": current_user.first_name,
        "last_name": current_user.last_name,
        "phone": current_user.phone or "",
    }
    password_updated = False
    if request.method == "POST":
        form_values = {
            "first_name": request.form.get("first_name", "").strip(),
            "last_name": request.form.get("last_name", "").strip(),
            "phone": request.form.get("phone", "").strip(),
        }
        if not form_values["first_name"] or len(form_values["first_name"]) > 100:
            errors.append("First name is required and must be 100 characters or fewer.")
        if not form_values["last_name"] or len(form_values["last_name"]) > 100:
            errors.append("Last name is required and must be 100 characters or fewer.")
        if len(form_values["phone"]) > 30:
            errors.append("Phone number must be 30 characters or fewer.")
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        password_fields = (current_password, new_password, confirm_password)
        password_updated = any(password_fields)
        if password_updated:
            if not all(password_fields):
                errors.append("Complete all password fields to change your password.")
            elif not current_user.check_password(current_password):
                errors.append("Your current password is incorrect.")
            else:
                password_error = validate_strong_password(new_password)
                if password_error:
                    errors.append(password_error)
                elif new_password != confirm_password:
                    errors.append("New passwords do not match.")
        if errors:
            return render_template(
                "staff/account.html",
                **_owner_layout_context(owner.id),
                owner=owner,
                form_values=form_values,
                errors=errors,
                permission_labels=TEAM_PERMISSION_LABELS,
                permission_descriptions=TEAM_PERMISSION_DESCRIPTIONS,
            ), 400

        current_user.first_name = form_values["first_name"]
        current_user.last_name = form_values["last_name"]
        current_user.phone = form_values["phone"] or None
        if password_updated:
            current_user.set_password(new_password)
            current_user.auth_version += 1
        if current_user.role == UserRole.DELIVERY.value:
            driver = db.session.scalar(
                db.select(Driver).where(
                    Driver.user_id == current_user.id,
                    Driver.owner_id == owner.id,
                )
            )
            if driver:
                driver.driver_name = current_user.full_name
                driver.phone_number = current_user.phone
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Team account profile update failed | user_id=%s",
                current_user.id,
            )
            raise
        if password_updated:
            session["_auth_version"] = current_user.auth_version
            session["_user_id"] = current_user.get_id()
        flash(
            "Your account and password were updated."
            if password_updated
            else "Your account details were updated.",
            "success",
        )
        return redirect(url_for("owner.team_account"))

    return render_template(
        "staff/account.html",
        **_owner_layout_context(owner.id),
        owner=owner,
        form_values=form_values,
        errors=errors,
        permission_labels=TEAM_PERMISSION_LABELS,
        permission_descriptions=TEAM_PERMISSION_DESCRIPTIONS,
    )


@owner_bp.post("/team/workspace/deliveries/<int:delivery_id>")
@login_required
def team_delivery_update(delivery_id):
    if (
        current_user.role != UserRole.DELIVERY.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or current_user.owner_id is None
    ):
        abort(403)
    owner = db.session.scalar(
        db.select(User).where(
            User.id == current_user.owner_id,
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        )
    )
    if owner is None:
        abort(403)
    permissions = team_permissions_for(current_user)
    if not permissions.get("assigned_deliveries", False):
        abort(403)
    driver = db.session.scalar(
        db.select(Driver).where(
            Driver.user_id == current_user.id,
            Driver.owner_id == current_user.owner_id,
        )
    )
    if driver is None:
        abort(403)
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(joinedload(Delivery.order))
        .where(
            Delivery.delivery_id == delivery_id,
            Delivery.owner_id == current_user.owner_id,
            Delivery.driver_id == driver.driver_id,
        )
    )
    if delivery is None:
        abort(404)

    action = request.form.get("action", "")
    if not permissions.get("delivery_status", False):
        abort(403)
    if action == "complete_cod" and not permissions.get("cod_collection", False):
        abort(403)
    if action == "accept" and delivery.status == "scheduled":
        delivery.accepted_at = delivery.accepted_at or datetime.now(timezone.utc)
    elif action == "start" and delivery.status == "scheduled":
        if delivery.accepted_at is None:
            flash("Confirm receipt of the products before starting this route.", "warning")
            return redirect(url_for("delivery.assigned_deliveries"))
        if delivery.order.order_status != "preparing":
            flash(
                "The store must mark this order as preparing before it can leave.",
                "warning",
            )
            return redirect(url_for("delivery.assigned_deliveries"))
        delivery.status = "out_for_delivery"
        delivery.order.order_status = "out_for_delivery"
        delivery.started_at = datetime.now(timezone.utc)
    elif (
        action == "complete"
        and delivery.status == "out_for_delivery"
        and not (
            delivery.order.payment_method == "cod"
            and delivery.order.payment_status != "paid"
        )
    ):
        delivery.status = "delivered"
        delivery.order.order_status = "delivered"
        delivery.delivered_at = datetime.now(timezone.utc)
    elif (
        action == "complete_cod"
        and permissions.get("cod_collection", False)
        and delivery.status == "out_for_delivery"
        and delivery.order.payment_method == "cod"
        and delivery.order.payment_status in {"awaiting_payment", "partial", "failed"}
    ):
        amount_paid = db.session.scalar(
            db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.owner_id == current_user.owner_id,
                Payment.order_id == delivery.order.order_id,
                Payment.status.in_(("paid", "partial")),
            )
        ) or Decimal("0.00")
        remaining_amount = delivery.order.amount - amount_paid
        if remaining_amount <= 0:
            abort(400)
        recorded_at = datetime.now(timezone.utc)
        db.session.add(
            Payment(
                owner_id=current_user.owner_id,
                reference_code=f"PAY-{uuid4().hex[:12].upper()}",
                order_id=delivery.order.order_id,
                customer_id=delivery.order.customer_id,
                customer_name=delivery.order.customer_name,
                collection_method="cod",
                amount=remaining_amount,
                status="paid",
                recorded_by_id=current_user.id,
                paid_at=recorded_at,
                created_at=recorded_at,
            )
        )
        delivery.order.payment_status = "paid"
        delivery.status = "delivered"
        delivery.order.order_status = "delivered"
        delivery.delivered_at = datetime.now(timezone.utc)
    else:
        abort(400)

    _refresh_delivery_driver(current_user.owner_id, driver.driver_id)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Delivery team update failed | driver_user_id=%s delivery_id=%s action=%s",
            current_user.id,
            delivery_id,
            action,
        )
        raise
    publish_delivery_status(
        customer_id=delivery.order.customer_id,
        delivery_id=delivery.delivery_id,
        status=delivery.status,
        accepted=delivery.accepted_at is not None,
        updated_at=datetime.now(timezone.utc),
    )
    flash(
        "Delivery accepted. You can now start the route."
        if action == "accept"
        else "Delivery marked as out for delivery."
        if action == "start"
        else "COD payment recorded and delivery marked as delivered."
        if action == "complete_cod"
        else "Delivery marked as delivered.",
        "success",
    )
    if current_user.role == UserRole.DELIVERY.value:
        if action == "accept":
            return redirect(url_for("delivery.assigned_deliveries"))
        if action == "start":
            return redirect(url_for("delivery.active_route"))
        if action in {"complete", "complete_cod"}:
            return redirect(url_for("delivery.history"))
        return redirect(url_for("delivery.dashboard"))
    return redirect(url_for("owner.team_workspace"))


def _store_details_form_values(store=None):
    if store is None:
        return {
            "store_name": current_user.store_name or "",
            "registered_business_name": "",
            "business_description": "",
            "business_type": "Hardware & Construction Supply",
            "tin_registration_no": "",
            "street_address": "",
            "barangay": "",
            "city_municipality": "",
            "province": "",
            "postal_code": "",
            "latitude": "",
            "longitude": "",
            "phone_number": current_user.phone or "",
            "email_address": current_user.email or "",
            "operating_days": "",
            "opening_time": "",
            "closing_time": "",
            "is_open": "open",
            "store_image_url": "",
            "remove_store_image": "0",
        }
    return {
        "store_name": store.store_name,
        "registered_business_name": store.registered_business_name or "",
        "business_description": store.business_description or "",
        "business_type": store.business_type,
        "tin_registration_no": store.tin_registration_no or "",
        "street_address": store.street_address,
        "barangay": store.barangay or "",
        "city_municipality": store.city_municipality,
        "province": store.province,
        "postal_code": store.postal_code or "",
        "latitude": str(store.latitude) if store.latitude is not None else "",
        "longitude": str(store.longitude) if store.longitude is not None else "",
        "phone_number": store.phone_number,
        "email_address": store.email_address,
        "operating_days": store.operating_days or "",
        "opening_time": store.opening_time.strftime("%H:%M") if store.opening_time else "",
        "closing_time": store.closing_time.strftime("%H:%M") if store.closing_time else "",
        "is_open": "open" if store.is_open else "closed",
        "store_image_url": store.store_image_url or "",
        "remove_store_image": "0",
    }


def _validate_store_details_form():
    form_values = {
        "store_name": request.form.get("store_name", "").strip(),
        "registered_business_name": request.form.get(
            "registered_business_name", ""
        ).strip(),
        "business_description": request.form.get("business_description", "").strip(),
        "business_type": request.form.get("business_type", "").strip(),
        "tin_registration_no": request.form.get("tin_registration_no", "").strip(),
        "street_address": request.form.get("street_address", "").strip(),
        "barangay": request.form.get("barangay", "").strip(),
        "city_municipality": request.form.get("city_municipality", "").strip(),
        "province": request.form.get("province", "").strip(),
        "postal_code": request.form.get("postal_code", "").strip(),
        "latitude": request.form.get("latitude", "").strip(),
        "longitude": request.form.get("longitude", "").strip(),
        "phone_number": request.form.get("phone_number", "").strip(),
        "email_address": request.form.get("email_address", "").strip(),
        "operating_days": request.form.get("operating_days", "").strip(),
        "opening_time": request.form.get("opening_time", "").strip(),
        "closing_time": request.form.get("closing_time", "").strip(),
        "is_open": request.form.get("is_open", "").strip(),
    }
    errors = []
    required_fields = (
        ("store_name", "Store name", 150),
        ("business_type", "Business type", 100),
        ("street_address", "Street address", 255),
        ("city_municipality", "City or municipality", 100),
        ("province", "Province", 100),
        ("phone_number", "Store phone", 50),
        ("email_address", "Business email", 150),
    )
    optional_fields = (
        ("registered_business_name", "Registered business name", 150),
        ("business_description", "Business description", 2000),
        ("tin_registration_no", "Business registration number", 50),
        ("barangay", "Barangay", 100),
        ("postal_code", "Postal code", 20),
        ("operating_days", "Operating days", 100),
    )
    for field, label, max_length in required_fields:
        value = form_values[field]
        if not value:
            errors.append(f"{label} is required.")
        elif len(value) > max_length:
            errors.append(f"{label} must be {max_length} characters or fewer.")
    for field, label, max_length in optional_fields:
        if len(form_values[field]) > max_length:
            errors.append(f"{label} must be {max_length} characters or fewer.")

    parsed_email = parseaddr(form_values["email_address"])[1]
    if form_values["email_address"] and (
        parsed_email.casefold() != form_values["email_address"].casefold()
        or "\r" in form_values["email_address"]
        or "\n" in form_values["email_address"]
    ):
        errors.append("Enter a valid business email address.")

    if bool(form_values["opening_time"]) != bool(form_values["closing_time"]):
        errors.append("Enter both opening and closing times, or leave both blank.")
    opening_time = None
    closing_time = None
    if form_values["opening_time"] and form_values["closing_time"]:
        try:
            opening_time = datetime_time.fromisoformat(form_values["opening_time"])
            closing_time = datetime_time.fromisoformat(form_values["closing_time"])
        except ValueError:
            errors.append("Enter valid opening and closing times.")
        else:
            if closing_time <= opening_time:
                errors.append("Closing time must be later than opening time.")
    if form_values["is_open"] not in {"open", "closed"}:
        errors.append("Choose whether the store is currently open or closed.")

    latitude = longitude = None
    has_latitude = bool(form_values["latitude"])
    has_longitude = bool(form_values["longitude"])
    if has_latitude != has_longitude:
        errors.append("Enter both map coordinates, or leave both blank.")
    elif has_latitude:
        try:
            latitude = float(form_values["latitude"])
            longitude = float(form_values["longitude"])
        except ValueError:
            errors.append("Enter valid numeric map coordinates.")
        else:
            if (
                not isfinite(latitude)
                or not isfinite(longitude)
                or not -90 <= latitude <= 90
                or not -180 <= longitude <= 180
            ):
                errors.append("Map coordinates must be within valid latitude and longitude ranges.")
                latitude = longitude = None

    form_values["opening_time_value"] = opening_time
    form_values["closing_time_value"] = closing_time
    form_values["latitude_value"] = latitude
    form_values["longitude_value"] = longitude
    return form_values, errors


def _render_store_details_edit(owner_id, form_values, errors=None, status=200):
    return render_template(
        "owner/store_details_edit.html",
        **_owner_layout_context(owner_id),
        form_values=form_values,
        errors=errors or [],
    ), status


@owner_bp.get("/store-details")
@login_required
def store_details():
    owner_id = _require_approved_owner()
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    return render_template(
        "owner/store_details.html",
        **_owner_layout_context(owner_id),
        store_details=store,
    )


@owner_bp.route("/store-details/edit", methods=["GET", "POST"])
@login_required
def store_details_edit():
    owner_id = _require_approved_owner()
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    if request.method == "GET":
        return _render_store_details_edit(
            owner_id,
            _store_details_form_values(store),
        )

    form_values, errors = _validate_store_details_form()
    form_values["store_image_url"] = store.store_image_url if store else ""
    form_values["remove_store_image"] = request.form.get(
        "remove_store_image",
        "0",
    )
    if form_values["remove_store_image"] not in {"0", "1"}:
        errors.append("Choose a valid store image action.")

    image_upload, image_error = _validate_store_image()
    if image_error:
        errors.append(image_error)
    if image_upload and form_values["remove_store_image"] == "1":
        errors.append("Upload a new store image or remove the current image, not both.")

    if errors:
        return _render_store_details_edit(
            owner_id,
            form_values,
            errors=errors,
            status=400,
        )

    if store is None:
        store = StoreDetails(owner_id=owner_id)
    previous_store_image_url = store.store_image_url
    uploaded_store_image_url = None
    if image_upload:
        try:
            uploaded_store_image_url = _save_store_image(image_upload)
        except OSError:
            current_app.logger.exception(
                "Store image upload failed | owner_id=%s",
                owner_id,
            )
            return _render_store_details_edit(
                owner_id,
                form_values,
                errors=["Store image could not be uploaded. Please try again."],
                status=500,
            )

    nullable_fields = {
        "registered_business_name",
        "business_description",
        "tin_registration_no",
        "barangay",
        "postal_code",
        "operating_days",
    }
    for field in (
        "store_name",
        "registered_business_name",
        "business_description",
        "business_type",
        "tin_registration_no",
        "street_address",
        "barangay",
        "city_municipality",
        "province",
        "postal_code",
        "phone_number",
        "email_address",
        "operating_days",
    ):
        value = form_values[field]
        if field in nullable_fields and not value:
            value = None
        setattr(store, field, value)
    store.opening_time = form_values["opening_time_value"]
    store.closing_time = form_values["closing_time_value"]
    store.latitude = form_values["latitude_value"]
    store.longitude = form_values["longitude_value"]
    if uploaded_store_image_url:
        store.store_image_url = uploaded_store_image_url
    elif form_values["remove_store_image"] == "1":
        store.store_image_url = None
    store.is_open = form_values["is_open"] == "open"
    current_user.store_name = store.store_name
    current_user.store_location = f"{store.city_municipality}, {store.province}"
    db.session.add(store)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        _cleanup_store_image(uploaded_store_image_url, owner_id)
        current_app.logger.exception(
            "Store details save failed due to a database constraint | owner_id=%s",
            owner_id,
        )
        return _render_store_details_edit(
            owner_id,
            form_values,
            errors=["Store details could not be saved. Please review the information and try again."],
            status=400,
        )
    except SQLAlchemyError:
        db.session.rollback()
        _cleanup_store_image(uploaded_store_image_url, owner_id)
        current_app.logger.exception(
            "Store details save failed due to a database error | owner_id=%s",
            owner_id,
        )
        raise

    if (
        previous_store_image_url
        and (uploaded_store_image_url or form_values["remove_store_image"] == "1")
    ):
        _cleanup_store_image(previous_store_image_url, owner_id)

    if uploaded_store_image_url:
        flash("Store details and cover photo saved.", "success")
    elif form_values["remove_store_image"] == "1":
        flash("Store details saved and cover photo removed.", "success")
    elif store.store_image_url:
        flash("Store details saved.", "success")
    else:
        flash(
            "Store details saved, but no cover photo was selected.",
            "warning",
        )

    return redirect(url_for("owner.store_details"))


def _owner_report_period():
    period = request.args.get("period", "this_month").strip().lower()
    now = _owner_local_time(datetime.now(UTC))
    today = now.date()
    if period == "this_month":
        start_date = date(today.year, today.month, 1)
        end_date = today
    elif period == "last_month":
        end_date = date(today.year, today.month, 1) - timedelta(days=1)
        start_date = date(end_date.year, end_date.month, 1)
    elif period == "custom":
        try:
            start_date = date.fromisoformat(request.args.get("from_date", ""))
            end_date = date.fromisoformat(request.args.get("to_date", ""))
        except ValueError:
            abort(400)
        if end_date < start_date or (end_date - start_date).days > 365:
            abort(400)
    else:
        abort(400)

    start_at = datetime.combine(
        start_date,
        datetime_time.min,
        tzinfo=REPORT_TIMEZONE,
    ).astimezone(UTC)
    end_at = datetime.combine(
        end_date + timedelta(days=1),
        datetime_time.min,
        tzinfo=REPORT_TIMEZONE,
    ).astimezone(UTC)
    return period, start_date, end_date, start_at, end_at


def _report_csv_text(value):
    text = str(value or "")
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _owner_report_data(owner_id, start_date, end_date, start_at, end_at, search_term):
    walk_in_revenue = db.session.scalar(
        db.select(func.coalesce(func.sum(WalkInSale.total_amount), 0)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_at,
            WalkInSale.created_at < end_at,
        )
    ) or Decimal("0.00")
    payment_at = func.coalesce(Payment.paid_at, Payment.created_at)
    online_payment_filters = (
        Payment.owner_id == owner_id,
        Payment.order_id.is_not(None),
        Payment.status.in_(("paid", "partial")),
        payment_at >= start_at,
        payment_at < end_at,
    )
    online_revenue = db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            *online_payment_filters
        )
    ) or Decimal("0.00")
    revenue_total = Decimal(str(walk_in_revenue + online_revenue)).quantize(
        Decimal("0.01")
    )
    walk_in_count = db.session.scalar(
        db.select(func.count(WalkInSale.sale_id)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_at,
            WalkInSale.created_at < end_at,
        )
    ) or 0
    online_order_count = db.session.scalar(
        db.select(func.count(func.distinct(Payment.order_id))).where(
            *online_payment_filters
        )
    ) or 0

    online_order_ids = (
        db.select(Payment.order_id)
        .where(*online_payment_filters)
        .distinct()
    )
    walk_in_product_rows = db.session.execute(
        db.select(
            WalkInSaleItem.product_name,
            WalkInSaleItem.unit,
            func.sum(WalkInSaleItem.quantity),
            func.sum(WalkInSaleItem.line_total),
        )
        .join(WalkInSale, WalkInSaleItem.sale_id == WalkInSale.sale_id)
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_at,
            WalkInSale.created_at < end_at,
        )
        .group_by(
            WalkInSaleItem.product_name,
            WalkInSaleItem.unit,
        )
    ).all()
    online_product_rows = db.session.execute(
        db.select(
            OrderItem.product_name,
            OrderItem.unit,
            func.sum(OrderItem.quantity),
            func.sum(OrderItem.line_total),
        )
        .join(Order, OrderItem.order_id == Order.order_id)
        .where(
            Order.owner_id == owner_id,
            OrderItem.order_id.in_(online_order_ids),
        )
        .group_by(
            OrderItem.product_name,
            OrderItem.unit,
        )
    ).all()
    product_totals = {}
    for product_name, unit, quantity, line_total in (
        walk_in_product_rows + online_product_rows
    ):
        key = (product_name, unit)
        product = product_totals.setdefault(
            key,
            {
                "product_name": product_name,
                "unit": unit,
                "units_sold": 0,
                "revenue": Decimal("0.00"),
            },
        )
        product["units_sold"] += int(quantity or 0)
        product["revenue"] += Decimal(str(line_total or 0))

    product_revenue_total = sum(
        (product["revenue"] for product in product_totals.values()),
        Decimal("0.00"),
    )
    all_product_rows = sorted(
        product_totals.values(),
        key=lambda product: (
            product["units_sold"],
            product["revenue"],
            product["product_name"].casefold(),
        ),
        reverse=True,
    )
    total_units_sold = sum(
        product["units_sold"] for product in all_product_rows
    )
    for product in all_product_rows:
        product["share"] = (
            (product["revenue"] / product_revenue_total * Decimal(100)).quantize(
                Decimal("0.1")
            )
            if product_revenue_total
            else Decimal("0.0")
        )
    product_rows = all_product_rows
    if search_term:
        normalized_search = search_term.casefold()
        product_rows = [
            product
            for product in all_product_rows
            if normalized_search in product["product_name"].casefold()
        ]

    order_period_filter = (
        Order.owner_id == owner_id,
        Order.created_at >= start_at,
        Order.created_at < end_at,
    )
    eligible_orders = db.session.scalar(
        db.select(func.count(Order.order_id)).where(
            *order_period_filter,
            Order.order_status != "cancelled",
        )
    ) or 0
    completed_orders = db.session.scalar(
        db.select(func.count(Order.order_id)).where(
            *order_period_filter,
            Order.order_status == "delivered",
        )
    ) or 0
    completion_rate = (
        round(completed_orders / eligible_orders * 100, 1)
        if eligible_orders
        else 0
    )

    stock_received = db.session.scalar(
        db.select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            StockMovement.quantity_change > 0,
                            StockMovement.quantity_change,
                        ),
                        else_=0,
                    )
                ),
                0,
            )
        )
        .join(Product, StockMovement.product_id == Product.product_id)
        .where(
            Product.owner_id == owner_id,
            StockMovement.created_at >= start_at,
            StockMovement.created_at < end_at,
        )
    ) or 0
    stock_reduced = db.session.scalar(
        db.select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            StockMovement.quantity_change < 0,
                            -StockMovement.quantity_change,
                        ),
                        else_=0,
                    )
                ),
                0,
            )
        )
        .join(Product, StockMovement.product_id == Product.product_id)
        .where(
            Product.owner_id == owner_id,
            StockMovement.created_at >= start_at,
            StockMovement.created_at < end_at,
        )
    ) or 0
    closing_stock = db.session.scalar(
        db.select(func.coalesce(func.sum(Product.stock_quantity), 0)).where(
            Product.owner_id == owner_id
        )
    ) or 0

    weekly_sales = []
    bucket_start = start_date
    week_index = 0
    while bucket_start <= end_date:
        bucket_end = min(
            end_date + timedelta(days=1),
            bucket_start + timedelta(days=7 - bucket_start.weekday()),
        )
        bucket_start_at = datetime.combine(
            bucket_start,
            datetime_time.min,
            tzinfo=REPORT_TIMEZONE,
        ).astimezone(UTC)
        bucket_end_at = datetime.combine(
            bucket_end,
            datetime_time.min,
            tzinfo=REPORT_TIMEZONE,
        ).astimezone(UTC)
        amount = _sum_sales(owner_id, bucket_start_at, bucket_end_at)
        weekly_sales.append(
            {
                "label": f"Week {week_index + 1}",
                "start_date": bucket_start,
                "end_date": bucket_end - timedelta(days=1),
                "amount": Decimal(str(amount or 0)).quantize(Decimal("0.01")),
            }
        )
        bucket_start = bucket_end
        week_index += 1

    chart_max = max(
        (week["amount"] for week in weekly_sales),
        default=Decimal("0.00"),
    )
    for week in weekly_sales:
        week["height"] = (
            round(float(week["amount"]) / float(chart_max) * 100)
            if chart_max
            else 0
        )

    period_length = end_at - start_at
    previous_revenue = _sum_sales(
        owner_id,
        start_at - period_length,
        start_at,
    )
    previous_revenue = Decimal(str(previous_revenue or 0)).quantize(
        Decimal("0.01")
    )
    revenue_change = (
        ((revenue_total - previous_revenue) / previous_revenue * Decimal(100)).quantize(
            Decimal("0.1")
        )
        if previous_revenue
        else None
    )
    total_transactions = int(walk_in_count) + int(online_order_count)
    channels = [
        {
            "label": "Walk-in sales",
            "amount": walk_in_revenue,
            "transactions": int(walk_in_count),
            "share": (
                (Decimal(str(walk_in_revenue)) / revenue_total * Decimal(100)).quantize(
                    Decimal("0.1")
                )
                if revenue_total
                else Decimal("0.0")
            ),
        },
        {
            "label": "Online orders",
            "amount": online_revenue,
            "transactions": int(online_order_count),
            "share": (
                (Decimal(str(online_revenue)) / revenue_total * Decimal(100)).quantize(
                    Decimal("0.1")
                )
                if revenue_total
                else Decimal("0.0")
            ),
        },
    ]
    return {
        "period_label": f"{start_date:%d %b} – {end_date:%d %b %Y}",
        "revenue_total": revenue_total,
        "revenue_change": revenue_change,
        "completed_transactions": total_transactions,
        "walk_in_count": int(walk_in_count),
        "online_order_count": int(online_order_count),
        "total_units_sold": total_units_sold,
        "completed_orders": int(completed_orders),
        "eligible_orders": int(eligible_orders),
        "completion_rate": completion_rate,
        "weekly_sales": weekly_sales,
        "chart_max": chart_max,
        "channels": channels,
        "top_products": product_rows[:5],
        "product_rows": product_rows,
        "product_revenue_total": product_revenue_total,
        "stock_received": int(stock_received),
        "stock_reduced": int(stock_reduced),
        "closing_stock": int(closing_stock),
    }


@owner_bp.get("/reports")
@login_required
def reports():
    owner_id = _require_approved_owner()
    period, start_date, end_date, start_at, end_at = _owner_report_period()
    search_term = request.args.get("q", "").strip()[:100]
    report_data = _owner_report_data(
        owner_id,
        start_date,
        end_date,
        start_at,
        end_at,
        search_term,
    )
    return render_template(
        "owner/reports.html",
        **_owner_layout_context(owner_id),
        report_data=report_data,
        selected_period=period,
        start_date=start_date,
        end_date=end_date,
        search_term=search_term,
    )


@owner_bp.get("/reports/export")
@login_required
def report_export():
    owner_id = _require_approved_owner()
    _period, start_date, end_date, start_at, end_at = _owner_report_period()
    search_term = request.args.get("q", "").strip()[:100]
    report_data = _owner_report_data(
        owner_id,
        start_date,
        end_date,
        start_at,
        end_at,
        search_term,
    )
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["BuildCompare owner report", report_data["period_label"]])
    writer.writerow([])
    writer.writerow(["Summary", "Value"])
    writer.writerow(["Sales revenue", report_data["revenue_total"]])
    writer.writerow(["Completed transactions", report_data["completed_transactions"]])
    writer.writerow(["Units sold", report_data["total_units_sold"]])
    writer.writerow(["Order completion rate", f'{report_data["completion_rate"]}%'])
    writer.writerow([])
    writer.writerow(["Sales by channel", "Revenue", "Transactions", "Share"])
    for channel in report_data["channels"]:
        writer.writerow(
            [
                channel["label"],
                channel["amount"],
                channel["transactions"],
                f'{channel["share"]}%',
            ]
        )
    writer.writerow([])
    writer.writerow(["Sales performance", "From", "To", "Revenue"])
    for week in report_data["weekly_sales"]:
        writer.writerow(
            [
                week["label"],
                week["start_date"].isoformat(),
                week["end_date"].isoformat(),
                week["amount"],
            ]
        )
    writer.writerow([])
    writer.writerow(["Most demanded products", "Units sold", "Revenue", "Share"])
    for product in report_data["product_rows"]:
        writer.writerow(
            [
                _report_csv_text(product["product_name"]),
                product["units_sold"],
                product["revenue"],
                f'{product["share"]}%',
            ]
        )
    writer.writerow([])
    writer.writerow(["Inventory movement", "Units"])
    writer.writerow(["Stock received", report_data["stock_received"]])
    writer.writerow(["Stock reduced", report_data["stock_reduced"]])
    writer.writerow(["Units sold", report_data["total_units_sold"]])
    writer.writerow(["Current closing stock", report_data["closing_stock"]])
    response = current_app.response_class(
        "\ufeff" + output.getvalue(),
        mimetype="text/csv",
    )
    response.headers["Content-Disposition"] = (
        f'attachment; filename="buildcompare-report-{start_date.isoformat()}-'
        f'{end_date.isoformat()}.csv"'
    )
    return response


def _new_walk_in_sale(owner_id):
    local_now = _owner_local_time(datetime.now(timezone.utc))
    return WalkInSale(
        owner_id=owner_id,
        transaction_code=f"WIS-{local_now:%Y%m%d}-{uuid4().hex[:8].upper()}",
        status="unsaved",
    )


def _walk_in_sale_total(sale):
    return sum(
        (Decimal(item.line_total) for item in sale.items),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))


def _walk_in_sale_for_owner(sale_id, owner_id):
    sale = db.session.scalar(
        db.select(WalkInSale)
        .options(
            selectinload(WalkInSale.items).selectinload(WalkInSaleItem.product)
        )
        .where(
            WalkInSale.sale_id == sale_id,
            WalkInSale.owner_id == owner_id,
        )
    )
    if sale is None:
        abort(404)
    return sale


def _latest_walk_in_draft(owner_id):
    return db.session.scalar(
        db.select(WalkInSale)
        .options(
            selectinload(WalkInSale.items).selectinload(WalkInSaleItem.product)
        )
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "unsaved",
        )
        .order_by(WalkInSale.created_at.desc(), WalkInSale.sale_id.desc())
        .limit(1)
    )


def _commit_walk_in_sale(owner_id, sale_id, action):
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Walk-in sale update failed | owner_id=%s sale_id=%s action=%s",
            owner_id,
            sale_id,
            action,
        )
        raise


@owner_bp.route("/walk-in-sales", methods=["GET", "POST"])
@login_required
def walk_in_sales():
    owner_id = _require_approved_store_staff("walk_in_sales")
    search_term = request.values.get("q", "").strip()[:100]

    if request.method == "POST":
        action = request.form.get("action", "")
        sale_id_value = request.form.get("sale_id", "").strip()
        sale = None
        if sale_id_value:
            try:
                sale_id = int(sale_id_value)
            except ValueError:
                abort(400)
            sale = _walk_in_sale_for_owner(sale_id, owner_id)
        elif action not in {"add_item", "start"}:
            abort(400)

        if action == "start":
            existing_draft = _latest_walk_in_draft(owner_id)
            if existing_draft:
                flash(
                    "Finish or cancel the current draft before starting another transaction.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=existing_draft.sale_id,
                        q=search_term or None,
                    )
                )
            sale = _new_walk_in_sale(owner_id)
            db.session.add(sale)
            db.session.flush()
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("New walk-in transaction started.", "success")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        if action not in {"add_item", "update_quantity", "remove_item", "complete", "cancel"}:
            abort(400)
        if action == "add_item" and sale is None:
            sale = _latest_walk_in_draft(owner_id)
        if sale is not None and sale.status != "unsaved":
            abort(400)

        if action == "add_item":
            product_id = request.form.get("product_id", type=int)
            if product_id is None:
                abort(400)
            product = db.session.scalar(
                db.select(Product)
                .options(selectinload(Product.measurement_unit))
                .where(
                    Product.product_id == product_id,
                    Product.owner_id == owner_id,
                    Product.product_status == "active",
                )
                .with_for_update()
            )
            if product is None:
                abort(404)
            if product.stock_quantity < 1:
                flash("This product is out of stock.", "warning")
                return redirect(url_for("owner.walk_in_sales", q=search_term or None))

            existing_item = next(
                (
                    item
                    for item in sale.items
                    if item.product_id == product.product_id
                ),
                None,
            ) if sale else None
            current_quantity = existing_item.quantity if existing_item else 0
            if current_quantity + 1 > product.stock_quantity:
                flash("There is not enough stock to add another unit.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id if sale else None,
                        q=search_term or None,
                    )
                )

            unit_price = Decimal(product.retail_price).quantize(Decimal("0.01"))
            new_line_total = unit_price * (current_quantity + 1)
            current_total = sale.total_amount if sale else Decimal("0.00")
            if current_total - (
                existing_item.line_total if existing_item else Decimal("0.00")
            ) + new_line_total > MAX_WALK_IN_AMOUNT:
                flash("The transaction total is too large to record.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id if sale else None,
                        q=search_term or None,
                    )
                )

            if sale is None:
                sale = _new_walk_in_sale(owner_id)
                db.session.add(sale)
                db.session.flush()
            if existing_item:
                existing_item.quantity += 1
                existing_item.line_total = new_line_total
            else:
                sale.items.append(
                    WalkInSaleItem(
                        product_id=product.product_id,
                        product_name=product.product_name,
                        specification=product.specification,
                        quantity=1,
                        unit=(
                            product.measurement_unit.abbreviation
                            if product.measurement_unit
                            else "unit"
                        ),
                        unit_price=unit_price,
                        line_total=unit_price,
                    )
                )
            sale.total_amount = _walk_in_sale_total(sale)
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("Product added to the transaction.", "success")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        if sale is None:
            abort(400)

        if action == "update_quantity":
            item_id = request.form.get("item_id", type=int)
            quantity = request.form.get("quantity", type=int)
            if item_id is None or quantity is None:
                abort(400)
            item = next(
                (item for item in sale.items if item.sale_item_id == item_id),
                None,
            )
            if item is None:
                abort(404)
            if quantity < 1 or item.product_id is None:
                flash("Choose a valid quantity for an available product.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            product = db.session.scalar(
                db.select(Product)
                .where(
                    Product.product_id == item.product_id,
                    Product.owner_id == owner_id,
                    Product.product_status == "active",
                )
                .with_for_update()
            )
            if product is None:
                flash("This product is no longer available.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            if quantity > product.stock_quantity:
                flash(
                    f"Only {product.stock_quantity} units are currently in stock.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            new_line_total = item.unit_price * quantity
            if (
                sale.total_amount - item.line_total + new_line_total
                > MAX_WALK_IN_AMOUNT
            ):
                flash("The transaction total is too large to record.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            item.quantity = quantity
            item.line_total = new_line_total
            sale.total_amount = _walk_in_sale_total(sale)
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("Quantity updated.", "success")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        if action == "remove_item":
            item_id = request.form.get("item_id", type=int)
            if item_id is None:
                abort(400)
            item = next(
                (item for item in sale.items if item.sale_item_id == item_id),
                None,
            )
            if item is None:
                abort(404)
            sale.items.remove(item)
            sale.total_amount = _walk_in_sale_total(sale)
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("Product removed from the transaction.", "success")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        if action == "cancel":
            sale.status = "cancelled"
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("Draft transaction cancelled.", "success")
            return redirect(url_for("owner.walk_in_sales", q=search_term or None))

        if not sale.items:
            flash("Add at least one product before completing the sale.", "warning")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        checkout_quantities = {
            item.sale_item_id: item.quantity for item in sale.items
        }
        submitted_item_ids = request.form.getlist("cart_item_id")
        submitted_quantities = request.form.getlist("cart_quantity")
        if submitted_item_ids or submitted_quantities:
            try:
                parsed_item_ids = [int(value) for value in submitted_item_ids]
                parsed_quantities = [int(value) for value in submitted_quantities]
            except ValueError:
                parsed_item_ids = []
                parsed_quantities = []

            if (
                len(parsed_item_ids) != len(checkout_quantities)
                or len(parsed_quantities) != len(checkout_quantities)
                or len(set(parsed_item_ids)) != len(parsed_item_ids)
                or set(parsed_item_ids) != set(checkout_quantities)
                or any(quantity < 1 for quantity in parsed_quantities)
            ):
                flash(
                    "Enter a valid quantity for every product before completing the sale.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            checkout_quantities = dict(zip(parsed_item_ids, parsed_quantities))

        total_amount = sum(
            (
                Decimal(item.unit_price) * checkout_quantities[item.sale_item_id]
                for item in sale.items
            ),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))
        if total_amount > MAX_WALK_IN_AMOUNT:
            flash("The transaction total is too large to record.", "warning")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )
        payment_method = request.form.get("payment_method", "").strip().lower()
        if payment_method not in WALK_IN_PAYMENT_METHODS:
            flash("Choose a valid payment method.", "warning")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )
        if payment_method == "cash":
            try:
                amount_received = Decimal(
                    request.form.get("amount_received", "").strip()
                ).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError):
                amount_received = Decimal("-1.00")
            if (
                not amount_received.is_finite()
                or amount_received < total_amount
                or amount_received > MAX_WALK_IN_AMOUNT
            ):
                flash(
                    "Cash received must be a valid amount at least equal to the total.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
        else:
            amount_received = total_amount

        quantities_by_product = {}
        for item in sale.items:
            if item.product_id is None:
                flash(
                    "A product in this draft is no longer available. Remove it before checkout.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            quantities_by_product[item.product_id] = (
                    quantities_by_product.get(item.product_id, 0)
                    + checkout_quantities[item.sale_item_id]
            )
        products_by_id = {
            product.product_id: product
            for product in db.session.scalars(
                db.select(Product)
                .where(
                    Product.owner_id == owner_id,
                    Product.product_id.in_(quantities_by_product),
                )
                .with_for_update()
            ).all()
        }
        for product_id, quantity in quantities_by_product.items():
            product = products_by_id.get(product_id)
            if product is None or product.product_status != "active":
                flash(
                    "A product in this draft is no longer available. Remove it before checkout.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            if quantity > product.stock_quantity:
                flash(
                    f"Insufficient stock for {product.product_name}; update the cart before checkout.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )

        for item in sale.items:
            item.quantity = checkout_quantities[item.sale_item_id]
            item.line_total = item.unit_price * item.quantity

        for product_id, quantity in quantities_by_product.items():
            product = products_by_id[product_id]
            product.stock_quantity -= quantity
            _record_stock_movement(
                product,
                -quantity,
                "Walk-in sale",
                f"Transaction {sale.transaction_code}",
            )
        sale.customer_label = (
            request.form.get("customer_label", "").strip()[:150]
            or "Walk-in customer"
        )
        sale.total_amount = total_amount
        sale.payment_method = payment_method
        sale.amount_received = amount_received
        sale.change_due = amount_received - total_amount
        sale.status = "completed"
        sale.created_at = datetime.now(timezone.utc)
        _commit_walk_in_sale(owner_id, sale.sale_id, action)
        flash("Sale completed. Your receipt is ready.", "success")
        return redirect(
            url_for(
                "owner.walk_in_sales",
                sale_id=sale.sale_id,
                q=search_term or None,
            )
        )

    sale_id_value = request.args.get("sale_id", "").strip()
    sale = None
    if sale_id_value:
        try:
            sale_id = int(sale_id_value)
        except ValueError:
            abort(400)
        sale = _walk_in_sale_for_owner(sale_id, owner_id)
    else:
        sale = _latest_walk_in_draft(owner_id)

    show_all = request.args.get("view") == "all"
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    product_filters = [
        Product.owner_id == owner_id,
        Product.product_status == "active",
        Product.stock_quantity > 0,
    ]
    if search_term:
        product_filters.append(_product_search_filter(owner_id, search_term))
    available_product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(*product_filters)
    ) or 0
    page_size = WALK_IN_PAGE_SIZE if show_all else WALK_IN_PREVIEW_SIZE
    total_pages = max(1, ceil(available_product_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    available_products = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.measurement_unit))
        .where(*product_filters)
        .order_by(Product.product_id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    latest_transaction = db.session.scalar(
        db.select(WalkInSale)
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
        )
        .order_by(WalkInSale.created_at.desc(), WalkInSale.sale_id.desc())
        .limit(1)
    )
    latest_transaction_time = (
        _owner_local_time(latest_transaction.created_at)
        if latest_transaction
        else None
    )

    return render_template(
        "staff/walk_in_sales.html",
        current_year=datetime.now(timezone.utc).year,
        search_term=search_term,
        sale=sale,
        active_sale=sale if sale and sale.status == "unsaved" else None,
        receipt_sale=sale if sale and sale.status == "completed" else None,
        available_products=available_products,
        available_product_count=available_product_count,
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=(
            list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
            if show_all and total_pages > 1
            else []
        ),
        latest_transaction=latest_transaction,
        latest_transaction_time=latest_transaction_time,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
        orders_count=db.session.scalar(
            db.select(func.count(Order.order_id)).where(Order.owner_id == owner_id)
        )
        or 0,
    )


@owner_bp.get("/products")
@login_required
def products():
    owner_id = _require_approved_store_staff("products")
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
        "staff/products.html",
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
    owner_id = _require_approved_store_staff("products")
    if request.method == "POST":
        values, errors = _validate_product_form(owner_id)
        image_upload, image_error = _validate_product_image()
        if image_error:
            errors.append(image_error)
        if errors:
            return _render_product_form(values=request.form, errors=errors, status=400)

        values["sku"] = values["sku"] or _generate_product_sku(owner_id)
        try:
            image_url = _save_product_image(image_upload) if image_upload else None
        except product_image_storage.ProductImageStorageError:
            current_app.logger.exception(
                "Product image upload failed | owner_id=%s",
                owner_id,
            )
            return _render_product_form(
                values=request.form,
                errors=["Product image upload failed. Check Supabase Storage configuration and try again."],
                status=503,
            )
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
    owner_id = _require_approved_store_staff("products")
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
        try:
            image_url = (
                _save_product_image(image_upload)
                if image_upload
                else None if remove_image else previous_image_url
            )
        except product_image_storage.ProductImageStorageError:
            current_app.logger.exception(
                "Product image upload failed | owner_id=%s product_id=%s",
                owner_id,
                product_id,
            )
            return _render_product_form(
                product=product,
                values=request.form,
                errors=["Product image upload failed. Check Supabase Storage configuration and try again."],
                status=503,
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
    owner_id = _require_approved_store_staff("products")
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


@owner_bp.get("/orders")
@login_required
def orders():
    owner_id = _require_approved_store_staff("orders")
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "all").strip().lower()
    status_tabs = (
        ("all", "All orders"),
        ("to_process", "To process"),
        ("preparing", "Preparing"),
        ("out_for_delivery", "Delivery"),
        ("delivered", "Completed"),
        ("cancelled", "Cancelled"),
    )
    valid_status_filters = {status for status, _ in status_tabs}
    if status_filter not in valid_status_filters:
        abort(400)

    show_all = request.args.get("view") == "all"
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    order_status_counts = dict(
        db.session.execute(
            db.select(Order.order_status, func.count(Order.order_id))
            .where(Order.owner_id == owner_id)
            .group_by(Order.order_status)
        ).all()
    )
    order_count = sum(order_status_counts.values())
    tab_counts = {
        "all": order_count,
        "to_process": order_status_counts.get("to_process", 0),
        "preparing": order_status_counts.get("preparing", 0),
        "out_for_delivery": order_status_counts.get("out_for_delivery", 0),
        "delivered": order_status_counts.get("delivered", 0),
        "cancelled": order_status_counts.get("cancelled", 0),
    }

    order_filters = [Order.owner_id == owner_id]
    if status_filter != "all":
        order_filters.append(Order.order_status == status_filter)
    if search_term:
        escaped_search = (
            search_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        search_pattern = f"%{escaped_search}%"
        order_filters.append(
            or_(
                Order.order_id.ilike(search_pattern, escape="\\"),
                Order.customer_name.ilike(search_pattern, escape="\\"),
            )
        )

    filtered_order_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(*order_filters)
    ) or 0
    page_size = ORDER_PAGE_SIZE if show_all else ORDER_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_order_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    order_records = db.session.scalars(
        db.select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product)
        )
        .where(*order_filters)
        .order_by(Order.created_at.desc(), Order.order_id.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    order_rows = [
        {
            "order": order,
            "status_label": ORDER_STATUS_LABELS.get(order.order_status, "Unknown"),
            "first_item": order.items[0] if order.items else None,
            "fulfillment_label": {
                "delivery": "Delivery",
                "pickup": "Pickup",
            }.get(order.fulfillment_method, "Not set"),
        }
        for order in order_records
    ]

    now = _owner_local_time(datetime.now(timezone.utc))
    recent_orders = db.session.scalars(
        db.select(Order)
        .where(Order.owner_id == owner_id)
        .order_by(Order.updated_at.desc(), Order.order_id.desc())
        .limit(4)
    ).all()
    activity_rows = []
    for order in recent_orders:
        updated_at = _owner_local_time(order.updated_at or order.created_at)
        activity_rows.append(
            {
                "time_label": updated_at.strftime("%I:%M %p").lstrip("0")
                if updated_at
                else "—",
                "description": (
                    f"{order.order_id} · {order.customer_name} — "
                    f"{ORDER_STATUS_LABELS.get(order.order_status, 'Unknown')}"
                ),
            }
        )

    return render_template(
        "staff/orders.html",
        current_year=now.year,
        search_term=search_term,
        status_filter=status_filter,
        status_tabs=status_tabs,
        tab_counts=tab_counts,
        order_rows=order_rows,
        filtered_order_count=filtered_order_count,
        orders_count=order_count,
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=(
            list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
            if show_all and total_pages > 1
            else []
        ),
        activity_rows=activity_rows,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
    )


def _render_payments_page(
    owner_id,
    status_filter="all",
    search_term="",
    show_all=False,
    page=1,
    record_open=False,
    form_values=None,
):
    now = datetime.now(timezone.utc)
    local_now = _owner_local_time(now)
    start_of_today = local_now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    ).astimezone(timezone.utc)
    start_of_tomorrow = start_of_today + timedelta(days=1)

    payments = db.session.scalars(
        db.select(Payment)
        .options(selectinload(Payment.order), selectinload(Payment.recorded_by))
        .where(Payment.owner_id == owner_id)
        .order_by(
            func.coalesce(Payment.paid_at, Payment.created_at).desc(),
            Payment.payment_id.desc(),
        )
    ).all()
    paid_by_order = dict(
        db.session.execute(
            db.select(Payment.order_id, func.coalesce(func.sum(Payment.amount), 0))
            .where(
                Payment.owner_id == owner_id,
                Payment.order_id.is_not(None),
                Payment.status.in_(("paid", "partial")),
            )
            .group_by(Payment.order_id)
        ).all()
    )
    outstanding_orders = db.session.scalars(
        db.select(Order)
        .where(
            Order.owner_id == owner_id,
            Order.payment_status.in_(("awaiting_payment", "partial", "failed")),
            Order.order_status != "cancelled",
        )
        .order_by(Order.created_at.desc(), Order.order_id.desc())
    ).all()
    awaiting_payment_order_ids = {
        payment.order_id
        for payment in payments
        if payment.order_id and payment.status == "awaiting_payment"
    }

    rows = []
    for payment in payments:
        method_key = (payment.collection_method or "").strip().lower()
        order = payment.order
        recorded_at = payment.paid_at or payment.created_at
        rows.append(
            {
                "reference": order.order_id if order else payment.reference_code,
                "reference_detail": payment.payment_reference or "",
                "customer_name": payment.customer_name,
                "method": PAYMENT_METHOD_LABELS.get(
                    method_key,
                    method_key.replace("_", " ").title() or "Not specified",
                ),
                "amount": payment.amount,
                "status": payment.status,
                "status_label": PAYMENT_STATUS_LABELS.get(
                    payment.status,
                    "Unknown",
                ),
                "timestamp": _owner_local_time(recorded_at),
                "order_id": payment.order_id,
                "recorded_by": (
                    payment.recorded_by.full_name
                    if payment.recorded_by
                    else "Online payment"
                    if order and order.order_source == "online"
                    else "Not recorded"
                ),
                "source_label": "Order payment" if order else "Payment",
                "is_cod": method_key == "cod"
                or bool(order and order.payment_method == "cod"),
                "is_in_store": method_key in {"cash", "in_store"},
            }
        )

    for sale in db.session.scalars(
        db.select(WalkInSale)
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
        )
        .order_by(WalkInSale.created_at.desc(), WalkInSale.sale_id.desc())
    ).all():
        method_key = (sale.payment_method or "").strip().lower()
        rows.append(
            {
                "reference": sale.transaction_code,
                "reference_detail": "",
                "customer_name": sale.customer_label,
                "method": PAYMENT_METHOD_LABELS.get(
                    method_key,
                    method_key.replace("_", " ").title() or "Not specified",
                ),
                "amount": sale.total_amount,
                "status": "paid",
                "status_label": "Paid",
                "timestamp": _owner_local_time(sale.created_at),
                "order_id": None,
                "recorded_by": "Walk-in sale",
                "source_label": "In-store sale",
                "is_cod": False,
                "is_in_store": True,
            }
        )

    recordable_orders = []
    for order in outstanding_orders:
        remaining_amount = order.amount - paid_by_order.get(
            order.order_id,
            Decimal("0.00"),
        )
        if remaining_amount <= 0:
            continue
        recordable_orders.append(
            {
                "order": order,
                "remaining": remaining_amount,
            }
        )
        if order.order_id in awaiting_payment_order_ids:
            continue
        rows.append(
            {
                "reference": order.order_id,
                "reference_detail": "",
                "customer_name": order.customer_name,
                "method": PAYMENT_METHOD_LABELS.get(
                    order.payment_method,
                    order.payment_method.replace("_", " ").title(),
                ),
                "amount": remaining_amount,
                "status": "awaiting_payment",
                "status_label": "Awaiting payment",
                "timestamp": _owner_local_time(order.created_at),
                "order_id": order.order_id,
                "recorded_by": "Awaiting collection",
                "source_label": "Order balance",
                "is_cod": order.payment_method == "cod",
                "is_in_store": order.payment_method == "cash",
            }
        )

    rows.sort(
        key=lambda row: row["timestamp"] or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    search_pattern = search_term.casefold()
    if search_pattern:
        matching_rows = [
            row
            for row in rows
            if any(
                search_pattern in str(value or "").casefold()
                for value in (
                    row["reference"],
                    row["reference_detail"],
                    row["customer_name"],
                    row["method"],
                    row["status_label"],
                )
            )
        ]
    else:
        matching_rows = rows

    tab_counts = {
        "all": len(matching_rows),
        "paid": sum(row["status"] in {"paid", "partial"} for row in matching_rows),
        "awaiting_payment": sum(
            row["status"] == "awaiting_payment" for row in matching_rows
        ),
        "cod": sum(row["is_cod"] for row in matching_rows),
        "in_store": sum(row["is_in_store"] for row in matching_rows),
    }
    if status_filter == "paid":
        filtered_rows = [
            row for row in matching_rows if row["status"] in {"paid", "partial"}
        ]
    elif status_filter == "awaiting_payment":
        filtered_rows = [
            row for row in matching_rows if row["status"] == "awaiting_payment"
        ]
    elif status_filter == "cod":
        filtered_rows = [row for row in matching_rows if row["is_cod"]]
    elif status_filter == "in_store":
        filtered_rows = [row for row in matching_rows if row["is_in_store"]]
    else:
        filtered_rows = matching_rows

    recent_collection = next(
        (
            row
            for row in filtered_rows
            if row["status"] in {"paid", "partial"}
            and row["source_label"] == "Order payment"
        ),
        None,
    )
    page_size = PAYMENT_PAGE_SIZE if show_all else PAYMENT_PREVIEW_SIZE
    total_pages = max(1, ceil(len(filtered_rows) / page_size))
    page = min(page, total_pages) if show_all else 1
    payment_rows = filtered_rows[
        (page - 1) * page_size : page * page_size
    ]

    collected_from_payments = db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.owner_id == owner_id,
            Payment.status.in_(("paid", "partial")),
            func.coalesce(Payment.paid_at, Payment.created_at) >= start_of_today,
            func.coalesce(Payment.paid_at, Payment.created_at) < start_of_tomorrow,
        )
    ) or Decimal("0.00")
    in_store_collections = db.session.scalar(
        db.select(func.coalesce(func.sum(WalkInSale.total_amount), 0)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_of_today,
            WalkInSale.created_at < start_of_tomorrow,
        )
    ) or Decimal("0.00")
    awaiting_unlinked_payments = db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.owner_id == owner_id,
            Payment.order_id.is_(None),
            Payment.status == "awaiting_payment",
        )
    ) or Decimal("0.00")
    awaiting_total = sum(
        (row["remaining"] for row in recordable_orders),
        Decimal("0.00"),
    ) + awaiting_unlinked_payments
    walk_in_today_count = db.session.scalar(
        db.select(func.count(WalkInSale.sale_id)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_of_today,
            WalkInSale.created_at < start_of_tomorrow,
        )
    ) or 0
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    selected_order_id = (form_values or {}).get("order_id", "")
    selected_order = next(
        (
            entry
            for entry in recordable_orders
            if entry["order"].order_id == selected_order_id
        ),
        recordable_orders[0] if recordable_orders else None,
    )
    values = dict(form_values or {})
    values.setdefault("order_id", selected_order["order"].order_id if selected_order else "")
    values.setdefault(
        "amount",
        f"{selected_order['remaining']:.2f}" if selected_order else "",
    )
    values.setdefault(
        "collection_method",
        selected_order["order"].payment_method
        if selected_order
        and selected_order["order"].payment_method in PAYMENT_METHOD_LABELS
        else "cash",
    )
    values.setdefault("payment_reference", "")

    return render_template(
        "staff/payments.html",
        current_year=now.year,
        store=store,
        search_term=search_term,
        status_filter=status_filter,
        status_tabs=(
            ("all", "All payments"),
            ("paid", "Paid"),
            ("awaiting_payment", "Awaiting payment"),
            ("cod", "Cash on delivery"),
            ("in_store", "In-store"),
        ),
        tab_counts=tab_counts,
        payment_rows=payment_rows,
        filtered_payment_count=len(filtered_rows),
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=(
            list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
            if show_all and total_pages > 1
            else []
        ),
        record_open=record_open,
        form_values=values,
        recordable_orders=recordable_orders,
        selected_order=selected_order,
        collected_today=collected_from_payments + in_store_collections,
        awaiting_total=awaiting_total,
        in_store_collections=in_store_collections,
        walk_in_today_count=walk_in_today_count,
        recent_collection=recent_collection,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
        orders_count=db.session.scalar(
            db.select(func.count(Order.order_id)).where(Order.owner_id == owner_id)
        )
        or 0,
    )


def _owner_layout_context(owner_id):
    context = {
        "current_year": datetime.now(UTC).year,
        "store": db.session.scalar(
            db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
        ),
        "pending_quotations_count": db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
        "orders_count": db.session.scalar(
            db.select(func.count(Order.order_id)).where(Order.owner_id == owner_id)
        )
        or 0,
    }
    if current_user.is_authenticated and current_user.role in {
        UserRole.STAFF.value,
        UserRole.DELIVERY.value,
    }:
        context["staff_live_version"] = _staff_live_version(
            owner_id,
            current_user,
        )
    return context


def _delivery_form_values(delivery=None):
    if delivery is None:
        return {
            "order_id": "",
            "customer_name": "",
            "contact_number": "",
            "delivery_address": "",
            "delivery_date": date.today().isoformat(),
            "time_slot": "",
            "delivery_fee": "0.00",
            "driver_id": "",
        }
    return {
        "order_id": delivery.order_id,
        "customer_name": delivery.customer_name,
        "contact_number": delivery.contact_number or "",
        "delivery_address": delivery.delivery_address,
        "delivery_date": delivery.delivery_date.isoformat(),
        "time_slot": delivery.time_slot,
        "delivery_fee": str(delivery.delivery_fee),
        "driver_id": str(delivery.driver_id or ""),
    }


def _eligible_delivery_orders(owner_id):
    active_delivery_orders = db.select(Delivery.order_id).where(
        Delivery.owner_id == owner_id,
        Delivery.status != "cancelled",
    )
    return db.session.scalars(
        db.select(Order)
        .options(selectinload(Order.items))
        .where(
            Order.owner_id == owner_id,
            or_(
                Order.fulfillment_method == "delivery",
                Order.fulfillment_method.is_(None),
            ),
            Order.order_status.in_(("to_process", "preparing", "out_for_delivery")),
            ~Order.order_id.in_(active_delivery_orders),
        )
        .order_by(Order.created_at.desc(), Order.order_id.desc())
    ).all()


def _render_delivery_form(
    owner_id,
    *,
    is_edit,
    form_values,
    delivery=None,
    errors=None,
):
    drivers_query = (
        db.select(Driver)
        .outerjoin(User, Driver.user_id == User.id)
        .where(
            Driver.owner_id == owner_id,
            or_(
                Driver.user_id.is_(None),
                and_(
                    User.role == UserRole.DELIVERY.value,
                    User.account_status == AccountStatus.APPROVED.value,
                    User.is_active.is_(True),
                ),
            ),
        )
    )
    if delivery and delivery.driver_id:
        drivers_query = drivers_query.where(
            or_(
                Driver.availability_status == "available",
                Driver.driver_id == delivery.driver_id,
            )
        )
    else:
        drivers_query = drivers_query.where(Driver.availability_status == "available")
    drivers = db.session.scalars(
        drivers_query.order_by(Driver.driver_name.asc())
    ).all()
    return render_template(
        "delivery/delivery_form.html",
        **_owner_layout_context(owner_id),
        is_edit=is_edit,
        delivery=delivery,
        form_values=form_values,
        form_errors=errors or [],
        available_orders=[] if is_edit else _eligible_delivery_orders(owner_id),
        available_drivers=drivers,
        order_total=delivery.order.amount if delivery else None,
    )


def _validate_delivery_form(owner_id, form, *, delivery=None):
    errors = []
    values = {
        "order_id": (delivery.order_id if delivery else form.get("order_id", "")).strip(),
        "customer_name": form.get("customer_name", "").strip(),
        "contact_number": form.get("contact_number", "").strip(),
        "delivery_address": form.get("delivery_address", "").strip(),
        "delivery_date": form.get("delivery_date", "").strip(),
        "time_slot": form.get("time_slot", "").strip(),
        "delivery_fee": form.get("delivery_fee", "").strip(),
        "driver_id": form.get("driver_id", "").strip(),
    }

    order = delivery.order if delivery else None
    if not delivery:
        if not values["order_id"]:
            errors.append("Choose an order to schedule for delivery.")
        else:
            order = db.session.scalar(
                db.select(Order)
                .options(selectinload(Order.items))
                .where(
                    Order.order_id == values["order_id"],
                    Order.owner_id == owner_id,
                )
            )
            if order is None:
                abort(404)
            if order.fulfillment_method not in (None, "delivery"):
                errors.append("Only delivery orders can be scheduled here.")
            if order.order_status not in {
                "to_process",
                "preparing",
                "out_for_delivery",
            }:
                errors.append("This order is not eligible for delivery.")
            existing_delivery = db.session.scalar(
                db.select(Delivery.delivery_id).where(
                    Delivery.owner_id == owner_id,
                    Delivery.order_id == order.order_id,
                    Delivery.status != "cancelled",
                )
            )
            if existing_delivery:
                errors.append("This order already has an active delivery.")
            if not values["customer_name"]:
                values["customer_name"] = order.customer_name

    if not values["customer_name"] or len(values["customer_name"]) > 150:
        errors.append("Enter a customer name up to 150 characters.")
    if len(values["contact_number"]) > 50:
        errors.append("Contact number must be 50 characters or fewer.")
    if not values["delivery_address"] or len(values["delivery_address"]) > 1000:
        errors.append("Enter a delivery address up to 1,000 characters.")
    if not values["time_slot"] or len(values["time_slot"]) > 50:
        errors.append("Enter a delivery time slot up to 50 characters.")

    try:
        delivery_date = date.fromisoformat(values["delivery_date"])
    except ValueError:
        delivery_date = None
        errors.append("Choose a valid delivery date.")

    try:
        delivery_fee = Decimal(values["delivery_fee"])
        if (
            not delivery_fee.is_finite()
            or delivery_fee < 0
            or delivery_fee > Decimal("9999999999.99")
            or delivery_fee.quantize(Decimal("0.01")) != delivery_fee
        ):
            errors.append("Enter a valid delivery fee with up to two decimals.")
    except (InvalidOperation, ValueError):
        delivery_fee = Decimal("0.00")
        errors.append("Enter a valid delivery fee.")

    driver = None
    if values["driver_id"]:
        try:
            driver_id = int(values["driver_id"])
        except ValueError:
            driver_id = 0
        driver = db.session.scalar(
            db.select(Driver).where(
                Driver.driver_id == driver_id,
                Driver.owner_id == owner_id,
            )
        )
        if driver is None:
            errors.append("Choose an available driver from your team.")
        elif (
            driver.availability_status != "available"
            and (delivery is None or driver.driver_id != delivery.driver_id)
        ):
            errors.append("That driver is not currently available.")
    if (
        delivery
        and delivery.status == "out_for_delivery"
        and delivery.driver_id is not None
        and driver is None
    ):
        errors.append("An in-progress delivery must keep its assigned driver.")

    return values, order, delivery_date, delivery_fee, driver, errors


def _refresh_delivery_driver(owner_id, driver_id):
    if driver_id is None:
        return
    driver = db.session.scalar(
        db.select(Driver).where(
            Driver.driver_id == driver_id,
            Driver.owner_id == owner_id,
        )
    )
    if driver is None:
        return
    active_delivery = db.session.scalar(
        db.select(Delivery)
        .where(
            Delivery.owner_id == owner_id,
            Delivery.driver_id == driver_id,
            Delivery.status == "out_for_delivery",
        )
        .order_by(Delivery.delivery_date.asc(), Delivery.delivery_id.asc())
        .limit(1)
    )
    if active_delivery:
        driver.availability_status = "on_delivery"
        driver.current_assignment = active_delivery.order_id
    elif driver.availability_status == "on_delivery":
        driver.availability_status = "available"
        driver.current_assignment = None
    if active_delivery is None:
        driver.location_updated_at = None


def _resolve_delivery_coordinates(delivery_address):
    try:
        latitude, longitude = geocode_address(delivery_address)
        return latitude, longitude, None
    except DeliveryRoutingError as exc:
        current_app.logger.warning(
            "Delivery address could not be geocoded | error=%s",
            exc,
        )
        return None, None, str(exc)


@owner_bp.get("/deliveries")
@login_required
def deliveries():
    owner_id = _require_approved_store_staff("delivery_coordinations")
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "all").strip().lower()
    valid_status_filters = {"all", *DELIVERY_STATUS_LABELS}
    if status_filter not in valid_status_filters:
        abort(400)

    show_all = request.args.get("view") == "all" or bool(search_term)
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    status_counts = {
        status: count
        for status, count in db.session.execute(
            db.select(Delivery.status, func.count(Delivery.delivery_id))
            .where(Delivery.owner_id == owner_id)
            .group_by(Delivery.status)
        )
    }
    status_counts = {
        status: status_counts.get(status, 0) for status in DELIVERY_STATUS_LABELS
    }
    status_counts["all"] = sum(status_counts.values())

    filtered_query = (
        db.select(Delivery.delivery_id)
        .outerjoin(Delivery.order)
        .outerjoin(Delivery.driver)
        .where(Delivery.owner_id == owner_id)
    )
    if status_filter != "all":
        filtered_query = filtered_query.where(Delivery.status == status_filter)
    if search_term:
        pattern = f"%{search_term}%"
        filtered_query = filtered_query.where(
            or_(
                Delivery.order_id.ilike(pattern),
                Delivery.customer_name.ilike(pattern),
                Delivery.delivery_address.ilike(pattern),
                Order.customer_name.ilike(pattern),
                Driver.driver_name.ilike(pattern),
            )
        )
    filtered_count = db.session.scalar(
        db.select(func.count()).select_from(filtered_query.subquery())
    ) or 0

    page_size = DELIVERY_PAGE_SIZE if show_all else DELIVERY_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    delivery_query = (
        db.select(Delivery)
        .options(
            joinedload(Delivery.order),
            joinedload(Delivery.driver),
            selectinload(Delivery.items),
        )
        .where(Delivery.owner_id == owner_id)
    )
    if status_filter != "all":
        delivery_query = delivery_query.where(Delivery.status == status_filter)
    if search_term:
        pattern = f"%{search_term}%"
        delivery_query = (
            delivery_query.outerjoin(Delivery.order)
            .outerjoin(Delivery.driver)
            .where(
                or_(
                    Delivery.order_id.ilike(pattern),
                    Delivery.customer_name.ilike(pattern),
                    Delivery.delivery_address.ilike(pattern),
                    Order.customer_name.ilike(pattern),
                    Driver.driver_name.ilike(pattern),
                )
            )
        )
    delivery_query = delivery_query.order_by(
        case(
            (Delivery.status == "scheduled", 0),
            (Delivery.status == "out_for_delivery", 1),
            (Delivery.status == "delivered", 2),
            else_=3,
        ),
        Delivery.delivery_date.asc(),
        Delivery.delivery_id.desc(),
    )
    if show_all:
        delivery_query = delivery_query.offset((page - 1) * page_size)
    delivery_rows = db.session.scalars(
        delivery_query.limit(page_size)
    ).unique().all()

    active_driver_filter = or_(
        Driver.user_id.is_(None),
        and_(
            User.role == UserRole.DELIVERY.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        ),
    )
    driver_counts = {
        status: count
        for status, count in db.session.execute(
            db.select(Driver.availability_status, func.count(Driver.driver_id))
            .outerjoin(User, Driver.user_id == User.id)
            .where(Driver.owner_id == owner_id)
            .where(active_driver_filter)
            .group_by(Driver.availability_status)
        )
    }
    driver_rows = db.session.scalars(
        db.select(Driver)
        .outerjoin(User, Driver.user_id == User.id)
        .where(Driver.owner_id == owner_id, active_driver_filter)
        .order_by(
            case(
                (Driver.availability_status == "available", 0),
                (Driver.availability_status == "on_delivery", 1),
                else_=2,
            ),
            Driver.driver_name.asc(),
        )
        .limit(6)
    ).all()

    return render_template(
        "delivery/deliveries.html",
        **_owner_layout_context(owner_id),
        search_term=search_term,
        status_filter=status_filter,
        status_tabs=[("all", "All deliveries")]
        + [(status, label) for status, label in DELIVERY_STATUS_LABELS.items()],
        status_labels=DELIVERY_STATUS_LABELS,
        status_counts=status_counts,
        delivery_rows=delivery_rows,
        filtered_count=filtered_count,
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=range(max(1, page - 2), min(total_pages, page + 2) + 1),
        driver_rows=driver_rows,
        driver_counts=driver_counts,
        available_driver_count=driver_counts.get("available", 0),
        unassigned_count=db.session.scalar(
            db.select(func.count(Delivery.delivery_id)).where(
                Delivery.owner_id == owner_id,
                Delivery.status == "scheduled",
                Delivery.driver_id.is_(None),
            )
        )
        or 0,
    )


@owner_bp.route("/deliveries/new", methods=["GET", "POST"])
@login_required
def delivery_create():
    owner_id = _require_approved_store_staff("delivery_coordinations")
    form_values = _delivery_form_values()
    if request.method == "POST":
        values, order, delivery_date, delivery_fee, driver, errors = (
            _validate_delivery_form(owner_id, request.form)
        )
        if errors:
            return _render_delivery_form(
                owner_id,
                is_edit=False,
                form_values=values,
                errors=errors,
            )
        if order is None or delivery_date is None:
            abort(400)

        latitude, longitude, geocoding_error = _resolve_delivery_coordinates(
            values["delivery_address"]
        )
        delivery = Delivery(
            owner_id=owner_id,
            order_id=order.order_id,
            customer_name=values["customer_name"],
            contact_number=values["contact_number"] or None,
            delivery_address=values["delivery_address"],
            delivery_latitude=latitude,
            delivery_longitude=longitude,
            delivery_date=delivery_date,
            time_slot=values["time_slot"],
            driver_id=driver.driver_id if driver else None,
            delivery_fee=delivery_fee,
            total_amount=order.amount,
            status=(
                "out_for_delivery"
                if order.order_status == "out_for_delivery"
                else "scheduled"
            ),
            items=[
                DeliveryItem(
                    product_id=item.product_id,
                    item_name=item.product_name,
                    quantity=item.quantity,
                    unit=item.unit,
                    line_total=item.line_total,
                )
                for item in order.items
            ],
        )
        db.session.add(delivery)
        db.session.flush()
        if delivery.status == "out_for_delivery" and driver:
            _refresh_delivery_driver(owner_id, driver.driver_id)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Delivery creation failed | owner_id=%s order_id=%s",
                owner_id,
                order.order_id,
            )
            raise
        flash(
            "Delivery scheduled successfully."
            if not geocoding_error
            else "Delivery scheduled, but its address could not be mapped. Verify the address before dispatch.",
            "warning" if geocoding_error else "success",
        )
        return redirect(
            url_for("owner.delivery_view", delivery_id=delivery.delivery_id)
        )

    selected_order_id = request.args.get("order_id", "").strip()
    if selected_order_id:
        form_values["order_id"] = selected_order_id
        selected_order = next(
            (
                order
                for order in _eligible_delivery_orders(owner_id)
                if order.order_id == selected_order_id
            ),
            None,
        )
        if selected_order:
            form_values["customer_name"] = selected_order.customer_name
    return _render_delivery_form(
        owner_id,
        is_edit=False,
        form_values=form_values,
    )


@owner_bp.route("/deliveries/<int:delivery_id>/edit", methods=["GET", "POST"])
@login_required
def delivery_edit(delivery_id):
    owner_id = _require_approved_store_staff("delivery_coordinations")
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(joinedload(Delivery.order), joinedload(Delivery.driver))
        .where(
            Delivery.delivery_id == delivery_id,
            Delivery.owner_id == owner_id,
        )
    )
    if delivery is None:
        abort(404)

    if request.method == "POST":
        values, _, delivery_date, delivery_fee, driver, errors = (
            _validate_delivery_form(owner_id, request.form, delivery=delivery)
        )
        if errors:
            return _render_delivery_form(
                owner_id,
                is_edit=True,
                delivery=delivery,
                form_values=values,
                errors=errors,
            )
        if delivery_date is None:
            abort(400)

        previous_driver_id = delivery.driver_id
        address_changed = delivery.delivery_address != values["delivery_address"]
        delivery.customer_name = values["customer_name"]
        delivery.contact_number = values["contact_number"] or None
        delivery.delivery_address = values["delivery_address"]
        if (
            address_changed
            or delivery.delivery_latitude is None
            or delivery.delivery_longitude is None
        ):
            latitude, longitude, geocoding_error = _resolve_delivery_coordinates(
                values["delivery_address"]
            )
            delivery.delivery_latitude = latitude
            delivery.delivery_longitude = longitude
        else:
            geocoding_error = None
        delivery.delivery_date = delivery_date
        delivery.time_slot = values["time_slot"]
        delivery.delivery_fee = delivery_fee
        delivery.driver_id = driver.driver_id if driver else None
        if delivery.status == "out_for_delivery":
            _refresh_delivery_driver(owner_id, previous_driver_id)
            _refresh_delivery_driver(owner_id, delivery.driver_id)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Delivery update failed | owner_id=%s delivery_id=%s",
                owner_id,
                delivery_id,
            )
            raise
        flash(
            "Delivery details updated."
            if not geocoding_error
            else "Delivery updated, but its address could not be mapped. Verify the address before dispatch.",
            "warning" if geocoding_error else "success",
        )
        return redirect(
            url_for("owner.delivery_view", delivery_id=delivery.delivery_id)
        )

    return _render_delivery_form(
        owner_id,
        is_edit=True,
        delivery=delivery,
        form_values=_delivery_form_values(delivery),
    )


@owner_bp.route("/deliveries/<int:delivery_id>/view", methods=["GET", "POST"])
@login_required
def delivery_view(delivery_id):
    owner_id = _require_approved_store_staff("delivery_coordinations")
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(
            joinedload(Delivery.order),
            joinedload(Delivery.driver),
        )
        .where(
            Delivery.delivery_id == delivery_id,
            Delivery.owner_id == owner_id,
        )
    )
    if delivery is None:
        abort(404)

    if request.method == "POST":
        action = request.form.get("action", "")
        success_message = ""
        if action == "dispatch":
            if delivery.status != "scheduled":
                flash("Only scheduled deliveries can be dispatched.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if delivery.order.order_status != "preparing":
                flash("The order must be preparing before it can be dispatched.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if delivery.driver_id is None:
                flash("Assign an available driver before dispatching.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            delivery.status = "out_for_delivery"
            delivery.order.order_status = "out_for_delivery"
            dispatch_time = datetime.now(timezone.utc)
            delivery.accepted_at = delivery.accepted_at or dispatch_time
            delivery.started_at = dispatch_time
            _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = "Delivery is now out for delivery."
        elif action == "complete":
            if delivery.status != "out_for_delivery":
                flash("Only active deliveries can be marked delivered.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            if (
                delivery.order.payment_method == "cod"
                and delivery.order.payment_status != "paid"
            ):
                flash(
                    "Record the COD payment before completing this delivery.",
                    "warning",
                )
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            delivery.status = "delivered"
            delivery.order.order_status = "delivered"
            delivery.delivered_at = datetime.now(timezone.utc)
            _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = "Delivery marked as delivered."
        elif action == "cancel":
            if (
                delivery.status != "scheduled"
                or delivery.order.order_status not in {"to_process", "preparing"}
            ):
                flash("Only scheduled deliveries for open orders can be cancelled.", "warning")
                return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))
            delivery.status = "cancelled"
            delivery.order.order_status = "cancelled"
            _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = "Delivery and its order have been cancelled."
        else:
            abort(400)

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Delivery status update failed | owner_id=%s delivery_id=%s action=%s",
                owner_id,
                delivery_id,
                action,
            )
            raise
        publish_delivery_status(
            customer_id=delivery.order.customer_id,
            delivery_id=delivery.delivery_id,
            status=delivery.status,
            accepted=delivery.accepted_at is not None,
            updated_at=datetime.now(timezone.utc),
        )
        flash(success_message, "success")
        return redirect(url_for("owner.delivery_view", delivery_id=delivery_id))

    item_count = db.session.scalar(
        db.select(func.count(DeliveryItem.delivery_item_id)).where(
            DeliveryItem.delivery_id == delivery.delivery_id
        )
    ) or 0
    requested_items_page = max(
        1,
        request.args.get("items_page", 1, type=int) or 1,
    )
    items_total_pages = max(1, ceil(item_count / DELIVERY_PAGE_SIZE))
    items_page = min(requested_items_page, items_total_pages)
    delivery_items = db.session.scalars(
        db.select(DeliveryItem)
        .options(joinedload(DeliveryItem.product))
        .where(DeliveryItem.delivery_id == delivery.delivery_id)
        .order_by(DeliveryItem.delivery_item_id)
        .limit(DELIVERY_PAGE_SIZE)
        .offset((items_page - 1) * DELIVERY_PAGE_SIZE)
    ).unique().all()

    return render_template(
        "delivery/delivery_view.html",
        **_owner_layout_context(owner_id),
        delivery=delivery,
        delivery_items=delivery_items,
        item_count=item_count,
        items_page=items_page,
        items_total_pages=items_total_pages,
        items_page_numbers=range(
            max(1, items_page - 2),
            min(items_total_pages, items_page + 2) + 1,
        ),
        driver_location_fresh=fresh_driver_location(delivery.driver),
        status_label=DELIVERY_STATUS_LABELS.get(delivery.status, "Unknown"),
        can_dispatch=(
            delivery.status == "scheduled"
            and delivery.order.order_status == "preparing"
            and delivery.driver_id is not None
        ),
        can_cancel=(
            delivery.status == "scheduled"
            and delivery.order.order_status in {"to_process", "preparing"}
        ),
        delivery_monitor_url=url_for(
            "delivery.monitor_route_plan",
            delivery_id=delivery.delivery_id,
        ),
        mapbox_public_token=current_app.config.get("MAPBOX_PUBLIC_TOKEN", ""),
    )


@owner_bp.route("/payments", methods=["GET", "POST"])
@login_required
def payments():
    owner_id = _require_approved_store_staff("payments")
    search_term = request.values.get("q", "").strip()[:100]
    status_filter = request.values.get("status", "all").strip().lower()
    valid_status_filters = {"all", "paid", "awaiting_payment", "cod", "in_store"}
    if status_filter not in valid_status_filters:
        abort(400)
    show_all = request.values.get("view") == "all"
    requested_page = max(1, request.values.get("page", 1, type=int) or 1)

    if request.method == "POST":
        order_id = request.form.get("order_id", "").strip()
        order = db.session.scalar(
            db.select(Order).where(
                Order.order_id == order_id,
                Order.owner_id == owner_id,
            )
        )
        if order is None:
            abort(404)

        collection_method = request.form.get("collection_method", "").strip().lower()
        payment_reference = request.form.get("payment_reference", "").strip()[:150]
        raw_amount = request.form.get("amount", "").strip()
        errors = []
        if order.order_status == "cancelled":
            errors.append("Payments cannot be recorded for cancelled orders.")
        if order.payment_status not in {"awaiting_payment", "partial", "failed"}:
            errors.append("This order is already fully paid.")
        if collection_method not in PAYMENT_METHOD_LABELS:
            errors.append("Select a valid payment method.")
        try:
            amount = Decimal(raw_amount)
            if not amount.is_finite() or amount <= 0:
                errors.append("Enter a payment amount greater than zero.")
        except (InvalidOperation, ValueError):
            amount = Decimal("0.00")
            errors.append("Enter a valid payment amount.")

        amount_paid = db.session.scalar(
            db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.owner_id == owner_id,
                Payment.order_id == order.order_id,
                Payment.status.in_(("paid", "partial")),
            )
        ) or Decimal("0.00")
        remaining_amount = order.amount - amount_paid
        if remaining_amount <= 0:
            errors.append("This order has no outstanding balance.")
        elif amount > remaining_amount:
            errors.append("Payment amount cannot exceed the outstanding balance.")

        form_values = {
            "order_id": order.order_id,
            "collection_method": collection_method,
            "payment_reference": payment_reference,
            "amount": raw_amount,
        }
        if errors:
            flash(errors[0], "danger")
            return _render_payments_page(
                owner_id,
                status_filter=status_filter,
                search_term=search_term,
                show_all=show_all,
                page=requested_page,
                record_open=True,
                form_values=form_values,
            )

        payment_status = "paid" if amount == remaining_amount else "partial"
        recorded_at = datetime.now(timezone.utc)
        db.session.add(
            Payment(
                owner_id=owner_id,
                reference_code=f"PAY-{uuid4().hex[:12].upper()}",
                order_id=order.order_id,
                customer_id=order.customer_id,
                customer_name=order.customer_name,
                collection_method=collection_method,
                amount=amount,
                status=payment_status,
                payment_reference=payment_reference or None,
                recorded_by_id=current_user.id,
                paid_at=recorded_at,
                created_at=recorded_at,
            )
        )
        order.payment_status = payment_status
        db.session.commit()
        flash(
            "Payment recorded. The order balance has been updated.",
            "success",
        )
        return redirect(
            url_for(
                "owner.payments",
                status=status_filter,
                q=search_term or None,
                view="all" if show_all else None,
            )
        )

    selected_order_id = request.args.get("order_id", "").strip()
    form_values = {"order_id": selected_order_id} if selected_order_id else None
    return _render_payments_page(
        owner_id,
        status_filter=status_filter,
        search_term=search_term,
        show_all=show_all,
        page=requested_page,
        record_open=request.args.get("record") == "1",
        form_values=form_values,
    )


def _next_order_status(order):
    if order.order_status == "to_process":
        return "preparing"
    if order.order_status == "preparing":
        if order.fulfillment_method == "delivery":
            return "out_for_delivery"
        if order.fulfillment_method == "pickup":
            return "delivered"
    if order.order_status == "out_for_delivery":
        return "delivered"
    return None


def _order_progress_steps(order):
    steps = [
        ("to_process", "To process"),
        ("preparing", "Preparing"),
    ]
    if order.fulfillment_method == "delivery":
        steps.append(("out_for_delivery", "Out for delivery"))
    final_label = "Picked up" if order.fulfillment_method == "pickup" else "Completed"
    steps.append(("delivered", final_label))
    current_index = next(
        (
            index
            for index, (status, _) in enumerate(steps)
            if status == order.order_status
        ),
        -1,
    )
    return [
        {
            "label": label,
            "state": (
                "complete"
                if index < current_index
                or (
                    index == current_index
                    and order.order_status == "delivered"
                )
                else "current"
                if index == current_index
                else "upcoming"
            ),
        }
        for index, (_, label) in enumerate(steps)
    ]


@owner_bp.route(
    "/orders/<string:order_id>/view",
    methods=["GET", "POST"],
)
@login_required
def order_view(order_id):
    owner_id = _require_approved_store_staff("orders")
    order = db.session.scalar(
        db.select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.customer),
        )
        .where(
            Order.order_id == order_id,
            Order.owner_id == owner_id,
        )
    )
    if order is None:
        abort(404)

    delivery = db.session.scalar(
        db.select(Delivery)
        .where(
            Delivery.order_id == order_id,
            Delivery.owner_id == owner_id,
        )
        .order_by(Delivery.created_at.desc(), Delivery.delivery_id.desc())
        .limit(1)
    )

    if request.method == "POST":
        action = request.form.get("action", "")
        next_status = None
        success_message = ""
        if action == "advance":
            next_status = _next_order_status(order)
            if next_status is None:
                flash(
                    "This order cannot move to another status until its fulfillment method is set or its status changes.",
                    "warning",
                )
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            if (
                next_status == "delivered"
                and order.payment_method == "cod"
                and order.payment_status != "paid"
            ):
                flash(
                    "Record the COD payment before completing this delivery.",
                    "warning",
                )
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            order.order_status = next_status
            if delivery and next_status in {"out_for_delivery", "delivered"}:
                delivery.status = next_status
                if next_status == "out_for_delivery":
                    dispatch_time = datetime.now(timezone.utc)
                    delivery.accepted_at = delivery.accepted_at or dispatch_time
                    delivery.started_at = delivery.started_at or dispatch_time
                else:
                    delivery.delivered_at = datetime.now(timezone.utc)
                _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = (
                "Order marked as completed."
                if next_status == "delivered"
                else f"Order moved to {ORDER_STATUS_LABELS[next_status].lower()}."
            )
        elif action == "cancel":
            if order.order_status not in {"to_process", "preparing"}:
                flash(
                    "Only orders that are to process or preparing can be cancelled.",
                    "warning",
                )
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            order.order_status = "cancelled"
            if delivery and delivery.status != "delivered":
                delivery.status = "cancelled"
                _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = "Order cancelled."
        elif action == "set_fulfillment":
            fulfillment_method = request.form.get("fulfillment_method", "").strip()
            if (
                order.fulfillment_method is not None
                or order.order_status not in {"to_process", "preparing"}
                or fulfillment_method not in {"delivery", "pickup"}
            ):
                abort(400)
            order.fulfillment_method = fulfillment_method
            success_message = "Fulfillment method saved."
        else:
            abort(400)

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Order update failed | owner_id=%s order_id=%s action=%s",
                owner_id,
                order_id,
                action,
            )
            raise
        flash(success_message, "success")
        return redirect(url_for("owner.order_view", order_id=order.order_id))

    now = _owner_local_time(datetime.now(timezone.utc))
    created_at = _owner_local_time(order.created_at)
    next_status = _next_order_status(order)
    action_labels = {
        "preparing": "Start processing",
        "out_for_delivery": "Mark out for delivery",
        "delivered": (
            "Complete pickup"
            if order.fulfillment_method == "pickup"
            else "Mark as delivered"
        ),
    }
    payment_labels = {
        "awaiting_payment": "Awaiting payment",
        "paid": "Paid",
        "partial": "Partially paid",
        "failed": "Payment failed",
    }
    return render_template(
        "staff/order_view.html",
        current_year=now.year,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
        orders_count=db.session.scalar(
            db.select(func.count(Order.order_id)).where(Order.owner_id == owner_id)
        )
        or 0,
        order=order,
        delivery=delivery,
        status_label=ORDER_STATUS_LABELS.get(order.order_status, "Unknown"),
        payment_label=payment_labels.get(order.payment_status, "Unknown"),
        fulfillment_label={
            "delivery": "Delivery",
            "pickup": "Pickup",
        }.get(order.fulfillment_method, "Not set"),
        created_at_label=created_at.strftime("%d %b %Y, %I:%M %p").lstrip("0")
        if created_at
        else "—",
        progress_steps=_order_progress_steps(order),
        next_action=action_labels.get(next_status),
        can_cancel=order.order_status in {"to_process", "preparing"},
        needs_fulfillment=(
            order.fulfillment_method is None
            and order.order_status in {"to_process", "preparing"}
        ),
        order_contact=(
            delivery.contact_number
            if delivery and delivery.contact_number
            else order.customer.phone
            if order.customer and order.customer.phone
            else "—"
        ),
    )


@owner_bp.get("/quotations")
@login_required
def quotations():
    owner_id = _require_approved_store_staff("quotations")
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "all").strip().lower()
    valid_status_filters = {"all", "to_review", "draft", "sent", "accepted"}
    if status_filter not in valid_status_filters:
        abort(400)

    show_all = request.args.get("view") == "all"
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    quotation_status_counts = dict(
        db.session.execute(
            db.select(Quotation.status, func.count(Quotation.quotation_id))
            .where(Quotation.owner_id == owner_id)
            .group_by(Quotation.status)
        ).all()
    )
    quotation_count = sum(quotation_status_counts.values())
    tab_counts = {
        "all": quotation_count,
        "to_review": quotation_status_counts.get("to_review", 0),
        "draft": quotation_status_counts.get("draft", 0),
        "sent": quotation_status_counts.get("sent", 0),
        "accepted": quotation_status_counts.get("accepted", 0)
        + quotation_status_counts.get("preparing", 0),
    }

    quotation_filters = [Quotation.owner_id == owner_id]
    if status_filter == "accepted":
        quotation_filters.append(Quotation.status.in_(("accepted", "preparing")))
    elif status_filter != "all":
        quotation_filters.append(Quotation.status == status_filter)
    if search_term:
        escaped_search = (
            search_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        search_pattern = f"%{escaped_search}%"
        quotation_filters.append(
            or_(
                Quotation.quotation_number.ilike(search_pattern, escape="\\"),
                Quotation.customer_name.ilike(search_pattern, escape="\\"),
                Quotation.project_name.ilike(search_pattern, escape="\\"),
            )
        )

    filtered_quotation_count = db.session.scalar(
        db.select(func.count(Quotation.quotation_id)).where(*quotation_filters)
    ) or 0
    page_size = QUOTATION_PAGE_SIZE if show_all else QUOTATION_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_quotation_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    quotation_rows = db.session.scalars(
        db.select(Quotation)
        .options(
            selectinload(Quotation.items).selectinload(QuotationItem.product)
        )
        .where(*quotation_filters)
        .order_by(Quotation.created_at.desc(), Quotation.quotation_id.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    now = _owner_local_time(datetime.now(timezone.utc))
    rows = []
    for quotation in quotation_rows:
        received_at = _owner_local_time(quotation.created_at)
        rows.append(
            {
                "quotation": quotation,
                "received_label": (
                    "Today"
                    if received_at and received_at.date() == now.date()
                    else received_at.strftime("%d %b") if received_at else "—"
                ),
                "item_count": len(quotation.items),
                "first_item": quotation.items[0] if quotation.items else None,
                "status_label": {
                    "to_review": "To review",
                    "draft": "Draft",
                    "sent": "Sent",
                    "accepted": "Accepted",
                    "preparing": "Preparing",
                    "declined": "Declined",
                    "expired": "Expired",
                }.get(quotation.status, "Unknown"),
                "action": (
                    "Prepare"
                    if quotation.status == "to_review"
                    else "Edit"
                    if quotation.status == "draft"
                    else "View"
                ),
            }
        )

    return render_template(
        "staff/quotations.html",
        current_year=now.year,
        pending_quotations_count=tab_counts["to_review"],
        search_term=search_term,
        status_filter=status_filter,
        tab_counts=tab_counts,
        quotation_rows=rows,
        filtered_quotation_count=filtered_quotation_count,
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=(
            list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
            if show_all
            else []
        ),
    )


def _quotation_money(value, field_label, errors):
    try:
        amount = Decimal(value)
        if (
            not amount.is_finite()
            or amount < 0
            or amount > Decimal("9999999999.99")
            or amount.quantize(Decimal("0.01")) != amount
        ):
            raise InvalidOperation
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        errors.append(f"Enter a valid {field_label} with no more than 2 decimal places.")
        return None


def _render_quotation_prepare(
    owner_id,
    quotation,
    form_values=None,
    item_values=None,
    errors=None,
    status=200,
    is_new_quotation=False,
):
    products = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.measurement_unit))
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
        .order_by(Product.product_name, Product.product_id)
    ).all()
    product_by_id = {product.product_id: product for product in products}
    customers = db.session.scalars(
        db.select(User)
        .where(
            User.role == UserRole.CUSTOMER.value,
            User.id.in_(
                db.select(Quotation.customer_id).where(
                    Quotation.owner_id == owner_id
                )
            ),
        )
        .order_by(User.first_name, User.last_name, User.id)
    ).all()
    unit_options = db.session.scalars(
        db.select(MeasurementUnit.abbreviation)
        .where(MeasurementUnit.status == "active")
        .order_by(MeasurementUnit.abbreviation)
    ).all()
    for product in products:
        if (
            product.measurement_unit
            and product.measurement_unit.abbreviation not in unit_options
        ):
            unit_options.append(product.measurement_unit.abbreviation)
    if not unit_options:
        unit_options.append("unit")
    now = _owner_local_time(datetime.now(timezone.utc))
    if form_values is None:
        form_values = {
            "customer_id": str(quotation.customer_id or ""),
            "customer_name": quotation.customer_name or "",
            "project_name": quotation.project_name or "",
            "contact_number": quotation.contact_number or "",
            "email_address": quotation.email_address or "",
            "fulfillment_method": quotation.fulfillment_method or "delivery",
            "valid_until": (
                quotation.valid_until.isoformat()
                if quotation.valid_until
                else (now.date() + timedelta(days=7)).isoformat()
            ),
            "delivery_address": quotation.delivery_address or "",
            "message_to_customer": quotation.message_to_customer or "",
            "delivery_fee": str(quotation.delivery_fee or Decimal("0.00")),
            "discount": str(quotation.discount or Decimal("0.00")),
        }
    try:
        validity_date = date.fromisoformat(form_values["valid_until"])
        validity_display = validity_date.strftime("%d %b %Y")
    except ValueError:
        validity_display = form_values["valid_until"] or "Not set"
    if item_values is None:
        item_values = []
        for item in quotation.items:
            product_id = item.product_id if item.product_id in product_by_id else ""
            if not product_id:
                matching_product = next(
                    (
                        product
                        for product in products
                        if product.product_name.casefold()
                        == item.product_name.casefold()
                        and (product.specification or "").casefold()
                        == (item.specification or "").casefold()
                    ),
                    None,
                )
                product_id = matching_product.product_id if matching_product else ""
            item_values.append(
                {
                    "item_id": str(item.quotation_item_id),
                    "product_id": str(product_id),
                    "specification": item.specification or "",
                    "quantity": str(item.quantity),
                    "unit": item.unit or "",
                    "unit_price": str(item.unit_price),
                }
            )
        if not item_values and not is_new_quotation:
            item_values = [
                {
                    "item_id": "",
                    "product_id": "",
                    "specification": "",
                    "quantity": "1",
                    "unit": unit_options[0] if unit_options else "",
                    "unit_price": "",
                }
            ]
    for item_value in item_values:
        if item_value.get("unit") and item_value["unit"] not in unit_options:
            unit_options.append(item_value["unit"])

    return (
        render_template(
            "staff/quotation_prepare.html",
            current_year=now.year,
            pending_quotations_count=db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            ) or 0,
            quotation=quotation,
            is_new_quotation=is_new_quotation,
            products=products,
            product_by_id=product_by_id,
            customers=customers,
            unit_options=unit_options,
            form_values=form_values,
            validity_display=validity_display,
            item_values=item_values,
            errors=errors or [],
        ),
        status,
    )


@owner_bp.route(
    "/quotations/new",
    defaults={"quotation_id": None},
    methods=["GET", "POST"],
)
@owner_bp.route("/quotations/<int:quotation_id>/prepare", methods=["GET", "POST"])
@login_required
def quotation_prepare(quotation_id):
    owner_id = _require_approved_store_staff("quotations")
    is_new_quotation = quotation_id is None
    if is_new_quotation:
        quotation = Quotation(
            owner_id=owner_id,
            quotation_number=_generate_quotation_number(owner_id),
            customer_name="",
            status="draft",
        )
    else:
        quotation = db.session.scalar(
            db.select(Quotation)
            .options(selectinload(Quotation.items), selectinload(Quotation.customer))
            .where(
                Quotation.quotation_id == quotation_id,
                Quotation.owner_id == owner_id,
            )
        )
    if quotation is None:
        abort(404)
    if not is_new_quotation and quotation.status not in {"to_review", "draft"}:
        abort(404)
    if request.method == "GET":
        return _render_quotation_prepare(
            owner_id,
            quotation,
            is_new_quotation=is_new_quotation,
        )

    action = request.form.get("action", "")
    errors = []
    form_values = {
        "customer_id": request.form.get("customer_id", "").strip(),
        "customer_name": request.form.get("customer_name", "").strip(),
        "project_name": request.form.get("project_name", "").strip(),
        "contact_number": request.form.get("contact_number", "").strip(),
        "email_address": request.form.get("email_address", "").strip(),
        "fulfillment_method": request.form.get("fulfillment_method", "").strip(),
        "valid_until": request.form.get("valid_until", "").strip(),
        "delivery_address": request.form.get("delivery_address", "").strip(),
        "message_to_customer": request.form.get("message_to_customer", "").strip(),
        "delivery_fee": request.form.get("delivery_fee", "").strip(),
        "discount": request.form.get("discount", "").strip(),
    }
    item_ids = request.form.getlist("item_id[]")
    product_ids = request.form.getlist("product_id[]")
    quantities = request.form.getlist("quantity[]")
    units = request.form.getlist("unit[]")
    unit_prices = request.form.getlist("unit_price[]")
    item_values = [
        {
            "item_id": item_ids[index] if index < len(item_ids) else "",
            "product_id": product_ids[index] if index < len(product_ids) else "",
            "specification": "",
            "quantity": quantities[index] if index < len(quantities) else "",
            "unit": units[index] if index < len(units) else "",
            "unit_price": unit_prices[index] if index < len(unit_prices) else "",
        }
        for index in range(
            max(
                len(item_ids),
                len(product_ids),
                len(quantities),
                len(units),
                len(unit_prices),
            )
        )
    ]

    if action not in {"save_draft", "send"}:
        errors.append("Choose Save Draft or Send Quotation.")
    if not form_values["customer_name"] or len(form_values["customer_name"]) > 150:
        errors.append("Customer name is required and must be 150 characters or fewer.")
    if not form_values["project_name"] or len(form_values["project_name"]) > 150:
        errors.append("Project name is required and must be 150 characters or fewer.")
    if not form_values["contact_number"] or len(form_values["contact_number"]) > 50:
        errors.append("Contact number is required and must be 50 characters or fewer.")
    if len(form_values["email_address"]) > 150:
        errors.append("Email address must be 150 characters or fewer.")
    if form_values["email_address"]:
        parsed_email = parseaddr(form_values["email_address"])[1]
        if (
            not parsed_email
            or parsed_email.casefold() != form_values["email_address"].casefold()
            or "\r" in form_values["email_address"]
            or "\n" in form_values["email_address"]
        ):
            errors.append("Enter a valid email address.")
    if action == "send" and not form_values["email_address"]:
        errors.append("Email address is required to send the quotation.")
    if len(form_values["delivery_address"]) > 1000:
        errors.append("Delivery address must be 1,000 characters or fewer.")
    if len(form_values["message_to_customer"]) > 2000:
        errors.append("Message must be 2,000 characters or fewer.")
    if form_values["fulfillment_method"] not in {"delivery", "pickup"}:
        errors.append("Choose Delivery or Pickup.")
    if (
        form_values["fulfillment_method"] == "delivery"
        and not form_values["delivery_address"]
    ):
        errors.append("Delivery address is required for delivery.")

    valid_until = None
    try:
        valid_until = date.fromisoformat(form_values["valid_until"])
        if valid_until < _owner_local_time(datetime.now(timezone.utc)).date():
            errors.append("Quotation validity date cannot be in the past.")
    except ValueError:
        errors.append("Choose a valid quotation validity date.")

    customer_id = None
    if form_values["customer_id"]:
        try:
            customer_id = int(form_values["customer_id"])
        except ValueError:
            errors.append("Choose a valid customer.")
        else:
            valid_customer_id = db.session.scalar(
                db.select(User.id)
                .join(Quotation, Quotation.customer_id == User.id)
                .where(
                    User.id == customer_id,
                    User.role == UserRole.CUSTOMER.value,
                    Quotation.owner_id == owner_id,
                )
            )
            if valid_customer_id is None:
                errors.append("Choose a customer connected to one of your quotations.")

    delivery_fee = _quotation_money(
        form_values["delivery_fee"] or "0",
        "delivery fee",
        errors,
    )
    discount = _quotation_money(
        form_values["discount"] or "0",
        "discount",
        errors,
    )
    products = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.measurement_unit))
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
    ).all()
    product_by_id = {product.product_id: product for product in products}
    existing_items = {
        item.quotation_item_id: item for item in quotation.items
    }
    parsed_items = []
    seen_item_ids = set()
    if len(product_ids) > 50:
        errors.append("A quotation can contain no more than 50 materials.")
    if len(
        {
            len(item_ids),
            len(product_ids),
            len(quantities),
            len(units),
            len(unit_prices),
        }
    ) > 1:
        errors.append("Quotation material rows are incomplete. Review each row and try again.")
    for index, product_value in enumerate(product_ids[:50]):
        item_id_value = item_ids[index] if index < len(item_ids) else ""
        quantity_value = quantities[index] if index < len(quantities) else ""
        unit_value = units[index].strip() if index < len(units) else ""
        unit_price_value = unit_prices[index] if index < len(unit_prices) else ""
        if not product_value.strip():
            if item_id_value.strip():
                errors.append("Choose an active product for each saved material.")
            continue
        try:
            product_id = int(product_value)
        except ValueError:
            errors.append("Choose an active product from your store.")
            continue
        product = product_by_id.get(product_id)
        if product is None:
            errors.append("Choose an active product from your store.")
            continue
        item_id = None
        if item_id_value.strip():
            try:
                item_id = int(item_id_value)
            except ValueError:
                errors.append("Quotation material reference is invalid.")
                continue
            if item_id not in existing_items or item_id in seen_item_ids:
                errors.append("Quotation material reference is invalid.")
                continue
            seen_item_ids.add(item_id)
        try:
            quantity = int(quantity_value)
            if quantity < 1 or quantity > 99999999:
                raise ValueError
        except ValueError:
            errors.append(
                "Each material quantity must be a whole number between 1 and 99,999,999."
            )
            continue
        unit_price = _quotation_money(
            unit_price_value,
            "unit price",
            errors,
        )
        if not unit_value or len(unit_value) > 50:
            errors.append("Choose a valid unit for each material.")
            continue
        if unit_price is None:
            continue
        line_total = (Decimal(quantity) * unit_price).quantize(Decimal("0.01"))
        if line_total > Decimal("9999999999.99"):
            errors.append("Material line total exceeds the supported quotation amount.")
            continue
        parsed_items.append(
            {
                "item_id": item_id,
                "product": product,
                "quantity": quantity,
                "unit": unit_value,
                "unit_price": unit_price,
                "line_total": line_total,
            }
        )

    if action == "send" and not parsed_items:
        errors.append("Add at least one valid material before sending the quotation.")
    subtotal = sum(
        (item["line_total"] for item in parsed_items),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    if subtotal > Decimal("9999999999.99"):
        errors.append("Quotation subtotal exceeds the supported amount.")
    if delivery_fee is not None and discount is not None:
        if discount > subtotal + delivery_fee:
            errors.append("Discount cannot be greater than the subtotal and delivery fee.")
        quotation_total = max(
            Decimal("0.00"),
            subtotal + delivery_fee - discount,
        ).quantize(Decimal("0.01"))
        if quotation_total > Decimal("9999999999.99"):
            errors.append("Quotation total exceeds the supported amount.")
    else:
        quotation_total = Decimal("0.00")

    if errors:
        return _render_quotation_prepare(
            owner_id,
            quotation,
            form_values=form_values,
            item_values=item_values,
            errors=errors,
            status=400,
            is_new_quotation=is_new_quotation,
        )

    quotation.customer_id = customer_id
    quotation.customer_name = form_values["customer_name"]
    quotation.project_name = form_values["project_name"]
    quotation.contact_number = form_values["contact_number"]
    quotation.email_address = form_values["email_address"] or None
    quotation.fulfillment_method = form_values["fulfillment_method"]
    quotation.valid_until = valid_until
    quotation.delivery_address = form_values["delivery_address"] or None
    quotation.message_to_customer = form_values["message_to_customer"] or None
    quotation.subtotal = subtotal
    quotation.delivery_fee = delivery_fee
    quotation.discount = discount
    quotation.quotation_total = quotation_total
    quotation.prepared_by_id = current_user.id
    quotation.status = "draft"
    if is_new_quotation:
        db.session.add(quotation)

    for parsed_item in parsed_items:
        if parsed_item["item_id"] is not None:
            item = existing_items[parsed_item["item_id"]]
        else:
            item = QuotationItem(quotation=quotation)
            db.session.add(item)
        item.product = parsed_item["product"]
        item.product_name = parsed_item["product"].product_name
        item.specification = parsed_item["product"].specification
        item.quantity = parsed_item["quantity"]
        item.unit = parsed_item["unit"]
        item.unit_price = parsed_item["unit_price"]
        item.line_total = parsed_item["line_total"]
    kept_item_ids = {
        parsed_item["item_id"]
        for parsed_item in parsed_items
        if parsed_item["item_id"] is not None
    }
    for existing_item in existing_items.values():
        if existing_item.quotation_item_id not in kept_item_ids:
            db.session.delete(existing_item)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Quotation preparation failed | owner_id=%s quotation_id=%s",
            owner_id,
            quotation_id or quotation.quotation_number,
        )
        raise
    if action == "send":
        quote_items = [
            {
                "product_name": item["product"].product_name,
                "specification": item["product"].specification,
                "quantity": item["quantity"],
                "unit": item["unit"],
                "unit_price": item["unit_price"],
                "line_total": item["line_total"],
            }
            for item in parsed_items
        ]
        email_context = {
            "quotation": quotation,
            "store_name": current_user.store_name or "BuildCompare Store",
            "items": quote_items,
            "subtotal": subtotal,
            "delivery_fee": delivery_fee,
            "discount": discount,
            "quotation_total": quotation_total,
            "valid_until": valid_until,
        }
        text_body = render_template("emails/quotation.txt", **email_context)
        html_body = render_template("emails/quotation.html", **email_context)
        safe_quotation_number = (
            quotation.quotation_number.replace("\r", " ").replace("\n", " ").strip()
        )
        email_sent = send_platform_email(
            form_values["email_address"],
            f"Your BuildCompare quotation {safe_quotation_number}",
            text_body,
            html_body,
        )
        if not email_sent:
            flash(
                "Quotation saved as a draft, but the email could not be sent. Check the email service settings and try again.",
                "warning",
            )
            return redirect(
                url_for(
                    "owner.quotation_prepare",
                    quotation_id=quotation.quotation_id,
                )
            )
        quotation.status = "sent"
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Quotation email sent but status update failed | owner_id=%s quotation_id=%s",
                owner_id,
                quotation_id,
            )
            flash(
                "The email was sent, but the quotation status could not be updated. Please review it.",
                "warning",
            )
            return redirect(url_for("owner.quotations"))
    flash(
        "Quotation emailed to the customer and marked as sent."
        if action == "send"
        else "Quotation saved as a draft.",
        "success",
    )
    return redirect(url_for("owner.quotations"))


@owner_bp.get("/quotations/<int:quotation_id>/view")
@login_required
def quotation_view(quotation_id):
    owner_id = _require_approved_store_staff("quotations")
    quotation = db.session.scalar(
        db.select(Quotation)
        .options(
            selectinload(Quotation.items).selectinload(QuotationItem.product),
            selectinload(Quotation.prepared_by),
        )
        .where(
            Quotation.quotation_id == quotation_id,
            Quotation.owner_id == owner_id,
        )
    )
    if quotation is None:
        abort(404)

    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    store_address = (
        ", ".join(
            part.strip()
            for part in (
                store.street_address,
                store.barangay,
                store.city_municipality,
                store.province,
                store.postal_code,
            )
            if part and part.strip()
        )
        if store
        else ""
    )
    issued_at = _owner_local_time(quotation.created_at)
    status_labels = {
        "to_review": "To review",
        "draft": "Draft",
        "sent": "Sent",
        "accepted": "Accepted",
        "preparing": "Preparing",
        "declined": "Declined",
        "expired": "Expired",
    }

    return render_template(
        "staff/quotation_view.html",
        current_year=_owner_local_time(datetime.now(timezone.utc)).year,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
        quotation=quotation,
        items=quotation.items,
        store_name=(
            store.store_name
            if store
            else current_user.store_name or "Store name not set"
        ),
        store_business_type=(
            store.business_type
            if store
            else "Hardware & Construction Supply"
        ),
        store_address=(
            store_address
            or current_user.store_location
            or "Store address not set"
        ),
        store_phone=(
            store.phone_number if store else current_user.phone or "—"
        ),
        store_email=(
            store.email_address if store else current_user.email or "—"
        ),
        issued_at_label=issued_at.strftime("%d %b %Y") if issued_at else "—",
        valid_until_label=(
            quotation.valid_until.strftime("%d %b %Y")
            if quotation.valid_until
            else "—"
        ),
        prepared_by_name=(
            quotation.prepared_by.full_name if quotation.prepared_by else "—"
        ),
        status_label=status_labels.get(quotation.status, "Unknown"),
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
            "staff/inventory.html",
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
    owner_id = _require_approved_store_staff("inventory")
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


def _validate_catalog_category_ids(form, owner_id, item=None, catalog_type=None):
    raw_category_ids = form.getlist("category_ids")
    category_ids = []
    errors = []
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

    if item is not None and not errors and catalog_type in {"unit", "classification"}:
        current_category_ids = {
            category.category_id
            for category in item.categories
            if category.owner_id == owner_id
        }
        removed_category_ids = current_category_ids.difference(category_ids)
        if removed_category_ids:
            product_catalog_id = (
                Product.measurement_unit_id
                if catalog_type == "unit"
                else Product.classification_id
            )
            item_id = (
                item.unit_id
                if catalog_type == "unit"
                else item.classification_id
            )
            product_in_removed_category = db.session.scalar(
                db.select(Product.product_id)
                .where(
                    Product.owner_id == owner_id,
                    Product.category_id.in_(removed_category_ids),
                    product_catalog_id == item_id,
                )
                .limit(1)
            )
            if product_in_removed_category is not None:
                catalog_label = (
                    "measurement unit" if catalog_type == "unit" else "classification"
                )
                errors.append(
                    f"Cannot remove categories where products still use this {catalog_label}."
                )

    return category_ids, errors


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
        category_ids, category_errors = _validate_catalog_category_ids(
            form,
            owner_id,
            item=item,
            catalog_type=catalog_type,
        )
        values["category_ids"] = category_ids
        errors.extend(category_errors)
    else:
        values["description"] = form.get("description", "").strip()
        if len(values["description"]) > 2000:
            errors.append("Description must be 2,000 characters or fewer.")
        if catalog_type == "classification":
            category_ids, category_errors = _validate_catalog_category_ids(
                form,
                owner_id,
                item=item,
                catalog_type=catalog_type,
            )
            values["category_ids"] = category_ids
            errors.extend(category_errors)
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
        if catalog_type in {"unit", "classification"}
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
    if catalog_type in {"unit", "classification"}:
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
        db.select(MeasurementUnit)
        .options(selectinload(MeasurementUnit.categories))
        .order_by(MeasurementUnit.status, MeasurementUnit.unit_name)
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
    catalog_category_options = db.session.scalars(
        db.select(Category)
        .where(Category.owner_id == owner_id)
        .order_by(Category.category_name)
    ).all()
    measurement_unit_category_names = {
        unit.unit_id: [
            category.category_name
            for category in unit.categories
            if category.owner_id == owner_id
        ]
        for unit in measurement_units
    }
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
        if catalog_type in {"unit", "classification"}:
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
                for category in catalog_category_options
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
            measurement_unit_category_names=measurement_unit_category_names,
            classifications=classifications,
            classification_listing_counts=classification_listing_counts,
            catalog_category_options=catalog_category_options,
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
