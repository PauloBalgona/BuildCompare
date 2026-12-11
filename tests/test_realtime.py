from decimal import Decimal

from app.extensions import db, socketio
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole


def _create_user(email, role, owner_id=None):
    user = User(
        first_name="Realtime",
        last_name="Test",
        email=email,
        role=role,
        account_status=AccountStatus.APPROVED.value,
        owner_id=owner_id,
        is_active=True,
    )
    user.set_password("Password123!")
    db.session.add(user)
    db.session.flush()
    return user


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
        session["_auth_version"] = 0


def test_staff_websocket_receives_only_its_store_change_notifications(app):
    with app.app_context():
        owner = _create_user("realtime-owner@example.com", UserRole.OWNER.value)
        other_owner = _create_user(
            "realtime-other-owner@example.com",
            UserRole.OWNER.value,
        )
        staff = _create_user(
            "realtime-staff@example.com",
            UserRole.STAFF.value,
            owner.id,
        )
        other_staff = _create_user(
            "realtime-other-staff@example.com",
            UserRole.STAFF.value,
            other_owner.id,
        )
        owner_id = owner.id
        staff_id = staff.id
        other_staff_id = other_staff.id
        db.session.commit()

    staff_flask_client = app.test_client()
    other_staff_flask_client = app.test_client()
    _login_as(staff_flask_client, staff_id)
    _login_as(other_staff_flask_client, other_staff_id)
    workspace_response = staff_flask_client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b"data-staff-update-notice" in workspace_response.data
    assert b"latest store changes are now available" in workspace_response.data
    staff_socket = socketio.test_client(
        app,
        flask_test_client=staff_flask_client,
        namespace="/staff",
    )
    other_staff_socket = socketio.test_client(
        app,
        flask_test_client=other_staff_flask_client,
        namespace="/staff",
    )
    anonymous_socket = socketio.test_client(app, namespace="/staff")

    assert staff_socket.is_connected("/staff")
    assert other_staff_socket.is_connected("/staff")
    assert not anonymous_socket.is_connected("/staff")

    with app.app_context():
        db.session.add(
            Product(
                owner_id=owner_id,
                sku="REALTIME-001",
                product_name="Realtime product",
                specification="Standard",
                retail_price=Decimal("125.00"),
                stock_quantity=4,
                low_stock_threshold=1,
                product_status="active",
            )
        )
        db.session.commit()

    staff_events = staff_socket.get_received("/staff")
    other_store_events = other_staff_socket.get_received("/staff")
    assert [event["name"] for event in staff_events] == ["workspace_changed"]
    assert other_store_events == []

    staff_socket.disconnect(namespace="/staff")
    other_staff_socket.disconnect(namespace="/staff")
