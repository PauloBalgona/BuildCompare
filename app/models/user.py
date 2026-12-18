from datetime import datetime, timezone
from enum import Enum

from flask import current_app, request, session
from flask_login import UserMixin
from sqlalchemy import Index
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db, login_manager


class UserRole(str, Enum):
    CUSTOMER = "customer"
    OWNER = "owner"
    STAFF = "staff"
    DELIVERY = "delivery"
    ADMIN = "admin"


class AccountStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (
        Index("ix_users_created_at_id", "created_at", "id"),
        Index("ix_users_role_status_created_at", "role", "account_status", "created_at"),
        Index("ix_users_updated_at", "updated_at"),
        Index(
            "ix_users_store_name_raw_trgm",
            "store_name",
            postgresql_using="gin",
            postgresql_ops={"store_name": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
    )

    id = db.Column(db.Integer, primary_key=True)
    first_name = db.Column(db.String(100), nullable=False)
    last_name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    phone = db.Column(db.String(30), nullable=True)
    password_hash = db.Column(db.String(255), nullable=False)
    auth_version = db.Column(
        db.Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    team_permissions = db.Column(
        db.JSON,
        nullable=False,
        default=dict,
        server_default=db.text("'{}'"),
    )

    role = db.Column(db.String(32), default=UserRole.CUSTOMER.value, nullable=False, index=True)
    account_status = db.Column(
        db.String(32),
        default=AccountStatus.APPROVED.value,
        nullable=False,
        index=True,
    )

    # Owner store verification fields (ginagamit kapag role == "owner")
    store_name = db.Column(db.String(180), nullable=True)
    store_location = db.Column(db.String(220), nullable=True)
    business_permit_url = db.Column(db.String(500), nullable=True)
    permit_file_hash = db.Column(db.String(64), nullable=True, index=True)
    verification_method = db.Column(db.String(20), nullable=True)  # e.g., "auto_ai" or "manual_admin"
    verification_notes = db.Column(db.Text, nullable=True)
    review_remarks = db.Column(db.Text, nullable=True)
    verified_at = db.Column(db.DateTime, nullable=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True, index=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), nullable=False)
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        server_default=db.func.now(),
        nullable=False,
    )
    last_login = db.Column(db.DateTime, nullable=True)
    # Owner store verification fields (ginagamit kapag role == "owner")
   

    team_members = db.relationship(
        "User",
        backref=db.backref("owner", remote_side=[id]),
        lazy="dynamic",
    )

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()

    def get_id(self) -> str:
        return f"{self.id}:{self.auth_version}"

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


@login_manager.user_loader
def load_user(user_id: str):
    parsed_user_id = None
    token_auth_version = None
    try:
        user_id_part, has_version, version_part = user_id.partition(":")
        parsed_user_id = int(user_id_part)
        if has_version:
            token_auth_version = int(version_part)
            if token_auth_version < 0:
                parsed_user_id = None
    except (AttributeError, TypeError, ValueError):
        parsed_user_id = None

    user = db.session.get(User, parsed_user_id) if parsed_user_id is not None else None
    session_auth_version = session.get("_auth_version")
    if user is None:
        auth_version_changed = False
    elif session_auth_version is None:
        expected_auth_version = token_auth_version if token_auth_version is not None else 0
        auth_version_changed = expected_auth_version != user.auth_version
    else:
        auth_version_changed = session_auth_version != user.auth_version
        if token_auth_version is not None:
            auth_version_changed = (
                auth_version_changed or token_auth_version != user.auth_version
            )
    if auth_version_changed:
        session["_reauth_required"] = True
    if (
        user is None
        or not user.is_active
        or user.account_status != AccountStatus.APPROVED.value
        or auth_version_changed
    ):
        session.pop("_user_id", None)
        session.pop("_fresh", None)
        session.pop("_id", None)
        session.pop("_auth_version", None)
        remember_cookie = current_app.config.get("REMEMBER_COOKIE_NAME", "remember_token")
        if remember_cookie in request.cookies:
            session["_remember"] = "clear"
            session.pop("_remember_seconds", None)
        return None

    if session_auth_version is None:
        session["_auth_version"] = user.auth_version

    return user