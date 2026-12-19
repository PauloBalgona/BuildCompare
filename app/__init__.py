import os

from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    current_app,
    flash,
    redirect,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user
from sqlalchemy import func
from werkzeug.exceptions import NotFound
from werkzeug.middleware.proxy_fix import ProxyFix

from app.routes.admin import admin_bp
from app.routes.delivery import delivery_bp
from app.routes.owner import owner_bp
from app.services.product_image_storage import (
    ProductImageStorageError,
    download_image,
    is_supabase_image,
)
from app.utils.team_permissions import team_permissions_for
from app.utils.user_live import get_admin_user_live_state

from .extensions import csrf, db, limiter, login_manager, migrate


def create_app(config_overrides=None):
    app = Flask(__name__)
    app.config.from_object("config.Config")
    if config_overrides is not None:
        app.config.update(config_overrides)
    secret_key = app.config.get("SECRET_KEY")
    if not secret_key or len(secret_key) < 32:
        raise RuntimeError(
            "SECRET_KEY must be configured with at least 32 characters of random data."
        )
    trusted_proxy_count = app.config.get("TRUSTED_PROXY_COUNT", 0)
    if trusted_proxy_count < 0:
        raise RuntimeError("TRUSTED_PROXY_COUNT cannot be negative.")
    if trusted_proxy_count:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=trusted_proxy_count)

    app.register_blueprint(admin_bp)
    app.register_blueprint(delivery_bp)
    app.register_blueprint(owner_bp)
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    from app.realtime import init_realtime

    init_realtime(app)
    limiter.init_app(app)
    csrf.init_app(app)
    login_manager.login_view = "auth.login"

    @app.context_processor
    def inject_current_app():
        context = {"current_app": current_app}
        if (
            request.path.startswith("/admin")
            and current_user.is_authenticated
            and getattr(current_user, "role", None) == "admin"
        ):
            live_user_id, live_updated_at = get_admin_user_live_state()
            context["admin_live_updated_at"] = (
                live_updated_at.isoformat() if live_updated_at else ""
            )
            context["admin_live_user_id"] = live_user_id
        return context

    @app.context_processor
    def inject_team_permissions():
        if (
            current_user.is_authenticated
            and getattr(current_user, "role", None) in {"staff", "delivery"}
        ):
            return {"team_permissions": team_permissions_for(current_user)}
        return {"team_permissions": {}}

    @app.context_processor
    def inject_customer_cart_count():
        cart_item_count = 0
        if (
            request.blueprint == "main"
            and current_user.is_authenticated
            and getattr(current_user, "role", None) == "customer"
        ):
            from app.models.customer_cart import CustomerCart, CustomerCartItem

            cart_item_count = db.session.scalar(
                db.select(func.count(CustomerCartItem.cart_item_id))
                .join(CustomerCart)
                .where(
                    CustomerCart.customer_id == current_user.id,
                    CustomerCart.status == "active",
                )
            ) or 0
        return {"customer_cart_count": cart_item_count}

    @app.template_filter("product_image_src")
    def product_image_src(image_reference):
        if not image_reference:
            return ""
        if image_reference.startswith(("http://", "https://")):
            return image_reference
        if is_supabase_image(image_reference):
            image_path = image_reference[len("supabase:") :]
            return url_for("supabase_product_image", image_path=image_path)
        return url_for("static", filename=image_reference)

    @app.get("/product-images/<path:image_path>")
    def supabase_product_image(image_path):
        image_reference = f"supabase:{image_path}"
        try:
            image_bytes, content_type = download_image(image_reference)
        except ProductImageStorageError as exc:
            current_app.logger.error(
                "Supabase image could not be retrieved | image_path=%s error=%s",
                image_path,
                exc,
            )
            return "Product image could not be loaded.", 502

        response = Response(image_bytes, mimetype=content_type)
        response.headers["Cache-Control"] = "public, max-age=3600"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/static/uploads/products/<path:filename>")
    def legacy_product_image(filename):
        legacy_folder = os.path.join(
            app.static_folder,
            "uploads",
            "products",
        )
        try:
            return send_from_directory(legacy_folder, filename)
        except NotFound:
            current_app.logger.warning(
                "Legacy product image missing | filename=%s storage_folder=%s",
                filename,
                legacy_folder,
            )
            return send_from_directory(
                app.static_folder,
                "images/product-placeholder.svg",
            )

    load_dotenv()

    from app import models  # noqa: F401
    from app.routes.auth import auth_bp
    from app.routes.main import main_bp
    from app.seeders import register_seed_commands

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    register_seed_commands(app)

    @app.errorhandler(429)
    def handle_rate_limit(exc):
        app.logger.warning(
            "Rate limit exceeded | ip=%s path=%s",
            request.remote_addr,
            request.path,
        )
        flash("Too many requests. Please wait a moment and try again.", "warning")
        return redirect(request.referrer or url_for("auth.login")), 429

    @app.get("/health")
    def health():
        return {"status": "ok"}, 200

    return app