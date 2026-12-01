from dotenv import load_dotenv
from flask import Flask, current_app, flash, redirect, request, url_for
from flask_login import current_user

from app.routes.admin import admin_bp
from .extensions import db, limiter, login_manager, migrate

def create_app(config_overrides=None):
    app = Flask(__name__)
    app.config.from_object("config.Config")
    if config_overrides:
        app.config.update(config_overrides)
    app.register_blueprint(admin_bp)
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    limiter.init_app(app)
    login_manager.login_view = "auth.login"

    @app.context_processor
    def inject_current_app():
        context = {"current_app": current_app}
        if (
            request.path.startswith("/admin")
            and current_user.is_authenticated
            and getattr(current_user, "role", None) == "admin"
        ):
            from app.models.user import User

            live_updated_at = db.session.scalar(db.select(db.func.max(User.updated_at)))
            context["admin_live_updated_at"] = (
                live_updated_at.isoformat() if live_updated_at else ""
            )
            context["admin_live_user_id"] = (
                db.session.scalar(db.select(db.func.max(User.id))) or 0
            )
        return context

    load_dotenv()

    from app import models  # noqa: F401
    from app.routes.auth import auth_bp
    from app.routes.main import main_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)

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