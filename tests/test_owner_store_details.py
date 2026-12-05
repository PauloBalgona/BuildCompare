from datetime import time

from app.extensions import db
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole


def _create_owner(email, *, store_name=None, store_location=None):
    owner = User(
        first_name="Store",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
        store_name=store_name,
        store_location=store_location,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def _store_form_data():
    return {
        "store_name": "Northside Building Supply",
        "registered_business_name": "Northside Builders Inc.",
        "business_description": "Materials for home and construction projects.",
        "business_type": "Hardware & Construction Supply",
        "tin_registration_no": "123-456-789",
        "street_address": "128 Commonwealth Avenue",
        "barangay": "Holy Spirit",
        "city_municipality": "Quezon City",
        "province": "Metro Manila",
        "postal_code": "1127",
        "phone_number": "+63 2 8123 4567",
        "email_address": "hello@northside.example",
        "operating_days": "Monday-Saturday",
        "opening_time": "07:00",
        "closing_time": "18:00",
        "is_open": "open",
    }


def test_store_details_page_shows_and_updates_only_the_current_owners_profile(
    app,
    client,
    csrf_token_for,
):
    csrf_token = csrf_token_for(client)
    with app.app_context():
        owner = _create_owner("store-details-owner@example.com")
        other_owner = _create_owner("store-details-other@example.com")
        store = StoreDetails(
            owner_id=owner.id,
            store_name="Northside Building Supply",
            registered_business_name="Northside Builders Inc.",
            business_description="Materials for home and construction projects.",
            business_type="Hardware & Construction Supply",
            tin_registration_no="123-456-789",
            street_address="128 Commonwealth Avenue",
            barangay="Holy Spirit",
            city_municipality="Quezon City",
            province="Metro Manila",
            postal_code="1127",
            phone_number="+63 2 8123 4567",
            email_address="hello@northside.example",
            operating_days="Monday-Saturday",
            opening_time=time(7, 0),
            closing_time=time(18, 0),
            is_open=True,
        )
        private_store = StoreDetails(
            owner_id=other_owner.id,
            store_name="Private Building Supply",
            business_type="Hardware retailer",
            street_address="Private Street",
            city_municipality="Pasig",
            province="Metro Manila",
            phone_number="09123456789",
            email_address="private@example.com",
        )
        db.session.add_all([store, private_store])
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/store-details")
    edit_response = client.get("/owner/store-details/edit")

    assert response.status_code == 200
    assert b'href="/owner/store-details" class="owner-nav-item is-active"' in response.data
    assert b'href="/owner/store-details/edit"' in response.data
    assert b">Edit</span>" in response.data
    assert b"Northside Building Supply" in response.data
    assert b"Northside Builders Inc." in response.data
    assert b"128 Commonwealth Avenue" in response.data
    assert b"Monday-Saturday" in response.data
    assert b"7:00 AM" in response.data
    assert b"Private Building Supply" not in response.data
    assert b"private@example.com" not in response.data
    assert edit_response.status_code == 200
    assert b"Save changes" in edit_response.data
    assert b'value="Northside Building Supply"' in edit_response.data
    assert b'value="Northside Builders Inc."' in edit_response.data
    assert b'value="07:00"' in edit_response.data

    updated_data = _store_form_data()
    updated_data["store_name"] = "Northside Supply Center"
    updated_data["is_open"] = "closed"
    update_response = client.post(
        "/owner/store-details/edit",
        data={**updated_data, "csrf_token": csrf_token},
    )
    updated_page = client.get("/owner/store-details")

    assert update_response.status_code == 302
    assert b"Northside Supply Center" in updated_page.data
    assert b"Northside Building Supply" not in updated_page.data
    with app.app_context():
        updated_store = db.session.scalar(
            db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
        )
        assert updated_store.store_name == "Northside Supply Center"
        assert updated_store.is_open is False


def test_store_details_form_saves_for_owner_without_existing_row(app, client, csrf_token_for):
    csrf_token = csrf_token_for(client)
    with app.app_context():
        owner = _create_owner(
            "store-details-create@example.com",
            store_name="Old Store Name",
            store_location="Old location",
        )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    details_response = client.get("/owner/store-details")
    edit_page_response = client.get("/owner/store-details/edit")
    response = client.post(
        "/owner/store-details/edit",
        data={**_store_form_data(), "csrf_token": csrf_token},
    )

    assert details_response.status_code == 200
    assert b"Store details are not filled in yet" in details_response.data
    assert b'href="/owner/store-details/edit"' in details_response.data
    assert b">Edit</span>" in details_response.data
    assert b'value="Old Store Name"' in edit_page_response.data
    assert b'value="store-details-create@example.com"' in edit_page_response.data
    assert b"Save changes" in edit_page_response.data
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/owner/store-details")
    with app.app_context():
        store = db.session.scalar(
            db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
        )
        owner = db.session.get(User, owner_id)

        assert store is not None
        assert store.store_name == "Northside Building Supply"
        assert store.registered_business_name == "Northside Builders Inc."
        assert store.business_description == "Materials for home and construction projects."
        assert store.opening_time == time(7, 0)
        assert store.closing_time == time(18, 0)
        assert owner.store_name == "Northside Building Supply"
        assert owner.store_location == "Quezon City, Metro Manila"


def test_store_details_reject_invalid_hours_without_creating_a_profile(
    app,
    client,
    csrf_token_for,
):
    csrf_token = csrf_token_for(client)
    with app.app_context():
        owner = _create_owner("store-details-invalid@example.com")
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    invalid_data = _store_form_data()
    invalid_data["opening_time"] = "18:00"
    invalid_data["closing_time"] = "09:00"
    response = client.post(
        "/owner/store-details/edit",
        data={**invalid_data, "csrf_token": csrf_token},
    )

    assert response.status_code == 400
    assert b"Closing time must be later than opening time." in response.data
    with app.app_context():
        store = db.session.scalar(
            db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
        )
        assert store is None
