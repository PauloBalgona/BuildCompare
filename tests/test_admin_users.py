import pytest
from sqlalchemy import event

from app.extensions import db
from app.models.user import AccountStatus, User, UserRole
from app.routes import admin as admin_routes


def _create_user(
    email,
    role=UserRole.CUSTOMER.value,
    is_active=True,
    account_status=AccountStatus.APPROVED.value,
):
    user = User(
        first_name="Test",
        last_name="User",
        email=email,
        role=role,
        account_status=account_status,
        is_active=is_active,
    )
    user.set_password("Password123!")
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, email, csrf_token_for):
    return client.post(
        "/auth/login",
        data={"email": email, "password": "Password123!"},
        headers={"X-CSRFToken": csrf_token_for(client)},
    )


def test_admin_user_list_detects_new_registration(app, csrf_token_for):
    admin_client = app.test_client()
    registration_client = app.test_client()

    with app.app_context():
        admin = _create_user("admin@gmail.com", role=UserRole.ADMIN.value)
        admin_email = admin.email

    assert _login(admin_client, admin_email, csrf_token_for).status_code == 302
    latest_state_queries = []

    def capture_latest_state_query(
        connection,
        cursor,
        statement,
        parameters,
        context,
        executemany,
    ):
        if "from users" in statement.lower():
            latest_state_queries.append(statement)

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", capture_latest_state_query)
    try:
        before = admin_client.get("/admin/users/latest-id")
    finally:
        with app.app_context():
            event.remove(db.engine, "before_cursor_execute", capture_latest_state_query)

    assert before.status_code == 200
    assert len(latest_state_queries) == 2
    assert "latest_owner_id" not in before.get_json()
    initial_latest_id = before.get_json()["latest_user_id"]
    initial_updated_at = before.get_json()["updated_at"]

    response = registration_client.post(
        "/auth/register",
        data={
            "role": UserRole.CUSTOMER.value,
            "first_name": "New",
            "last_name": "Customer",
            "email": "newcustomer@gmail.com",
            "phone": "09171234567",
            "password": "Password123!",
            "confirm_password": "Password123!",
        },
        headers={"X-CSRFToken": csrf_token_for(registration_client)},
    )
    assert response.status_code == 302

    latest = admin_client.get("/admin/users/latest-id")
    assert latest.status_code == 200
    assert latest.get_json()["latest_user_id"] > initial_latest_id
    assert latest.get_json()["updated_at"] != initial_updated_at

    user_list = admin_client.get("/admin/users")
    assert user_list.status_code == 200
    assert b"newcustomer@gmail.com" in user_list.data
    assert b"data-admin-live-users" in user_list.data

    dashboard = admin_client.get("/admin/dashboard")
    assert dashboard.status_code == 200
    assert b"newcustomer@gmail.com" in dashboard.data
    assert b"data-admin-live-users" in dashboard.data
    assert b'href="/admin/stores?tab=pending"' in dashboard.data
    assert b'href="/admin/users"' in dashboard.data
    assert b'id="recent-activities"' in dashboard.data
    assert b'href="#recent-activities"' in dashboard.data
    assert admin_client.get("/admin/stores?tab=pending").status_code == 200


def test_disabling_user_expires_existing_session(app, csrf_token_for):
    admin_client = app.test_client()
    target_client = app.test_client()

    with app.app_context():
        admin = _create_user("admin@gmail.com", role=UserRole.ADMIN.value)
        target = _create_user("target@gmail.com", role=UserRole.ADMIN.value)
        admin_email = admin.email
        target_email = target.email
        target_id = target.id

    assert _login(admin_client, admin_email, csrf_token_for).status_code == 302
    assert _login(target_client, target_email, csrf_token_for).status_code == 302

    disable_response = admin_client.post(
        f"/admin/users/{target_id}/status",
        json={"status": "inactive"},
        headers={"X-CSRFToken": csrf_token_for(admin_client)},
    )
    assert disable_response.status_code == 200

    blocked_response = target_client.get("/admin/users")
    assert blocked_response.status_code == 302
    assert "/auth/login" in blocked_response.headers["Location"]
    with target_client.session_transaction() as session:
        assert "_user_id" not in session

    assert _login(target_client, target_email, csrf_token_for).status_code == 401

    activate_response = admin_client.post(
        f"/admin/users/{target_id}/status",
        json={"status": "active"},
        headers={"X-CSRFToken": csrf_token_for(admin_client)},
    )
    assert activate_response.status_code == 200
    assert target_client.get("/admin/users").status_code == 302

    assert _login(target_client, target_email, csrf_token_for).status_code == 302
    assert target_client.get("/admin/users").status_code == 200


