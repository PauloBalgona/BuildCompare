from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import pytest
from flask import request

from app import create_app
from app.extensions import db
from app.models.user import AccountStatus, User, UserRole
from app.routes.auth import _generate_reset_token, _get_client_ip


def _create_approved_user(app, email, role, *, auth_version=0):
    with app.app_context():
        user = User(
            first_name="Test",
            last_name="Account",
            email=email,
            role=role,
            account_status=AccountStatus.APPROVED.value,
            auth_version=auth_version,
        )
        user.set_password("Password123!")
        db.session.add(user)
        db.session.commit()
        return user.id


def test_landing_and_health(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"YOUR CONSTRUCTIONS MARKETPLACE" in response.data
    assert client.get("/health").status_code == 200


def test_customer_register_and_login(client, csrf_token_for):
    headers = {"X-CSRFToken": csrf_token_for(client)}
    res_reg = client.post(
        "/auth/register",
        data={
            "role": UserRole.CUSTOMER.value,
            "first_name": "Juan",
            "last_name": "Dela Cruz",
            "email": "juan@gmail.com",
            "phone": "09171234567",
            "password": "Password123!",
            "confirm_password": "Password123!",
        },
        headers=headers,
        follow_redirects=True,
    )
    assert res_reg.status_code == 200

    res_login = client.post(
        "/auth/login",
        data={"email": "juan@gmail.com", "password": "Password123!"},
        headers=headers,
        follow_redirects=False,
    )
    assert res_login.status_code == 302
    assert res_login.headers["Location"].endswith("/customer/dashboard")


@pytest.mark.parametrize(
    ("role", "dashboard_path"),
    [
        (UserRole.CUSTOMER.value, "/customer/dashboard"),
        (UserRole.OWNER.value, "/owner/dashboard"),
        (UserRole.ADMIN.value, "/admin/dashboard"),
    ],
)
def test_authenticated_root_redirects_to_role_dashboard(
    app,
    client,
    csrf_token_for,
    role,
    dashboard_path,
):
    email = f"{role}-root-redirect@example.com"
    _create_approved_user(app, email, role)
    login_response = client.post(
        "/auth/login",
        data={
            "email": email,
            "password": "Password123!",
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )

    assert login_response.status_code == 302
    assert login_response.headers["Location"].endswith(dashboard_path)

    root_response = client.get("/")
    assert root_response.status_code == 302
    assert root_response.headers["Location"].endswith(dashboard_path)
    assert client.get(dashboard_path).status_code == 200


def test_remember_me_restores_authentication_without_session_cookie(
    app,
    client,
    csrf_token_for,
):
    email = "remember-me-customer@example.com"
    _create_approved_user(
        app,
        email,
        UserRole.CUSTOMER.value,
        auth_version=3,
    )
    login_response = client.post(
        "/auth/login",
        data={
            "email": email,
            "password": "Password123!",
            "remember": "1",
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )
    remember_cookie = client.get_cookie("remember_token")

    assert login_response.status_code == 302
    assert remember_cookie is not None
    remember_header = next(
        value
        for value in login_response.headers.getlist("Set-Cookie")
        if value.startswith("remember_token=")
    )
    expires_at = parsedate_to_datetime(
        next(
            part.split("=", 1)[1]
            for part in remember_header.split("; ")
            if part.startswith("Expires=")
        )
    )
    remaining = expires_at - datetime.now(timezone.utc)
    assert timedelta(days=29) < remaining <= timedelta(days=30)
    assert "HttpOnly" in remember_header
    assert "SameSite=Lax" in remember_header

    client.delete_cookie("session")
    root_response = client.get("/")

    assert root_response.status_code == 302
    assert root_response.headers["Location"].endswith("/customer/dashboard")
    assert client.get("/customer/dashboard").status_code == 200
    with client.session_transaction() as session:
        assert session["_auth_version"] == 3
        assert not session.permanent


def test_old_remember_cookie_is_cleared_after_auth_version_changes(
    app,
    client,
    csrf_token_for,
):
    email = "remember-revoked-customer@example.com"
    user_id = _create_approved_user(app, email, UserRole.CUSTOMER.value)
    client.post(
        "/auth/login",
        data={
            "email": email,
            "password": "Password123!",
            "remember": "1",
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )
    assert client.get_cookie("remember_token") is not None

    client.delete_cookie("session")
    with app.app_context():
        user = db.session.get(User, user_id)
        user.auth_version += 1
        db.session.commit()

    response = client.get("/")

    assert response.status_code == 200
    assert b"YOUR CONSTRUCTIONS MARKETPLACE" in response.data
    assert client.get_cookie("remember_token") is None


def test_registration_validation_preserves_safe_fields_not_password(
    client,
    csrf_token_for,
):
    submitted_password = "WeakPass123"
    response = client.post(
        "/auth/register",
        data={
            "role": UserRole.OWNER.value,
            "first_name": "Alice",
            "last_name": "Smith",
            "email": "alice@gmail.com",
            "phone": "09171234567",
            "store_name": "Alice Hardware",
            "store_location": "San Fernando, Pampanga",
            "password": submitted_password,
            "confirm_password": submitted_password,
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )

    body = response.get_data(as_text=True)
    assert response.status_code == 400
    assert 'value="Alice"' in body
    assert 'value="Smith"' in body
    assert 'value="alice@gmail.com"' in body
    assert 'value="09171234567"' in body
    assert 'value="Alice Hardware"' in body
    assert 'value="San Fernando, Pampanga"' in body
    assert 'id="roleOwner"' in body and "checked" in body
    assert submitted_password not in body


def test_pending_owner_blocked_from_login(app, client, csrf_token_for):
    with app.app_context():
        owner = User(
            first_name="Maria",
            last_name="Santos",
            email="owner@gmail.com",
            role=UserRole.OWNER.value,
            account_status=AccountStatus.PENDING.value,
            store_name="Santos Hardware",
            store_location="San Fernando, Pampanga",
        )
        owner.set_password("Password123!")
        db.session.add(owner)
        db.session.commit()

    res = client.post(
        "/auth/login",
        data={"email": "owner@gmail.com", "password": "Password123!"},
        headers={"X-CSRFToken": csrf_token_for(client)},
    )
    assert res.status_code == 403


def test_state_changing_auth_requests_require_post_and_csrf(client):
    response = client.post("/auth/login", data={"email": "user@gmail.com", "password": "x"})
    assert response.status_code == 400
    assert client.get("/auth/logout").status_code == 405


def test_admin_setup_requires_password_confirmation(
    client,
    csrf_token_for,
    monkeypatch,
):
    monkeypatch.setenv("ADMIN_SETUP_KEY", "local-test-setup-key")
    response = client.post(
        "/auth/internal-admin-setup",
        data={
            "setup_key": "local-test-setup-key",
            "first_name": "Test",
            "last_name": "Admin",
            "email": "new-admin@gmail.com",
            "password": "Password123!",
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )

    assert response.status_code == 400
    assert b"Please fill in all required fields." in response.data


def test_rate_limit_ip_ignores_untrusted_forwarded_header(app):
    with app.test_request_context(
        "/auth/login",
        headers={"X-Forwarded-For": "203.0.113.50"},
        environ_base={"REMOTE_ADDR": "192.0.2.20"},
    ):
        assert _get_client_ip() == "192.0.2.20"


def test_trusted_proxy_count_uses_forwarded_client_ip():
    app = create_app(
        {
            "SECRET_KEY": "test-key-with-enough-length-for-session-signing",
            "TESTING": True,
            "TRUSTED_PROXY_COUNT": 1,
        }
    )

    @app.get("/test-client-ip")
    def test_client_ip():
        return request.remote_addr or ""

    response = app.test_client().get(
        "/test-client-ip",
        headers={"X-Forwarded-For": "203.0.113.50"},
        environ_overrides={"REMOTE_ADDR": "192.0.2.20"},
    )
    assert response.get_data(as_text=True) == "203.0.113.50"


def test_logout_requires_csrf_token(app, client, csrf_token_for):
    with app.app_context():
        user = User(
            first_name="Test",
            last_name="User",
            email="logout@gmail.com",
            role=UserRole.CUSTOMER.value,
            account_status=AccountStatus.APPROVED.value,
        )
        user.set_password("Password123!")
        db.session.add(user)
        db.session.commit()

    token = csrf_token_for(client)
    login_response = client.post(
        "/auth/login",
        data={
            "email": "logout@gmail.com",
            "password": "Password123!",
            "remember": "1",
        },
        headers={"X-CSRFToken": token},
    )
    assert login_response.status_code == 302
    assert client.get_cookie("remember_token") is not None
    assert client.post("/auth/logout").status_code == 400
    logout_response = client.post(
        "/auth/logout",
        headers={"X-CSRFToken": token},
    )
    assert logout_response.status_code == 302
    assert client.get_cookie("remember_token") is None
    with client.session_transaction() as session:
        assert "_user_id" not in session
        assert "_auth_version" not in session
    landing_response = client.get("/")
    assert landing_response.status_code == 200
    assert b"YOUR CONSTRUCTIONS MARKETPLACE" in landing_response.data


def test_password_reset_token_is_one_time_and_revokes_other_sessions(
    app,
    csrf_token_for,
):
    with app.app_context():
        user = User(
            first_name="Reset",
            last_name="Admin",
            email="reset-admin@gmail.com",
            role=UserRole.ADMIN.value,
            account_status=AccountStatus.APPROVED.value,
        )
        user.set_password("Password123!")
        db.session.add(user)
        db.session.commit()
        token = _generate_reset_token(user.email, user.auth_version)

    login_client = app.test_client()
    reset_client = app.test_client()
    login_token = csrf_token_for(login_client)
    login_response = login_client.post(
        "/auth/login",
        data={"email": "reset-admin@gmail.com", "password": "Password123!"},
        headers={"X-CSRFToken": login_token},
    )
    assert login_response.status_code == 302

    reset_token = csrf_token_for(reset_client)
    reset_path = f"/auth/reset-password/{token}"
    assert reset_client.get(reset_path).status_code == 200
    reset_response = reset_client.post(
        reset_path,
        data={
            "password": "NewPassword123!",
            "confirm_password": "NewPassword123!",
        },
        headers={"X-CSRFToken": reset_token},
    )
    assert reset_response.status_code == 302

    assert login_client.get("/admin/users").status_code == 302
    assert reset_client.get(reset_path).status_code == 302
    with app.app_context():
        updated_user = db.session.scalar(
            db.select(User).where(User.email == "reset-admin@gmail.com")
        )
        assert updated_user.auth_version == 1
        assert updated_user.check_password("NewPassword123!")


@pytest.mark.parametrize("secret_key", [None, "too-short"])
def test_app_refuses_missing_or_short_secret_key(secret_key):
    with pytest.raises(RuntimeError, match="SECRET_KEY must be configured"):
        create_app({"SECRET_KEY": secret_key})