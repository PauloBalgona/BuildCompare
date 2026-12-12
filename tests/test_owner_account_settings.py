from app.extensions import db
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email):
    owner = User(
        first_name="Owner",
        last_name="Account",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _login_as(client, user_id):
    with client.application.app_context():
        user = db.session.get(User, user_id)
        assert user is not None
        auth_version = user.auth_version
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
        session["_auth_version"] = auth_version


def test_owner_account_settings_shows_owner_profile_and_security(app, client):
    with app.app_context():
        owner = _create_owner("owner-account-settings@example.com")
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/account-settings")

    assert response.status_code == 200
    assert b'href="/owner/account-settings" class="owner-nav-item is-active"' in response.data
    assert b"Owner profile" in response.data
    assert b"Account security" in response.data
    assert b"Session management" in response.data
    assert b"owner-account-settings@example.com" in response.data
    assert b"readonly" in response.data
    assert b'placeholder="e.g. Juan"' in response.data
    assert b'placeholder="Enter your current password"' in response.data
    assert b"Changing your password signs out other devices." in response.data


def test_owner_can_update_profile_and_password(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_owner("owner-account-update@example.com")
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    csrf_token = csrf_token_for(client)
    profile_response = client.post(
        "/owner/account-settings",
        data={
            "csrf_token": csrf_token,
            "action": "profile",
            "first_name": "Ari",
            "last_name": "Santos",
            "phone": "09171234567",
        },
    )

    assert profile_response.status_code == 302
    profile_page = client.get("/owner/account-settings")
    assert b'value="Ari"' in profile_page.data
    assert b'value="Santos"' in profile_page.data
    assert b'value="09171234567"' in profile_page.data

    invalid_password_response = client.post(
        "/owner/account-settings",
        data={
            "csrf_token": csrf_token,
            "action": "password",
            "current_password": "WrongPassword123!",
            "new_password": "NewOwner456!",
            "confirm_password": "NewOwner456!",
        },
    )
    assert invalid_password_response.status_code == 400
    assert b"Your current password is incorrect." in invalid_password_response.data

    password_response = client.post(
        "/owner/account-settings",
        data={
            "csrf_token": csrf_token,
            "action": "password",
            "current_password": "Password123!",
            "new_password": "NewOwner456!",
            "confirm_password": "NewOwner456!",
        },
    )
    assert password_response.status_code == 302
    with client.session_transaction() as session:
        assert session["_auth_version"] == 1
    with app.app_context():
        owner = db.session.get(User, owner_id)
        assert owner.check_password("NewOwner456!")
        assert owner.auth_version == 1


def test_staff_cannot_access_owner_account_settings(app, client):
    with app.app_context():
        owner = _create_owner("owner-account-settings-staff-owner@example.com")
        staff = User(
            first_name="Staff",
            last_name="Member",
            email="owner-account-settings-staff@example.com",
            role=UserRole.STAFF.value,
            account_status=AccountStatus.APPROVED.value,
            owner_id=owner.id,
        )
        staff.set_password("Password123!")
        db.session.add(staff)
        db.session.flush()
        staff_id = staff.id
        db.session.commit()

    _login_as(client, staff_id)
    response = client.get("/owner/account-settings")

    assert response.status_code == 403
