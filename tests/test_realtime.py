from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db, socketio
from app.models.comparison import CustomerComparisonList
from app.models.customer_cart import CustomerCart
from app.models.product import Product
from app.models.user import AccountStatus, User, UserRole
from app.realtime import (
    init_realtime,
    publish_delivery_location,
    publish_delivery_status,
)


def test_init_realtime_uses_configured_message_queue(app, monkeypatch):
    queue_url = "redis://redis.internal:6379/0"
    captured_options = {}

    def capture_init_app(_app, **options):
        captured_options.update(options)

    monkeypatch.setattr(socketio, "init_app", capture_init_app)
    app.config["SOCKETIO_MESSAGE_QUEUE"] = queue_url

    init_realtime(app)

    assert captured_options["message_queue"] == queue_url
    assert captured_options["async_mode"] == "threading"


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


def test_websocket_notifications_are_authorized_and_store_scoped(app):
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
        driver = _create_user(
            "realtime-driver@example.com",
            UserRole.DELIVERY.value,
            owner.id,
        )
        customer = _create_user("realtime-customer@example.com", UserRole.CUSTOMER.value)
        other_customer = _create_user(
            "realtime-other-customer@example.com",
            UserRole.CUSTOMER.value,
        )
        admin = _create_user("realtime-admin@example.com", UserRole.ADMIN.value)
        owner_id = owner.id
        owner_user_id = owner.id
        staff_id = staff.id
        other_staff_id = other_staff.id
        driver_id = driver.id
        customer_id = customer.id
        other_customer_id = other_customer.id
        admin_id = admin.id
        db.session.commit()

    staff_flask_client = app.test_client()
    other_staff_flask_client = app.test_client()
    owner_flask_client = app.test_client()
    admin_flask_client = app.test_client()
    driver_flask_client = app.test_client()
    customer_flask_client = app.test_client()
    other_customer_flask_client = app.test_client()
    _login_as(staff_flask_client, staff_id)
    _login_as(other_staff_flask_client, other_staff_id)
    _login_as(owner_flask_client, owner_user_id)
    _login_as(admin_flask_client, admin_id)
    _login_as(driver_flask_client, driver_id)
    _login_as(customer_flask_client, customer_id)
    _login_as(other_customer_flask_client, other_customer_id)
    app.config["DEBUG"] = False
    workspace_response = staff_flask_client.get("/owner/team/workspace")
    assert workspace_response.status_code == 200
    assert b'data-live-transport="websocket"' in workspace_response.data
    assert b"data-staff-update-notice" in workspace_response.data
    assert b"latest store changes are now available" in workspace_response.data
    customer_response = customer_flask_client.get("/materials")
    assert customer_response.status_code == 200
    assert b'data-customer-live-transport="websocket"' in customer_response.data
    app.config["DEBUG"] = True
    debug_workspace_response = staff_flask_client.get("/owner/team/workspace")
    assert debug_workspace_response.status_code == 200
    assert b'data-live-transport="polling"' in debug_workspace_response.data
    debug_customer_response = customer_flask_client.get("/materials")
    assert debug_customer_response.status_code == 200
    assert b'data-customer-live-transport="polling"' in debug_customer_response.data
    polling_handshake = staff_flask_client.get(
        "/socket.io/?EIO=4&transport=polling"
    )
    assert polling_handshake.status_code == 200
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
    owner_socket = socketio.test_client(
        app,
        flask_test_client=owner_flask_client,
        namespace="/owner",
    )
    unauthorized_owner_socket = socketio.test_client(
        app,
        flask_test_client=staff_flask_client,
        namespace="/owner",
    )
    admin_socket = socketio.test_client(
        app,
        flask_test_client=admin_flask_client,
        namespace="/admin",
    )
    driver_staff_socket = socketio.test_client(
        app,
        flask_test_client=driver_flask_client,
        namespace="/staff",
    )
    customer_socket = socketio.test_client(
        app,
        flask_test_client=customer_flask_client,
        namespace="/customer",
    )
    other_customer_socket = socketio.test_client(
        app,
        flask_test_client=other_customer_flask_client,
        namespace="/customer",
    )
    unauthorized_admin_socket = socketio.test_client(
        app,
        flask_test_client=owner_flask_client,
        namespace="/admin",
    )
    anonymous_socket = socketio.test_client(app, namespace="/staff")

    assert staff_socket.is_connected("/staff")
    assert other_staff_socket.is_connected("/staff")
    assert owner_socket.is_connected("/owner")
    assert admin_socket.is_connected("/admin")
    assert not unauthorized_owner_socket.is_connected("/owner")
    assert not unauthorized_admin_socket.is_connected("/admin")
    assert not anonymous_socket.is_connected("/staff")
    assert not driver_staff_socket.is_connected("/staff")
    assert customer_socket.is_connected("/customer")
    assert other_customer_socket.is_connected("/customer")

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
    owner_events = owner_socket.get_received("/owner")
    admin_events = admin_socket.get_received("/admin")
    assert [event["name"] for event in staff_events] == ["workspace_changed"]
    assert other_store_events == []
    assert [event["name"] for event in owner_events] == ["workspace_changed"]
    assert [event["name"] for event in admin_events] == ["admin_data_changed"]
    for customer_events in (
        customer_socket.get_received("/customer"),
        other_customer_socket.get_received("/customer"),
    ):
        assert [event["name"] for event in customer_events] == [
            "marketplace_changed"
        ]
        assert customer_events[0]["args"][0] == {"refresh": True}

    with app.app_context():
        owner = db.session.get(User, owner_id)
        owner.store_name = "Updated Realtime Hardware"
        db.session.commit()

    for customer_events in (
        customer_socket.get_received("/customer"),
        other_customer_socket.get_received("/customer"),
    ):
        assert [event["name"] for event in customer_events] == [
            "marketplace_changed"
        ]
    assert [event["name"] for event in admin_socket.get_received("/admin")] == [
        "admin_data_changed"
    ]
    assert [event["name"] for event in owner_socket.get_received("/owner")] == [
        "workspace_changed"
    ]
    assert [event["name"] for event in staff_socket.get_received("/staff")] == [
        "workspace_changed"
    ]
    assert other_staff_socket.get_received("/staff") == []

    with app.app_context():
        db.session.add(
            CustomerComparisonList(
                customer_id=customer_id,
                project_name="Realtime project",
            )
        )
        db.session.commit()

    customer_events = customer_socket.get_received("/customer")
    assert [event["name"] for event in customer_events] == [
        "customer_data_changed"
    ]
    assert customer_events[0]["args"][0] == {"refresh": True}
    assert other_customer_socket.get_received("/customer") == []

    with app.app_context():
        db.session.add(CustomerCart(customer_id=customer_id, owner_id=owner_id))
        db.session.commit()

    customer_events = customer_socket.get_received("/customer")
    assert [event["name"] for event in customer_events] == [
        "customer_data_changed"
    ]
    assert other_customer_socket.get_received("/customer") == []
    assert owner_socket.get_received("/owner") == []
    assert staff_socket.get_received("/staff") == []
    assert admin_socket.get_received("/admin") == []

    with app.app_context():
        db.session.add(
            _create_user(
                "realtime-new-staff@example.com",
                UserRole.STAFF.value,
                owner_id,
            )
        )
        db.session.commit()

    assert [event["name"] for event in admin_socket.get_received("/admin")] == [
        "admin_data_changed"
    ]
    assert [event["name"] for event in owner_socket.get_received("/owner")] == [
        "workspace_changed"
    ]
    assert [event["name"] for event in staff_socket.get_received("/staff")] == [
        "workspace_changed"
    ]

    publish_delivery_location(
        owner_id=owner_id,
        customer_id=customer_id,
        delivery_id=123,
        latitude=15.0289,
        longitude=120.6895,
        accuracy=12,
        status="out_for_delivery",
        updated_at=datetime.now(timezone.utc),
    )
    assert [event["name"] for event in staff_socket.get_received("/staff")] == [
        "delivery_location"
    ]
    assert [event["name"] for event in owner_socket.get_received("/owner")] == [
        "delivery_location"
    ]
    customer_events = customer_socket.get_received("/customer")
    assert [event["name"] for event in customer_events] == ["delivery_location"]
    assert customer_events[0]["args"][0]["delivery_id"] == 123
    assert other_customer_socket.get_received("/customer") == []

    publish_delivery_status(
        customer_id=customer_id,
        delivery_id=123,
        status="delivered",
        accepted=True,
        updated_at=datetime.now(timezone.utc),
    )
    status_events = customer_socket.get_received("/customer")
    assert [event["name"] for event in status_events] == ["delivery_status"]
    assert status_events[0]["args"][0]["status"] == "delivered"
    assert other_customer_socket.get_received("/customer") == []

    staff_socket.disconnect(namespace="/staff")
    other_staff_socket.disconnect(namespace="/staff")
    owner_socket.disconnect(namespace="/owner")
    admin_socket.disconnect(namespace="/admin")
    customer_socket.disconnect(namespace="/customer")
    other_customer_socket.disconnect(namespace="/customer")
