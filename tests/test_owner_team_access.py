import re
from datetime import date, datetime, timezone
from decimal import Decimal
from io import BytesIO
from urllib.parse import urlsplit

from PIL import Image

from app.extensions import db
from app.models.commerce import (
    Delivery,
    DeliveryItem,
    Driver,
    Order,
    Payment,
    WalkInSale,
)
from app.models.order_cases import CODCollection
from app.models.user import AccountStatus, User, UserRole


def _proof_upload():
    stream = BytesIO()
    Image.new("RGB", (4, 4), color="green").save(stream, format="PNG")
    stream.seek(0)
    return stream, "delivery-proof.png"


def _create_user(email, role, owner_id=None):
    user = User(
        first_name=email.split("@")[0].title(),
        last_name="Test",
        email=email,
        role=role,
        account_status=AccountStatus.APPROVED.value,
        owner_id=owner_id,
    )
    user.set_password("Password123!")
    db.session.add(user)
    db.session.flush()
    return user


def _login_as(client, user_id):
    with client.application.app_context():
        user = db.session.get(User, user_id)
        assert user is not None
        auth_version = user.auth_version
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
        session["_auth_version"] = auth_version


def _invite_path(email_body):
    match = re.search(r"https?://\S+", email_body)
    assert match is not None
    return urlsplit(match.group(0)).path