def test_disabled_email_cannot_register_again(app, client, csrf_token_for):
    with app.app_context():
        _create_user(
            "disabled@gmail.com",
            is_active=False,
        )

    response = client.post(
        "/auth/register",
        data={
            "role": UserRole.CUSTOMER.value,
            "first_name": "Disabled",
            "last_name": "User",
            "email": "disabled@gmail.com",
            "phone": "09171234567",
            "password": "Password123!",
            "confirm_password": "Password123!",
        },
        headers={"X-CSRFToken": csrf_token_for(client)},
    )

    assert response.status_code == 409


def test_admin_user_list_filters_and_limits_in_database(app, csrf_token_for):
    admin_client = app.test_client()
    with app.app_context():
        admin = _create_user("admin@gmail.com", role=UserRole.ADMIN.value)
        admin_email = admin.email
        for index in range(11):
            _create_user(f"customer-{index:02}@gmail.com")

    assert _login(admin_client, admin_email, csrf_token_for).status_code == 302
    queries = []

    def capture_query(connection, cursor, statement, parameters, context, executemany):
        if "from users" in statement.lower() and "limit" in statement.lower():
            queries.append(statement)

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", capture_query)
    try:
        response = admin_client.get("/admin/users?role=customer&status=active&page=2")
    finally:
        with app.app_context():
            event.remove(db.engine, "before_cursor_execute", capture_query)

    assert response.status_code == 200
    assert b"customer-00@gmail.com" in response.data
    assert b"customer-10@gmail.com" not in response.data
    assert queries


def test_admin_user_search_supports_substrings_prefixes_and_literal_wildcards(
    app,
    csrf_token_for,
):
    admin_client = app.test_client()
    with app.app_context():
        admin = _create_user("admin@gmail.com", role=UserRole.ADMIN.value)
        admin_email = admin.email
        matching_user = _create_user("jonathan.builder@gmail.com")
        matching_user.first_name = "Jonathan"
        matching_user.last_name = "Builder"
        db.session.commit()
        _create_user("jane.customer@gmail.com")

    assert _login(admin_client, admin_email, csrf_token_for).status_code == 302

    substring_response = admin_client.get("/admin/users?q=athan")
    assert substring_response.status_code == 200
    assert b"jonathan.builder@gmail.com" in substring_response.data
    assert b"jane.customer@gmail.com" not in substring_response.data

    prefix_response = admin_client.get("/admin/users?q=jo")
    assert prefix_response.status_code == 200
    assert b"jonathan.builder@gmail.com" in prefix_response.data

    wildcard_response = admin_client.get("/admin/users?q=%25")
    assert wildcard_response.status_code == 200
    assert b"jonathan.builder@gmail.com" not in wildcard_response.data


@pytest.mark.parametrize(
    "search_query",
    [
        "one two three four five six seven",
        "x" * 121,
    ],
)
def test_admin_search_rejects_queries_that_create_too_many_filters(
    app,
    csrf_token_for,
    search_query,
):
    admin_client = app.test_client()
    with app.app_context():
        admin = _create_user("admin@gmail.com", role=UserRole.ADMIN.value)
        admin_email = admin.email

    assert _login(admin_client, admin_email, csrf_token_for).status_code == 302
    response = admin_client.get(
        "/admin/users",
        query_string={"q": search_query},
    )

    assert response.status_code == 200
    assert b"Search is limited to 120 characters and 6 words." in response.data


