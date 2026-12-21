import re
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from flask import current_app
from PIL import Image, UnidentifiedImageError
from werkzeug.datastructures import FileStorage

MAX_ORDER_EVIDENCE_BYTES = 5 * 1024 * 1024
_IMAGE_FORMATS = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "WEBP": ("webp", "image/webp"),
}
_STORAGE_KEY_PATTERN = re.compile(r"^[0-9a-f]{32}\.(?:jpg|png|webp)$")


class OrderEvidenceError(ValueError):
    pass


def save_private_order_image(upload: FileStorage):
    try:
        image_bytes = upload.stream.read(MAX_ORDER_EVIDENCE_BYTES + 1)
    except OSError as exc:
        raise OrderEvidenceError("The uploaded image could not be read.") from exc
    finally:
        upload.stream.seek(0)

    if not image_bytes:
        raise OrderEvidenceError("Choose a non-empty image file.")
    if len(image_bytes) > MAX_ORDER_EVIDENCE_BYTES:
        raise OrderEvidenceError("Each evidence image must be 5 MB or smaller.")

    try:
        with Image.open(BytesIO(image_bytes)) as image:
            image_format = image.format
            width, height = image.size
            image.verify()
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError) as exc:
        raise OrderEvidenceError("Upload a valid JPEG, PNG, or WebP image.") from exc

    image_details = _IMAGE_FORMATS.get(image_format)
    if image_details is None or width > 10000 or height > 10000:
        raise OrderEvidenceError("Upload a valid JPEG, PNG, or WebP image.")

    extension, content_type = image_details
    storage_key = f"{uuid4().hex}.{extension}"
    folder = Path(
        current_app.config.get("ORDER_EVIDENCE_FOLDER")
        or Path(current_app.instance_path) / "private" / "order-evidence"
    )
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / storage_key).write_bytes(image_bytes)
    except OSError as exc:
        raise OrderEvidenceError("The evidence image could not be stored.") from exc
    return storage_key, content_type, len(image_bytes)


def private_order_image_path(storage_key):
    if (
        not isinstance(storage_key, str)
        or not _STORAGE_KEY_PATTERN.fullmatch(storage_key)
    ):
        raise FileNotFoundError
    folder = Path(
        current_app.config.get("ORDER_EVIDENCE_FOLDER")
        or Path(current_app.instance_path) / "private" / "order-evidence"
    )
    path = folder / storage_key
    if not path.is_file():
        raise FileNotFoundError
    return path


def delete_private_order_image(storage_key):
    try:
        private_order_image_path(storage_key).unlink()
    except FileNotFoundError:
        return
