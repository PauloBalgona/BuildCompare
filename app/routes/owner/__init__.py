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
from app.models.delivery import Delivery, DeliveryItem, Driver
from app.models.orders import Order, OrderItem
from app.models.payments import Payment
from app.models.product import Product
from app.models.quotations import Quotation, QuotationItem
from app.models.sales import WalkInSale, WalkInSaleItem
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.realtime import publish_delivery_status
from app.services import product_image_storage
from app.services.delivery_routing import DeliveryRoutingError, geocode_address
from app.services.delivery_tracking import fresh_driver_location
from app.services.paymongo import PayMongoError, expire_checkout_session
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
    "refunded": "Refunded",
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
    "paid": "Paid",
    "processing": "Processing",
    "preparing": "Preparing",
    "ready_for_delivery": "Ready for delivery",
    "out_for_delivery": "Out for delivery",
    "delivered": "Delivered",
    "completed": "Completed",
    "cancelled": "Cancelled",
    "refunded": "Refunded",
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
    return product_image_storage.upload_category_image(image)


def _delete_category_image(image_url):
    if product_image_storage.is_supabase_category_image(image_url):
        product_image_storage.delete_category_image(image_url)
        return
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
    except (OSError, product_image_storage.ProductImageStorageError):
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


def _cancel_order_and_restore_stock(order, *, allow_paid_paymongo=False):
    locked_order = db.session.scalar(
        db.select(Order)
        .where(
            Order.order_id == order.order_id,
            Order.owner_id == order.owner_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_order is None or locked_order.order_status not in (
        *Order.OPEN_STATUSES,
        "ready_for_delivery",
    ):
        return False

    if (
        locked_order.payment_method == "paymongo"
        and locked_order.payment_status == "paid"
        and not allow_paid_paymongo
    ):
        return False
    if (
        locked_order.payment_method == "paymongo"
        and locked_order.payment_status != "paid"
    ):
        payment = db.session.scalar(
            db.select(Payment)
            .where(
                Payment.order_id == locked_order.order_id,
                Payment.owner_id == locked_order.owner_id,
            )
            .with_for_update()
        )
        if payment and payment.checkout_session_id:
            secret_key = current_app.config.get("PAYMONGO_SECRET_KEY", "")
            mode = current_app.config.get("PAYMONGO_MODE", "test")
            expected_prefix = "sk_live_" if mode == "live" else "sk_test_"
            expected_livemode = mode == "live"
            if (
                mode not in {"test", "live"}
                or not isinstance(secret_key, str)
                or not secret_key.startswith(expected_prefix)
                or payment.provider_livemode is not expected_livemode
            ):
                return False
            try:
                expire_checkout_session(
                    secret_key,
                    payment.checkout_session_id,
                    timeout=current_app.config.get(
                        "PAYMONGO_REQUEST_TIMEOUT_SECONDS",
                        15,
                    ),
                )
            except PayMongoError as exc:
                current_app.logger.warning(
                    "PayMongo Checkout Session could not be expired | order_id=%s error=%s",
                    locked_order.order_id,
                    exc,
                )
                return False
            payment.status = "failed"
            locked_order.payment_status = "failed"

    if locked_order.order_source == "online":
        requested_quantities = dict(
            db.session.execute(
                db.select(OrderItem.product_id, func.sum(OrderItem.quantity))
                .where(
                    OrderItem.order_id == locked_order.order_id,
                    OrderItem.product_id.is_not(None),
                )
                .group_by(OrderItem.product_id)
            ).all()
        )
        products = db.session.scalars(
            db.select(Product)
            .where(
                Product.product_id.in_(requested_quantities),
                Product.owner_id == locked_order.owner_id,
            )
            .with_for_update()
        ).all()
        for product in products:
            quantity = int(requested_quantities[product.product_id])
            product.stock_quantity += quantity
            _record_stock_movement(
                product,
                quantity,
                "Cancelled online order",
                locked_order.order_id,
            )

    previous_status = locked_order.order_status
    locked_order.order_status = "cancelled"
    from app.services.order_workflow import record_order_activity

    record_order_activity(
        locked_order,
        "status",
        actor_id=current_user.id,
        from_status=previous_status,
        to_status="cancelled",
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




from app.routes.owner.catalog import (
    _catalog_modal_from_query,
    _managed_catalog_item_or_404,
    _managed_catalog_type,
    _managed_catalog_values,
    _render_categories_page,
    _save_managed_catalog_item,
    _validate_catalog_category_ids,
    _validate_managed_catalog_form,
    catalog_item_create,
    catalog_item_edit,
    categories,
)
from app.routes.owner.deliveries import (
    _delivery_form_values,
    _eligible_delivery_orders,
    _refresh_delivery_driver,
    _render_delivery_form,
    _resolve_delivery_coordinates,
    _validate_delivery_form,
    deliveries,
    delivery_create,
    delivery_edit,
    delivery_view,
)
from app.routes.owner.inventory import (
    _render_inventory_page,
    inventory,
)
from app.routes.owner.orders import (
    _next_order_status,
    _order_progress_steps,
    _render_payments_page,
    order_view,
    orders,
    payments,
)
from app.routes.owner.quotations import (
    _quotation_money,
    _render_quotation_prepare,
    quotation_prepare,
    quotation_view,
    quotations,
)
from app.routes.owner.reports import (
    _owner_report_data,
    _owner_report_period,
    _report_csv_text,
    report_export,
    reports,
)
from app.routes.owner.store_details import (
    _render_store_details_edit,
    _store_details_form_values,
    _validate_store_details_form,
    store_details,
    store_details_edit,
)
from app.routes.owner.team import (
    _render_team_access_page,
    _send_team_invitation,
    _staff_live_version,
    _team_account_status,
    account_settings,
    owner_live_state,
    team_access,
    team_account,
    team_delivery_update,
    team_live_state,
    team_member_manage,
    team_member_resend_invite,
    team_workspace,
)
from app.routes.owner.walk_in_sales import (
    _commit_walk_in_sale,
    _latest_walk_in_draft,
    _new_walk_in_sale,
    _walk_in_sale_for_owner,
    _walk_in_sale_total,
    walk_in_sales,
)