def test_store_search_matches_fallback_store_name_and_location(app, csrf_token_for):
    admin_client = app.test_client()
    with app.app_context():
        admin = _create_user("admin@gmail.com", role=UserRole.ADMIN.value)
        admin_email = admin.email
        owner = _create_user(
            "owner@example.com",
            role=UserRole.OWNER.value,
            account_status=AccountStatus.PENDING.value,
        )
        owner.first_name = "North"
        owner.last_name = "Pampanga"
        owner.store_location = "San Fernando"
        db.session.commit()

    assert _login(admin_client, admin_email, csrf_token_for).status_code == 302

    fallback_name_response = admin_client.get("/admin/stores?tab=pending&q=ware")
    assert fallback_name_response.status_code == 200
    assert b"owner@example.com" in fallback_name_response.data

    location_response = admin_client.get("/admin/stores?tab=pending&q=fer")
    assert location_response.status_code == 200
    assert b"owner@example.com" in location_response.data


def test_store_list_filters_and_limits_in_database(app, csrf_token_for):
    admin_client = app.test_client()
    with app.app_context():
        admin = _create_user("admin@gmail.com", role=UserRole.ADMIN.value)
        admin_email = admin.email
        for index in range(7):
            _create_user(
                f"owner-{index:02}@gmail.com",
                role=UserRole.OWNER.value,
                account_status=AccountStatus.PENDING.value,
            )

    assert _login(admin_client, admin_email, csrf_token_for).status_code == 302
    queries = []
    user_queries = []

    def capture_query(connection, cursor, statement, parameters, context, executemany):
        normalized_statement = statement.lower()
        if "from users" in normalized_statement:
            user_queries.append(normalized_statement)
        if "from users" in normalized_statement and "limit" in normalized_statement:
            queries.append(statement)

    with app.app_context():
        event.listen(db.engine, "before_cursor_execute", capture_query)
    try:
        response = admin_client.get("/admin/stores?tab=pending&page=2")
    finally:
        with app.app_context():
            event.remove(db.engine, "before_cursor_execute", capture_query)

    assert response.status_code == 200
    assert b"owner-01@gmail.com" in response.data
    assert b"owner-06@gmail.com" not in response.data
    assert b"data-admin-live-users" in response.data
    assert queries
    aggregate_queries = [
        statement
        for statement in user_queries
        if "count(" in statement or "sum(" in statement
    ]
    assert len(aggregate_queries) == 2


def test_owner_rejection_commits_before_queueing_notification(
    app,
    monkeypatch,
    csrf_token_for,
):
    admin_client = app.test_client()
    with app.app_context():
        admin = _create_user("admin@gmail.com", role=UserRole.ADMIN.value)
        owner = _create_user(
            "owner@gmail.com",
            role=UserRole.OWNER.value,
            account_status=AccountStatus.PENDING.value,
        )
        admin_email = admin.email
        owner_id = owner.id

    assert _login(admin_client, admin_email, csrf_token_for).status_code == 302
    submitted = []

    class CaptureExecutor:
        def submit(self, function, app, owner_email, store_name, remarks):
            with app.app_context():
                rejected_owner = db.session.get(User, owner_id)
                assert rejected_owner.is_active is False
                assert rejected_owner.review_remarks == "Missing permit"
            submitted.append((owner_email, store_name, remarks))

    monkeypatch.setattr(admin_routes, "_email_executor", CaptureExecutor())
    monkeypatch.setattr(
        admin_routes,
        "_send_rejection_email",
        lambda *args, **kwargs: pytest.fail("email must not block the request"),
    )

    response = admin_client.post(
        f"/admin/stores/{owner_id}/reject",
        json={"remarks": "Missing permit"},
        headers={"X-CSRFToken": csrf_token_for(admin_client)},
    )

    assert response.status_code == 200
    assert response.get_json()["email_queued"] is True
    assert submitted == [("owner@gmail.com", "owner@gmail.com", "Missing permit")]
