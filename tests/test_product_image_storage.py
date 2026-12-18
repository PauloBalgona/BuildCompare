import json
import re
from io import BytesIO
from urllib.error import HTTPError

import pytest
from werkzeug.datastructures import FileStorage

from app.services import product_image_storage
from app.services.product_image_storage import (
    ProductImageStorageError,
    delete_category_image,
    delete_product_image,
    download_product_image,
    public_product_image_url,
    upload_category_image,
    upload_product_image,
)


class _StorageResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return b"{}"


def _configure_storage(app):
    app.config.update(
        SUPABASE_URL="https://project-ref.supabase.co",
        SUPABASE_SERVICE_ROLE_KEY="server-only-test-key",
        SUPABASE_STORAGE_BUCKET="product-images",
        SUPABASE_STORAGE_TIMEOUT_SECONDS=3,
    )


def test_upload_stores_bytes_in_supabase_and_builds_public_url(
    app,
    monkeypatch,
):
    _configure_storage(app)
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return _StorageResponse()

    monkeypatch.setattr(product_image_storage, "urlopen", fake_urlopen)
    image = FileStorage(
        stream=BytesIO(b"validated image bytes"),
        filename="product photo.PNG",
        content_type="image/png",
    )

    with app.app_context():
        image_reference = upload_product_image(image)
        public_url = public_product_image_url(image_reference)

    storage_request = captured["request"]
    headers = {
        name.lower(): value
        for name, value in storage_request.header_items()
    }
    assert storage_request.method == "POST"
    assert re.fullmatch(
        r"https://project-ref\.supabase\.co/storage/v1/object/"
        r"product-images/products/[0-9a-f]{32}\.png",
        storage_request.full_url,
    )
    assert storage_request.data == b"validated image bytes"
    assert headers["apikey"] == "server-only-test-key"
    assert headers["authorization"] == "Bearer server-only-test-key"
    assert headers["content-type"] == "image/png"
    assert captured["timeout"] == 3
    assert image.stream.tell() == 0
    assert image_reference.startswith("supabase:products/")
    assert public_url == storage_request.full_url.replace(
        "/object/product-images/",
        "/object/public/product-images/",
    )


def test_upload_stores_category_image_under_persistent_category_prefix(
    app,
    monkeypatch,
):
    _configure_storage(app)
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        return _StorageResponse()

    monkeypatch.setattr(product_image_storage, "urlopen", fake_urlopen)
    image = FileStorage(
        stream=BytesIO(b"validated category image bytes"),
        filename="category photo.PNG",
        content_type="image/png",
    )

    with app.app_context():
        image_reference = upload_category_image(image)

    assert re.fullmatch(
        r"https://project-ref\.supabase\.co/storage/v1/object/"
        r"product-images/categories/[0-9a-f]{32}\.png",
        captured["request"].full_url,
    )
    assert captured["request"].data == b"validated category image bytes"
    assert image_reference.startswith("supabase:categories/")


def test_delete_removes_supabase_object_by_storage_path(app, monkeypatch):
    _configure_storage(app)
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        return _StorageResponse()

    monkeypatch.setattr(product_image_storage, "urlopen", fake_urlopen)

    with app.app_context():
        delete_product_image("supabase:products/abc123.jpg")

    storage_request = captured["request"]
    headers = {
        name.lower(): value
        for name, value in storage_request.header_items()
    }
    assert storage_request.method == "DELETE"
    assert storage_request.full_url == (
        "https://project-ref.supabase.co/storage/v1/object/product-images"
    )
    assert json.loads(storage_request.data) == {
        "prefixes": ["products/abc123.jpg"]
    }
    assert headers["authorization"] == "Bearer server-only-test-key"


def test_delete_removes_supabase_category_image(app, monkeypatch):
    _configure_storage(app)
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        return _StorageResponse()

    monkeypatch.setattr(product_image_storage, "urlopen", fake_urlopen)

    with app.app_context():
        delete_category_image("supabase:categories/abc123.jpg")

    assert captured["request"].method == "DELETE"
    assert json.loads(captured["request"].data) == {
        "prefixes": ["categories/abc123.jpg"]
    }


def test_download_reads_private_bucket_with_service_role(app, monkeypatch):
    _configure_storage(app)
    captured = {}

    class ImageResponse(_StorageResponse):
        def read(self):
            return b"private image bytes"

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return ImageResponse()

    monkeypatch.setattr(product_image_storage, "urlopen", fake_urlopen)

    with app.app_context():
        image_bytes, content_type = download_product_image(
            "supabase:products/test-image.png"
        )

    storage_request = captured["request"]
    headers = {
        name.lower(): value
        for name, value in storage_request.header_items()
    }
    assert storage_request.method == "GET"
    assert storage_request.full_url == (
        "https://project-ref.supabase.co/storage/v1/object/"
        "product-images/products/test-image.png"
    )
    assert headers["apikey"] == "server-only-test-key"
    assert headers["authorization"] == "Bearer server-only-test-key"
    assert image_bytes == b"private image bytes"
    assert content_type == "image/png"
    assert captured["timeout"] == 3


def test_private_bucket_product_image_route_returns_image(app, client, monkeypatch):
    _configure_storage(app)

    def fake_urlopen(request, timeout):
        return _StorageResponse()

    monkeypatch.setattr(product_image_storage, "urlopen", fake_urlopen)

    response = client.get("/product-images/products/test-image.png")

    assert response.status_code == 200
    assert response.data == b"{}"
    assert response.mimetype == "image/png"
    assert response.headers["Cache-Control"] == "public, max-age=3600"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_private_bucket_category_image_route_returns_image(
    app,
    client,
    monkeypatch,
):
    _configure_storage(app)

    def fake_urlopen(request, timeout):
        return _StorageResponse()

    monkeypatch.setattr(product_image_storage, "urlopen", fake_urlopen)

    response = client.get("/product-images/categories/test-image.png")

    assert response.status_code == 200
    assert response.data == b"{}"
    assert response.mimetype == "image/png"


def test_category_image_reference_uses_supabase_image_route(app):
    with app.test_request_context():
        image_src = app.jinja_env.filters["product_image_src"](
            "supabase:categories/test-image.png"
        )

    assert image_src == "/product-images/categories/test-image.png"


def test_upload_surfaces_supabase_http_failures(app, monkeypatch):
    _configure_storage(app)

    def reject_upload(request, timeout):
        raise HTTPError(
            request.full_url,
            403,
            "Forbidden",
            {},
            BytesIO(b"upload denied"),
        )

    monkeypatch.setattr(product_image_storage, "urlopen", reject_upload)
    image = FileStorage(
        stream=BytesIO(b"validated image bytes"),
        filename="product.png",
        content_type="image/png",
    )

    with app.app_context(), pytest.raises(
        ProductImageStorageError,
        match="HTTP 403",
    ):
        upload_product_image(image)


def test_upload_requires_supabase_environment_configuration(app):
    app.config.update(
        SUPABASE_URL="",
        SUPABASE_SERVICE_ROLE_KEY="",
        SUPABASE_STORAGE_BUCKET="",
    )
    image = FileStorage(
        stream=BytesIO(b"validated image bytes"),
        filename="product.png",
        content_type="image/png",
    )

    with app.app_context(), pytest.raises(
        ProductImageStorageError,
        match="not fully configured",
    ):
        upload_product_image(image)
