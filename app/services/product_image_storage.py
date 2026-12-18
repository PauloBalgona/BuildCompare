import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from uuid import uuid4

from flask import current_app
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

SUPABASE_IMAGE_PREFIX = "supabase:"
PRODUCT_OBJECT_PREFIX = "products/"
CATEGORY_OBJECT_PREFIX = "categories/"
IMAGE_OBJECT_PREFIXES = (
    PRODUCT_OBJECT_PREFIX,
    CATEGORY_OBJECT_PREFIX,
)
_PRODUCT_IMAGE_MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


class ProductImageStorageError(RuntimeError):
    pass


def is_supabase_product_image(image_reference: str | None) -> bool:
    return bool(
        image_reference
        and image_reference.startswith(
            f"{SUPABASE_IMAGE_PREFIX}{PRODUCT_OBJECT_PREFIX}"
        )
    )


def is_supabase_category_image(image_reference: str | None) -> bool:
    return bool(
        image_reference
        and image_reference.startswith(
            f"{SUPABASE_IMAGE_PREFIX}{CATEGORY_OBJECT_PREFIX}"
        )
    )


def is_supabase_image(image_reference: str | None) -> bool:
    return is_supabase_product_image(image_reference) or is_supabase_category_image(
        image_reference
    )


def _storage_path(
    image_reference: str,
    allowed_prefixes: tuple[str, ...] = IMAGE_OBJECT_PREFIXES,
) -> str:
    path = image_reference[len(SUPABASE_IMAGE_PREFIX) :]
    parts = path.split("/")
    if (
        not any(path.startswith(prefix) for prefix in allowed_prefixes)
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise ProductImageStorageError("Invalid Supabase image path.")
    return path


def _storage_settings(*, require_service_key: bool = True) -> tuple[str, str, str]:
    supabase_url = current_app.config.get("SUPABASE_URL", "").strip().rstrip("/")
    bucket = current_app.config.get("SUPABASE_STORAGE_BUCKET", "").strip()
    service_key = current_app.config.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if (
        not supabase_url.startswith(("https://", "http://"))
        or not bucket
        or (require_service_key and not service_key)
    ):
        raise ProductImageStorageError(
            "Supabase Storage is not fully configured for product and category images."
        )
    return supabase_url, bucket, service_key


def public_product_image_url(image_reference: str) -> str | None:
    if not is_supabase_product_image(image_reference):
        return None
    supabase_url = current_app.config.get("SUPABASE_URL", "").strip().rstrip("/")
    bucket = current_app.config.get("SUPABASE_STORAGE_BUCKET", "").strip()
    if not supabase_url.startswith(("https://", "http://")) or not bucket:
        return None
    try:
        path = _storage_path(image_reference, (PRODUCT_OBJECT_PREFIX,))
    except ProductImageStorageError:
        current_app.logger.warning(
            "Invalid Supabase product image reference | image_reference=%s",
            image_reference,
        )
        return None
    return (
        f"{supabase_url}/storage/v1/object/public/"
        f"{quote(bucket, safe='')}/{quote(path, safe='/')}"
    )


def _download_image(
    image_reference: str,
    allowed_prefixes: tuple[str, ...],
    image_label: str,
) -> tuple[bytes, str]:
    path = _storage_path(image_reference, allowed_prefixes)
    extension = os.path.splitext(path)[1].lower()
    content_type = _PRODUCT_IMAGE_MIME_TYPES.get(extension)
    if content_type is None:
        raise ProductImageStorageError(f"Unsupported {image_label} image format.")

    supabase_url, bucket, service_key = _storage_settings()
    object_url = (
        f"{supabase_url}/storage/v1/object/"
        f"{quote(bucket, safe='')}/{quote(path, safe='/')}"
    )
    storage_request = Request(
        object_url,
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
        },
        method="GET",
    )
    try:
        with urlopen(
            storage_request,
            timeout=current_app.config.get("SUPABASE_STORAGE_TIMEOUT_SECONDS", 15),
        ) as response:
            return response.read(), content_type
    except HTTPError as exc:
        raise ProductImageStorageError(
            f"Supabase Storage image retrieval failed with HTTP {exc.code}."
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ProductImageStorageError(
            f"Could not reach Supabase Storage to retrieve a {image_label} image."
        ) from exc


def download_product_image(image_reference: str) -> tuple[bytes, str]:
    return _download_image(
        image_reference,
        (PRODUCT_OBJECT_PREFIX,),
        "product",
    )


def download_category_image(image_reference: str) -> tuple[bytes, str]:
    return _download_image(
        image_reference,
        (CATEGORY_OBJECT_PREFIX,),
        "category",
    )


def download_image(image_reference: str) -> tuple[bytes, str]:
    return _download_image(image_reference, IMAGE_OBJECT_PREFIXES, "stored")


def _send_storage_request(request: Request, action: str) -> None:
    timeout = current_app.config.get("SUPABASE_STORAGE_TIMEOUT_SECONDS", 15)
    try:
        with urlopen(request, timeout=timeout) as response:
            response.read()
    except HTTPError as exc:
        raise ProductImageStorageError(
            f"Supabase Storage {action} failed with HTTP {exc.code}."
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ProductImageStorageError(
            f"Could not reach Supabase Storage to {action} an image."
        ) from exc


def _upload_image(
    image: FileStorage,
    object_prefix: str,
    image_label: str,
) -> str:
    filename = secure_filename(image.filename or "")
    extension = os.path.splitext(filename)[1].lower()
    content_type = _PRODUCT_IMAGE_MIME_TYPES.get(extension)
    if content_type is None:
        raise ProductImageStorageError(f"Unsupported {image_label} image format.")

    supabase_url, bucket, service_key = _storage_settings()
    path = f"{object_prefix}{uuid4().hex}{extension}"
    object_url = (
        f"{supabase_url}/storage/v1/object/"
        f"{quote(bucket, safe='')}/{quote(path, safe='/')}"
    )
    image.stream.seek(0)
    try:
        image_bytes = image.stream.read()
    except OSError as exc:
        raise ProductImageStorageError(
            f"Could not read the uploaded {image_label} image."
        ) from exc
    finally:
        image.stream.seek(0)
    if not image_bytes:
        raise ProductImageStorageError(f"The uploaded {image_label} image is empty.")

    storage_request = Request(
        object_url,
        data=image_bytes,
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": content_type,
        },
        method="POST",
    )
    _send_storage_request(storage_request, "upload")
    return f"{SUPABASE_IMAGE_PREFIX}{path}"


def upload_product_image(image: FileStorage) -> str:
    return _upload_image(image, PRODUCT_OBJECT_PREFIX, "product")


def upload_category_image(image: FileStorage) -> str:
    return _upload_image(image, CATEGORY_OBJECT_PREFIX, "category")


def _delete_image(
    image_reference: str,
    allowed_prefixes: tuple[str, ...],
) -> None:
    path = _storage_path(image_reference, allowed_prefixes)
    supabase_url, bucket, service_key = _storage_settings()
    delete_url = (
        f"{supabase_url}/storage/v1/object/{quote(bucket, safe='')}"
    )
    storage_request = Request(
        delete_url,
        data=json.dumps({"prefixes": [path]}).encode("utf-8"),
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": "application/json",
        },
        method="DELETE",
    )
    _send_storage_request(storage_request, "delete")


def delete_product_image(image_reference: str) -> None:
    _delete_image(image_reference, (PRODUCT_OBJECT_PREFIX,))


def delete_category_image(image_reference: str) -> None:
    _delete_image(image_reference, (CATEGORY_OBJECT_PREFIX,))