def test_owner_can_invite_and_invited_member_can_activate_account(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    sent_emails = []
    monkeypatch.setattr(
        "app.routes.owner.send_platform_email",
        lambda recipient, subject, text, html: sent_emails.append(
            (recipient, subject, text)
        )
        or True,
    )

    with app.app_context():
        owner = _create_user("team-owner@example.com", UserRole.OWNER.value)
        owner.store_name = "Northside Hardware"
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.post(
        "/owner/team",
        data={
            "first_name": "Ana",
            "last_name": "Reyes",
            "email": "ana@example.com",
            "phone": "09171234567",
            "role": UserRole.STAFF.value,
            "csrf_token": csrf_token_for(client),
        },
    )

    assert response.status_code == 302
    assert sent_emails[0][0] == "ana@example.com"
    invite_path = _invite_path(sent_emails[0][2])
    team_response = client.get("/owner/team?filter=invited")
    assert team_response.status_code == 200
    assert b"Ana Reyes" in team_response.data
    assert b"Resend invite" in team_response.data

    with app.app_context():
        invited_user = db.session.scalar(
            db.select(User).where(User.email == "ana@example.com")
        )
        assert invited_user.owner_id == owner_id
        assert invited_user.role == UserRole.STAFF.value
        assert invited_user.account_status == AccountStatus.PENDING.value
        assert invited_user.is_active is False
        invited_user_id = invited_user.id

    invitee = app.test_client()
    resend_response = client.post(
        f"/owner/team/{invited_user_id}/resend",
        data={"csrf_token": csrf_token_for(client)},
    )
    assert resend_response.status_code == 302
    assert len(sent_emails) == 2
    assert invitee.get(invite_path).status_code == 302
    invite_path = _invite_path(sent_emails[1][2])
    invite_response = invitee.get(invite_path)
    assert invite_response.status_code == 200
    assert b"Activate account" in invite_response.data
    activation_response = invitee.post(
        invite_path,
        data={
            "password": "TeamMember123!",
            "confirm_password": "TeamMember123!",
            "csrf_token": csrf_token_for(invitee),
        },
    )
    assert activation_response.status_code == 302
    assert activation_response.headers["Location"].endswith("/auth/login")

    with app.app_context():
        activated_user = db.session.get(User, invited_user_id)
        assert activated_user.account_status == AccountStatus.APPROVED.value
        assert activated_user.is_active is True
        assert activated_user.check_password("TeamMember123!")

    login_response = invitee.post(
        "/auth/login",
        data={
            "email": "ana@example.com",
            "password": "TeamMember123!",
            "csrf_token": csrf_token_for(invitee),
        },
    )
    assert login_response.status_code == 302
    assert login_response.headers["Location"].endswith("/owner/team/workspace")
    assert invitee.get(invite_path).status_code == 302


def test_staff_workspace_and_account_follow_owner_managed_access(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("dashboard-owner@example.com", UserRole.OWNER.value)
        owner.store_name = "Northside Hardware"
        staff = _create_user(
            "dashboard-staff@example.com",
            UserRole.STAFF.value,
            owner.id,
        )
        staff.team_permissions = {
            "products": False,
            "inventory": True,
            "quotations": False,
            "orders": False,
            "walk_in_sales": False,
        }
        staff_id = staff.id
        db.session.commit()

    _login_as(client, staff_id)
    live_state_response = client.get("/owner/team/live-state")
    assert live_state_response.status_code == 200
    initial_version = live_state_response.json["version"]
    workspace_response = client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b"Northside Hardware" in workspace_response.data
    assert b'/static/images/bc-logo.png' in workspace_response.data
    assert b"Inventory" in workspace_response.data
    assert b"Product catalog" not in workspace_response.data
    assert b"Orders needing attention" not in workspace_response.data
    assert b"Owner-managed access" in workspace_response.data

    account_response = client.get("/owner/team/account")
    assert account_response.status_code == 200
    assert b"Profile details" in account_response.data
    assert b"Password &amp; security" in account_response.data
    assert b"Your assigned permissions" in account_response.data
    assert b"Inventory" in account_response.data
    assert b"Product catalog" not in account_response.data
    update_response = client.post(
        "/owner/team/account",
        data={
            "first_name": "Ari",
            "last_name": "Santos",
            "phone": "09171234567",
            "csrf_token": csrf_token_for(client),
        },
    )
    assert update_response.status_code == 302
    updated_version = client.get("/owner/team/live-state").json["version"]
    assert updated_version != initial_version
    with app.app_context():
        staff = db.session.get(User, staff_id)
        assert staff.first_name == "Ari"
        assert staff.last_name == "Santos"
        assert staff.phone == "09171234567"


def test_staff_can_change_password_from_account_page(app, client, csrf_token_for):
    with app.app_context():
        owner = _create_user("account-password-owner@example.com", UserRole.OWNER.value)
        staff = _create_user(
            "account-password-staff@example.com",
            UserRole.STAFF.value,
            owner.id,
        )
        staff_id = staff.id
        db.session.commit()

    _login_as(client, staff_id)
    form_data = {
        "first_name": "Account",
        "last_name": "Password",
        "phone": "",
        "new_password": "TeamMember456!",
        "confirm_password": "TeamMember456!",
        "csrf_token": csrf_token_for(client),
    }
    incorrect_password_response = client.post(
        "/owner/team/account",
        data={**form_data, "current_password": "WrongPassword123!"},
    )
    assert incorrect_password_response.status_code == 400
    assert b"Your current password is incorrect." in incorrect_password_response.data

    update_response = client.post(
        "/owner/team/account",
        data={**form_data, "current_password": "Password123!"},
    )
    assert update_response.status_code == 302
    assert client.get("/owner/team/account").status_code == 200
    with client.session_transaction() as session:
        assert session["_auth_version"] == 1
    with app.app_context():
        staff = db.session.get(User, staff_id)
        assert staff.check_password("TeamMember456!")
        assert staff.auth_version == 1


def test_staff_live_state_serializes_walk_in_decimal_totals(app, client):
    with app.app_context():
        owner = _create_user("walkin-live-owner@example.com", UserRole.OWNER.value)
        staff = _create_user(
            "walkin-live-staff@example.com",
            UserRole.STAFF.value,
            owner.id,
        )
        db.session.add(
            WalkInSale(
                owner_id=owner.id,
                transaction_code="WI-LIVE-001",
                total_amount=Decimal("125.50"),
                amount_received=Decimal("150.00"),
                change_due=Decimal("24.50"),
                status="completed",
            )
        )
        owner_id = owner.id
        staff_id = staff.id
        db.session.commit()

    _login_as(client, staff_id)
    response = client.get("/owner/team/live-state")

    assert response.status_code == 200
    assert response.json["version"]
    assert client.get("/owner/team/workspace").status_code == 200

    owner_client = app.test_client()
    _login_as(owner_client, owner_id)
    owner_live_state = owner_client.get("/owner/live-state")
    assert owner_live_state.status_code == 200
    assert owner_live_state.json["version"]
    owner_workspace = owner_client.get("/owner/dashboard")
    assert owner_workspace.status_code == 200
    assert b"data-owner-live" in owner_workspace.data


def test_staff_permission_changes_force_reauthentication(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("live-owner@example.com", UserRole.OWNER.value)
        staff = _create_user("live-staff@example.com", UserRole.STAFF.value, owner.id)
        owner_id = owner.id
        staff_id = staff.id
        db.session.commit()

    _login_as(client, staff_id)
    assert client.get("/owner/team/live-state").status_code == 200

    owner_client = app.test_client()
    _login_as(owner_client, owner_id)
    response = owner_client.post(
        f"/owner/team/{staff_id}",
        data={
            "action": "save_permissions",
            "permission": ["products", "payments", "orders"],
            "csrf_token": csrf_token_for(owner_client),
        },
    )
    assert response.status_code == 302

    expired_session_response = client.get("/owner/team/live-state")
    assert expired_session_response.status_code == 302
    assert "/auth/login" in expired_session_response.headers["Location"]
    login_response = client.get(expired_session_response.headers["Location"])
    assert login_response.status_code == 200
    assert b"Your account access or security settings changed" in login_response.data


def test_owner_can_manage_delivery_role_and_staff_access_is_scoped(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("team-manage-owner@example.com", UserRole.OWNER.value)
        staff = _create_user("team-staff@example.com", UserRole.STAFF.value, owner.id)
        owner_id = owner.id
        staff_id = staff.id
        db.session.commit()

    staff_client = app.test_client()
    _login_as(staff_client, staff_id)
    staff_products_response = staff_client.get("/owner/products")
    assert staff_products_response.status_code == 200
    assert b"Store staff portal" in staff_products_response.data
    assert b"Owner workspace" not in staff_products_response.data
    assert staff_client.get("/owner/inventory").status_code == 200
    assert staff_client.get("/owner/orders").status_code == 200
    assert staff_client.get("/owner/quotations").status_code == 200
    assert staff_client.get("/owner/reports").status_code == 403
    assert staff_client.get("/owner/team").status_code == 403

    with app.app_context():
        staff = db.session.get(User, staff_id)
        staff.team_permissions = {
            "products": False,
            "inventory": True,
            "quotations": True,
            "orders": True,
            "walk_in_sales": True,
        }
        db.session.commit()

    _login_as(client, owner_id)
    response = client.post(
        f"/owner/team/{staff_id}",
        data={
            "action": "change_role",
            "role": UserRole.DELIVERY.value,
            "csrf_token": csrf_token_for(client),
        },
    )
    assert response.status_code == 302
    with app.app_context():
        staff = db.session.get(User, staff_id)
        driver = db.session.scalar(
            db.select(Driver).where(Driver.user_id == staff_id)
        )
        assert staff.role == UserRole.DELIVERY.value
        assert staff.team_permissions == {
            "assigned_deliveries": True,
            "delivery_status": True,
            "cod_collection": True,
            "orders": False,
            "walk_in_sales": False,
        }
        assert driver is not None
        assert driver.owner_id == owner_id

    login_response = staff_client.post(
        "/auth/login",
        data={
            "email": "team-staff@example.com",
            "password": "Password123!",
            "csrf_token": csrf_token_for(staff_client),
        },
    )
    assert login_response.status_code == 302
    assert staff_client.get("/owner/team/workspace").status_code == 200
    assert staff_client.get("/owner/products").status_code == 403

    deactivate_response = client.post(
        f"/owner/team/{staff_id}",
        data={
            "action": "deactivate",
            "csrf_token": csrf_token_for(client),
        },
    )
    assert deactivate_response.status_code == 302
    assert staff_client.get("/owner/team/workspace").status_code == 302
    reactivate_response = client.post(
        f"/owner/team/{staff_id}",
        data={
            "action": "activate",
            "csrf_token": csrf_token_for(client),
        },
    )
    assert reactivate_response.status_code == 302
    assert staff_client.get("/owner/team/workspace").status_code == 302


def test_owner_can_save_staff_permissions_and_disabled_routes_are_denied(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("team-permissions-owner@example.com", UserRole.OWNER.value)
        staff = _create_user("team-permissions-staff@example.com", UserRole.STAFF.value, owner.id)
        owner_id = owner.id
        staff_id = staff.id
        db.session.commit()

    _login_as(client, owner_id)
    manage_response = client.get(f"/owner/team/{staff_id}")
    assert manage_response.status_code == 200
    assert b"Products" in manage_response.data
    assert b"Inventory" in manage_response.data
    assert b"Save changes" in manage_response.data

    staff_client = app.test_client()
    _login_as(staff_client, staff_id)
    assert staff_client.get("/owner/products").status_code == 200

    save_response = client.post(
        f"/owner/team/{staff_id}",
        data={
            "action": "save_permissions",
            "permission": [
                "inventory",
                "quotations",
                "orders",
                "walk_in_sales",
            ],
            "csrf_token": csrf_token_for(client),
        },
    )
    assert save_response.status_code == 302
    with app.app_context():
        staff = db.session.get(User, staff_id)
        assert staff.team_permissions == {
            "products": False,
            "inventory": True,
            "quotations": True,
            "orders": True,
            "walk_in_sales": True,
            "payments": False,
            "delivery_coordinations": False,
            "refunds": False,
        }

    expired_session_response = staff_client.get("/owner/products")
    assert expired_session_response.status_code == 302
    login_response = staff_client.get(expired_session_response.headers["Location"])
    assert b"Your account access or security settings changed" in login_response.data
    reauthentication_response = staff_client.post(
        "/auth/login",
        data={
            "email": "team-permissions-staff@example.com",
            "password": "Password123!",
            "csrf_token": csrf_token_for(staff_client),
        },
    )
    assert reauthentication_response.status_code == 302

    denied_products_response = staff_client.get("/owner/products")
    assert denied_products_response.status_code == 302
    assert denied_products_response.headers["Location"].endswith(
        "/owner/team/workspace"
    )
    workspace_response = staff_client.get(denied_products_response.headers["Location"])
    assert workspace_response.status_code == 200
    assert b"Your access to this section was updated" in workspace_response.data
    assert staff_client.get("/owner/inventory").status_code == 200
    assert staff_client.get("/owner/quotations").status_code == 200
    assert staff_client.get("/owner/orders").status_code == 200
    assert staff_client.get("/owner/walk-in-sales").status_code == 200

    restore_products_response = client.post(
        f"/owner/team/{staff_id}",
        data={
            "action": "save_permissions",
            "permission": ["products"],
            "csrf_token": csrf_token_for(client),
        },
    )
    assert restore_products_response.status_code == 302
    expired_session_response = staff_client.get("/owner/products")
    assert expired_session_response.status_code == 302
    login_response = staff_client.get(expired_session_response.headers["Location"])
    assert b"Your account access or security settings changed" in login_response.data
    reauthentication_response = staff_client.post(
        "/auth/login",
        data={
            "email": "team-permissions-staff@example.com",
            "password": "Password123!",
            "csrf_token": csrf_token_for(staff_client),
        },
    )
    assert reauthentication_response.status_code == 302
    assert staff_client.get("/owner/products").status_code == 200


def test_staff_payment_and_delivery_access_is_owner_managed(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("team-finance-owner@example.com", UserRole.OWNER.value)
        staff = _create_user(
            "team-finance-staff@example.com",
            UserRole.STAFF.value,
            owner.id,
        )
        owner_id = owner.id
        staff_id = staff.id
        db.session.commit()

    _login_as(client, owner_id)
    manage_response = client.get(f"/owner/team/{staff_id}")
    assert manage_response.status_code == 200
    assert b"Payment records" in manage_response.data
    assert b"Delivery coordination" in manage_response.data
    assert b"record verified order payments" in manage_response.data

    staff_client = app.test_client()
    _login_as(staff_client, staff_id)
    assert staff_client.get("/owner/payments").status_code == 302
    assert staff_client.get("/owner/deliveries").status_code == 302
    assert staff_client.get("/owner/deliveries/new").status_code == 302

    enable_features_response = client.post(
        f"/owner/team/{staff_id}",
        data={
            "action": "save_permissions",
            "permission": ["payments", "delivery_coordinations"],
            "csrf_token": csrf_token_for(client),
        },
    )
    assert enable_features_response.status_code == 302
    expired_session_response = staff_client.get("/owner/team/workspace")
    assert expired_session_response.status_code == 302
    login_response = staff_client.get(expired_session_response.headers["Location"])
    assert b"Your account access or security settings changed" in login_response.data
    reauthentication_response = staff_client.post(
        "/auth/login",
        data={
            "email": "team-finance-staff@example.com",
            "password": "Password123!",
            "csrf_token": csrf_token_for(staff_client),
        },
    )
    assert reauthentication_response.status_code == 302

    workspace_response = staff_client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b"Payment records today" in workspace_response.data
    assert b"Active deliveries" in workspace_response.data
    assert b"Payment records" in workspace_response.data
    assert b"Delivery coordination" in workspace_response.data
    assert b"Store staff portal" in staff_client.get("/owner/payments").data
    assert staff_client.get("/owner/deliveries").status_code == 200
    assert staff_client.get("/owner/deliveries/new").status_code == 200

    disable_features_response = client.post(
        f"/owner/team/{staff_id}",
        data={
            "action": "save_permissions",
            "csrf_token": csrf_token_for(client),
        },
    )
    assert disable_features_response.status_code == 302
    expired_session_response = staff_client.get("/owner/payments")
    assert expired_session_response.status_code == 302
    login_response = staff_client.get(expired_session_response.headers["Location"])
    assert b"Your account access or security settings changed" in login_response.data
    assert staff_client.get("/owner/deliveries").status_code == 302


def test_delivery_permissions_separately_control_assignment_status_and_cod(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("team-driver-permission-owner@example.com", UserRole.OWNER.value)
        driver_user = _create_user(
            "team-driver-permission@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        order = Order(
            order_id="TEAM-COD-PERM-01",
            owner_id=owner.id,
            customer_name="Customer Test",
            amount=Decimal("1250.00"),
            payment_method="cod",
            payment_status="awaiting_payment",
            order_status="ready_for_delivery",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.flush()
        driver = Driver(
            owner_id=owner.id,
            user_id=driver_user.id,
            driver_name=driver_user.full_name,
            availability_status="available",
        )
        db.session.add(driver)
        db.session.flush()
        delivery = Delivery(
            owner_id=owner.id,
            order_id=order.order_id,
            customer_name=order.customer_name,
            delivery_address="12 Sampaguita St.",
            delivery_date=date.today(),
            time_slot="9:00 AM - 12:00 PM",
            driver_id=driver.driver_id,
            total_amount=order.amount,
            status="scheduled",
        )
        db.session.add(delivery)
        db.session.flush()
        owner_id = owner.id
        driver_user_id = driver_user.id
        delivery_id = delivery.delivery_id
        db.session.commit()

    _login_as(client, owner_id)
    disable_assigned_access = client.post(
        f"/owner/team/{driver_user_id}",
        data={
            "action": "save_permissions",
            "permission": ["delivery_status", "cod_collection"],
            "csrf_token": csrf_token_for(client),
        },
    )
    assert disable_assigned_access.status_code == 302

    driver_client = app.test_client()
    _login_as(driver_client, driver_user_id)
    workspace_response = driver_client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b"Delivery access is not enabled" in workspace_response.data

    _login_as(client, owner_id)
    enable_assignment_disable_status = client.post(
        f"/owner/team/{driver_user_id}",
        data={
            "action": "save_permissions",
            "permission": ["assigned_deliveries", "cod_collection"],
            "csrf_token": csrf_token_for(client),
        },
    )
    assert enable_assignment_disable_status.status_code == 302

    _login_as(driver_client, driver_user_id)
    workspace_response = driver_client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b"TEAM-COD-PERM-01" in workspace_response.data
    assert b"Status updates are disabled" in workspace_response.data
    assert driver_client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "start", "csrf_token": csrf_token_for(driver_client)},
    ).status_code == 403

    _login_as(client, owner_id)
    enable_status_disable_cod = client.post(
        f"/owner/team/{driver_user_id}",
        data={
            "action": "save_permissions",
            "permission": ["assigned_deliveries", "delivery_status"],
            "csrf_token": csrf_token_for(client),
        },
    )
    assert enable_status_disable_cod.status_code == 302

    _login_as(driver_client, driver_user_id)
    token = csrf_token_for(driver_client)
    accept_response = driver_client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "accept", "csrf_token": token},
    )
    assert accept_response.status_code == 302
    start_response = driver_client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "start", "csrf_token": token},
    )
    assert start_response.status_code == 302
    workspace_response = driver_client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b"Continue in-app navigation" in workspace_response.data
    assert b"Collect COD &amp; mark delivered" not in workspace_response.data
    assert b"Mark delivered" not in workspace_response.data
    assert driver_client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "complete_cod", "csrf_token": token},
    ).status_code == 403
    with app.app_context():
        order = db.session.get(Order, "TEAM-COD-PERM-01")
        delivery = db.session.get(Delivery, delivery_id)
        assert order.payment_status == "awaiting_payment"
        assert delivery.status == "out_for_delivery"
        assert db.session.scalar(
            db.select(Payment.payment_id).where(Payment.order_id == order.order_id)
        ) is None


def test_delivery_member_can_update_assigned_delivery_and_collect_cod(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_user("team-driver-owner@example.com", UserRole.OWNER.value)
        staff_user = _create_user(
            "team-order-staff@example.com",
            UserRole.STAFF.value,
            owner.id,
        )
        staff_user.team_permissions = {"orders": True}
        driver_user = _create_user(
            "team-driver@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        order = Order(
            order_id="TEAM-COD-001",
            owner_id=owner.id,
            customer_name="Customer Test",
            amount=Decimal("1250.00"),
            assigned_staff=staff_user,
            payment_method="cod",
            payment_status="awaiting_payment",
            order_status="ready_for_delivery",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.flush()
        driver = Driver(
            owner_id=owner.id,
            user_id=driver_user.id,
            driver_name=driver_user.full_name,
            availability_status="available",
            location_updated_at=datetime.now(timezone.utc),
        )
        db.session.add(driver)
        db.session.flush()
        delivery = Delivery(
            owner_id=owner.id,
            order_id=order.order_id,
            customer_name=order.customer_name,
            delivery_address="12 Sampaguita St.",
            delivery_date=date.today(),
            time_slot="9:00 AM - 12:00 PM",
            driver_id=driver.driver_id,
            total_amount=order.amount,
            status="scheduled",
        )
        db.session.add(delivery)
        db.session.flush()
        item = DeliveryItem(
            delivery_id=delivery.delivery_id,
            item_name="Cement",
            quantity=5,
            unit="bags",
            line_total=Decimal("1250.00"),
        )
        db.session.add(item)
        db.session.commit()
        owner_user_id = owner.id
        staff_user_id = staff_user.id
        driver_user_id = driver_user.id
        delivery_id = delivery.delivery_id
        delivery_item_id = item.delivery_item_id

    _login_as(client, driver_user_id)
    workspace_response = client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b"TEAM-COD-001" in workspace_response.data
    assert b"Confirm received &amp; accept" in workspace_response.data

    csrf_token = csrf_token_for(client)
    accept_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "accept", "csrf_token": csrf_token},
    )
    assert accept_response.status_code == 302
    start_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={"action": "start", "csrf_token": csrf_token},
    )
    assert start_response.status_code == 302
    cod_response = client.post(
        f"/owner/team/workspace/deliveries/{delivery_id}",
        data={
            "action": "complete_cod",
            "csrf_token": csrf_token,
            "receiver_name": "Customer Test",
            f"delivered_quantity_{delivery_item_id}": "5",
            "actual_cash_received": "1250.00",
            "proof_of_delivery": _proof_upload(),
        },
        content_type="multipart/form-data",
    )
    assert cod_response.status_code == 302

    with app.app_context():
        order = db.session.get(Order, "TEAM-COD-001")
        delivery = db.session.get(Delivery, delivery_id)
        driver = db.session.scalar(
            db.select(Driver).where(Driver.user_id == driver_user_id)
        )
        payment = db.session.scalar(
            db.select(Payment).where(Payment.order_id == "TEAM-COD-001")
        )
        collection = db.session.scalar(
            db.select(CODCollection).where(CODCollection.delivery_id == delivery_id)
        )
        assert delivery.status == "delivered"
        assert order.order_status == "delivered"
        assert order.payment_status == "awaiting_payment"
        assert payment is None
        assert collection is not None
        assert collection.expected_amount == Decimal("1250.00")
        assert collection.collected_amount == Decimal("1250.00")
        assert collection.status == "pending_remittance"
        assert collection.collected_by_id == driver_user_id
        assert delivery.receiver_name == "Customer Test"
        assert delivery.proof_of_delivery_key
        assert driver.location_updated_at is None

    _login_as(client, staff_user_id)
    staff_csrf_token = csrf_token_for(client)
    staff_verify_response = client.post(
        "/owner/orders/TEAM-COD-001/view",
        data={
            "action": "verify_cod_remittance",
            "csrf_token": staff_csrf_token,
            "remitted_amount": "1250.00",
        },
    )
    assert staff_verify_response.status_code == 403

    _login_as(client, owner_user_id)
    owner_csrf_token = csrf_token_for(client)
    verify_response = client.post(
        "/owner/orders/TEAM-COD-001/view",
        data={
            "action": "verify_cod_remittance",
            "csrf_token": owner_csrf_token,
            "remitted_amount": "1250.00",
        },
    )
    assert verify_response.status_code == 302
    with app.app_context():
        order = db.session.get(Order, "TEAM-COD-001")
        collection = db.session.scalar(
            db.select(CODCollection).where(CODCollection.delivery_id == delivery_id)
        )
        payment = db.session.scalar(
            db.select(Payment).where(Payment.order_id == "TEAM-COD-001")
        )
        assert order.payment_status == "paid"
        assert order.order_status == "delivered"
        assert collection.status == "verified"
        assert collection.remitted_amount == Decimal("1250.00")
        assert payment.amount == Decimal("1250.00")
