from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from app.extensions import db
from app.models.catalog import MeasurementUnit
from app.models.commerce import Quotation, QuotationItem
from app.models.product import Product
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.routes import owner as owner_routes


def _create_owner(email):
    owner = User(
        first_name="Quote",
        last_name="Owner",
        email=email,
        role=UserRole.OWNER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    owner.set_password("Password123!")
    db.session.add(owner)
    db.session.flush()
    return owner


def _create_quotation(owner_id, number, customer, status, created_at=None):
    quotation = Quotation(
        owner_id=owner_id,
        quotation_number=number,
        customer_name=customer,
        subtotal=Decimal("100.00"),
        delivery_fee=Decimal("0.00"),
        discount=Decimal("0.00"),
        quotation_total=Decimal("100.00"),
        status=status,
        created_at=created_at or datetime.now(timezone.utc),
    )
    db.session.add(quotation)
    db.session.flush()
    return quotation


def _create_customer(email):
    customer = User(
        first_name="Mia",
        last_name="Ramos",
        email=email,
        phone="09171234567",
        role=UserRole.CUSTOMER.value,
        account_status=AccountStatus.APPROVED.value,
    )
    customer.set_password("Password123!")
    db.session.add(customer)
    db.session.flush()
    return customer


def _create_material(owner_id):
    unit = MeasurementUnit(
        unit_name="Bag",
        abbreviation="bag",
        measurement_type="Count",
        conversion_value=Decimal("1.0000"),
        status="active",
    )
    db.session.add(unit)
    db.session.flush()
    product = Product(
        owner_id=owner_id,
        sku="QUOTE-CEMENT",
        product_name="Portland cement",
        specification="40 kg · Type 1",
        measurement_unit_id=unit.unit_id,
        retail_price=Decimal("250.00"),
        stock_quantity=20,
        low_stock_threshold=5,
        product_status="active",
    )
    db.session.add(product)
    db.session.flush()
    return product


def _login_as(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True


def test_quotations_page_is_owner_scoped_and_shows_live_status_counts(app, client):
    with app.app_context():
        owner = _create_owner("quotation-page-owner@example.com")
        other_owner = _create_owner("other-quotation-page-owner@example.com")
        review = _create_quotation(owner.id, "Q-101", "Mia Ramos", "to_review")
        list_product = _create_material(owner.id)
        list_product.image_url = "https://images.example.test/quotation-list-cement.png"
        _create_quotation(owner.id, "Q-102", "Sofia Garcia", "draft")
        sent = _create_quotation(owner.id, "Q-103", "Mark Torres", "sent")
        sent_id = sent.quotation_id
        _create_quotation(owner.id, "Q-104", "Luis Cruz", "accepted")
        _create_quotation(owner.id, "Q-105", "Ben Mendoza", "preparing")
        _create_quotation(
            other_owner.id,
            "PRIVATE-QUOTE",
            "Private customer",
            "to_review",
        )
        db.session.add(
            QuotationItem(
                quotation_id=review.quotation_id,
                product_id=list_product.product_id,
                product_name="Cement",
                specification="40 kg",
                quantity=2,
                unit="bags",
                unit_price=Decimal("50.00"),
                line_total=Decimal("100.00"),
            )
        )
        owner_id = owner.id
        review_id = review.quotation_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/quotations")

    assert response.status_code == 200
    assert b'href="/owner/quotations" class="owner-nav-item is-active"' in response.data
    assert b"All requests" in response.data
    assert b"To review" in response.data
    assert b"Drafts" in response.data
    assert b"Sent" in response.data
    assert b"Accepted" in response.data
    assert b"Q-101" in response.data
    assert b"https://images.example.test/quotation-list-cement.png" in response.data
    assert f'href="/owner/quotations/{review_id}/prepare"'.encode() in response.data
    assert f'href="/owner/quotations/{sent_id}/view"'.encode() in response.data
    assert b"Mia Ramos" in response.data
    assert b">1<" in response.data
    assert b"Private customer" not in response.data
    assert b"PRIVATE-QUOTE" not in response.data


def test_quotations_tabs_search_and_status_filters(app, client):
    with app.app_context():
        owner = _create_owner("quotation-filter-owner@example.com")
        _create_quotation(owner.id, "Q-201", "Unique Customer", "to_review")
        _create_quotation(owner.id, "Q-202", "Other Customer", "draft")
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    filtered_response = client.get("/owner/quotations?status=to_review")
    search_response = client.get("/owner/quotations?q=Unique")

    assert filtered_response.status_code == 200
    assert b"Q-201" in filtered_response.data
    assert b"Q-202" not in filtered_response.data
    assert search_response.status_code == 200
    assert b"Unique Customer" in search_response.data
    assert b"Other Customer" not in search_response.data
    assert client.get("/owner/quotations?status=unknown").status_code == 400


def test_quotations_preview_and_view_all_are_bounded(app, client):
    with app.app_context():
        owner = _create_owner("quotation-list-owner@example.com")
        base_time = datetime.now(timezone.utc)
        for index in range(12):
            _create_quotation(
                owner.id,
                f"Q-{300 + index}",
                f"Customer {index}",
                "to_review",
                base_time - timedelta(minutes=index),
            )
        owner_id = owner.id
        db.session.commit()

    _login_as(client, owner_id)
    preview_response = client.get("/owner/quotations")
    all_response = client.get("/owner/quotations?view=all")
    second_page_response = client.get("/owner/quotations?view=all&page=2")

    assert preview_response.status_code == 200
    assert preview_response.data.count(b'class="owner-quotation-request"') == 6
    assert b"Q-300" in preview_response.data
    assert b"Q-305" in preview_response.data
    assert b"Q-306" not in preview_response.data
    assert all_response.status_code == 200
    assert all_response.data.count(b'class="owner-quotation-request"') == 10
    assert second_page_response.status_code == 200
    assert second_page_response.data.count(b'class="owner-quotation-request"') == 2
    assert b"Q-311" in second_page_response.data


def test_prepare_quotation_is_owner_scoped_and_prefills_request(app, client):
    with app.app_context():
        owner = _create_owner("quotation-prepare-owner@example.com")
        other_owner = _create_owner("other-quotation-prepare@example.com")
        customer = _create_customer("mia-ramos@example.com")
        product = _create_material(owner.id)
        product.image_url = "https://images.example.test/quotation-prepare-cement.png"
        quotation = _create_quotation(owner.id, "Q-401", "Mia Ramos", "to_review")
        quotation.customer_id = customer.id
        quotation.contact_number = customer.phone
        quotation.email_address = customer.email
        quotation.project_name = "Santos Residence - Phase 1"
        quotation.delivery_address = "24 Sampaguita St., Antipolo City"
        quotation.valid_until = date.today() + timedelta(days=7)
        quotation_item = QuotationItem(
            quotation_id=quotation.quotation_id,
            product_id=product.product_id,
            product_name=product.product_name,
            specification=product.specification,
            quantity=50,
            unit="bag",
            unit_price=Decimal("265.00"),
            line_total=Decimal("13250.00"),
        )
        db.session.add(quotation_item)
        foreign_quote = _create_quotation(
            other_owner.id,
            "PRIVATE-PREPARE",
            "Private customer",
            "to_review",
        )
        owner_id = owner.id
        quotation_id = quotation.quotation_id
        foreign_id = foreign_quote.quotation_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get(f"/owner/quotations/{quotation_id}/prepare")

    assert response.status_code == 200
    assert b"Prepare quotation" in response.data
    assert b"Quotation details" in response.data
    assert b"Materials" in response.data
    assert b"Quotation summary" in response.data
    assert b"Santos Residence - Phase 1" in response.data
    assert b"Portland cement" in response.data
    assert (
        b'data-image="https://images.example.test/quotation-prepare-cement.png"'
        in response.data
    )
    assert b'data-material-price' in response.data
    assert client.get(f"/owner/quotations/{foreign_id}/prepare").status_code == 404


def test_new_quotation_lists_customers_with_existing_owner_quotations(app, client):
    with app.app_context():
        owner = _create_owner("quotation-new-owner@example.com")
        customer = _create_customer("quotation-new-customer@example.com")
        quotation = _create_quotation(owner.id, "Q-NEW-CUSTOMER", "Mia Ramos", "sent")
        quotation.customer_id = customer.id
        owner_id = owner.id
        customer_id = customer.id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get("/owner/quotations/new")

    assert response.status_code == 200
    assert f'value="{customer_id}"'.encode() in response.data
    assert b"Mia Ramos" in response.data


def test_draft_quotation_uses_edit_labels_and_update_action(app, client):
    with app.app_context():
        owner = _create_owner("quotation-edit-owner@example.com")
        quotation = _create_quotation(owner.id, "Q-EDIT-1", "Mia Ramos", "draft")
        owner_id = owner.id
        quotation_id = quotation.quotation_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get(f"/owner/quotations/{quotation_id}/prepare")

    assert response.status_code == 200
    assert b"<h1>Edit quotation</h1>" in response.data
    assert b"Draft - Not sent" in response.data
    assert b"Update this draft before sending." in response.data
    assert b"Update &amp; Send" in response.data
    assert b"Send Quotation</button>" not in response.data


def test_view_quotation_is_owner_scoped_and_shows_saved_details(app, client):
    with app.app_context():
        owner = _create_owner("quotation-view-owner@example.com")
        other_owner = _create_owner("quotation-view-other@example.com")
        product = _create_material(owner.id)
        product.image_url = "https://images.example.test/quotation-cement.png"
        quotation = _create_quotation(
            owner.id,
            "QTN-2026-0148",
            "Mia Ramos",
            "sent",
        )
        quotation.customer_id = _create_customer("quotation-view-customer@example.com").id
        quotation.contact_number = "0917 842 3106"
        quotation.email_address = "mia.ramos@gmail.com"
        quotation.project_name = "Santos Residence - Phase 1"
        quotation.fulfillment_method = "delivery"
        quotation.delivery_address = "24 Sampaguita Street, Antipolo City, Rizal 1870"
        quotation.valid_until = date.today() + timedelta(days=7)
        quotation.message_to_customer = "Please confirm quantities and your preferred delivery schedule."
        quotation.prepared_by_id = owner.id
        quotation.subtotal = Decimal("13250.00")
        quotation.delivery_fee = Decimal("750.00")
        quotation.discount = Decimal("400.00")
        quotation.quotation_total = Decimal("13600.00")
        db.session.add(
            QuotationItem(
                quotation=quotation,
                product=product,
                product_name=product.product_name,
                specification=product.specification,
                quantity=50,
                unit="bag",
                unit_price=Decimal("265.00"),
                line_total=Decimal("13250.00"),
            )
        )
        db.session.add(
            StoreDetails(
                owner_id=owner.id,
                store_name="Control Hardware",
                business_type="Hardware retailer",
                street_address="82 Ortigas Avenue Extension",
                barangay="Rosario",
                city_municipality="Pasig City",
                province="Metro Manila",
                postal_code="1609",
                phone_number="0918 265 7094",
                email_address="sales@controlhardware.ph",
            )
        )
        foreign_quotation = _create_quotation(
            other_owner.id,
            "PRIVATE-VIEW",
            "Private customer",
            "sent",
        )
        owner_id = owner.id
        quotation_id = quotation.quotation_id
        foreign_id = foreign_quotation.quotation_id
        db.session.commit()

    _login_as(client, owner_id)
    response = client.get(f"/owner/quotations/{quotation_id}/view")

    assert response.status_code == 200
    assert b"Control Hardware" in response.data
    assert b"82 Ortigas Avenue Extension" in response.data
    assert b"sales@controlhardware.ph" in response.data
    assert b"QTN-2026-0148" in response.data
    assert b"Mia Ramos" in response.data
    assert b"Santos Residence - Phase 1" in response.data
    assert b"Portland cement" in response.data
    assert b"https://images.example.test/quotation-cement.png" in response.data
    assert b"Sent" in response.data
    assert b"ownerQuotationPrepareForm" not in response.data
    assert b'class="owner-nav-item is-active"' in response.data
    assert client.get(f"/owner/quotations/{foreign_id}/view").status_code == 404


def test_new_quotation_creates_database_draft_with_materials(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("quotation-new-owner@example.com")
        product = _create_material(owner.id)
        owner_id = owner.id
        product_id = product.product_id
        db.session.commit()

    _login_as(client, owner_id)
    page_response = client.get("/owner/quotations/new")
    assert page_response.status_code == 200
    assert b"<h1>New quotation</h1>" in page_response.data
    assert b'action="/owner/quotations/new"' in page_response.data

    response = client.post(
        "/owner/quotations/new",
        data={
            "csrf_token": csrf_token_for(client),
            "action": "save_draft",
            "customer_id": "",
            "customer_name": "Mia Ramos",
            "project_name": "Santos Residence",
            "contact_number": "09171234567",
            "email_address": "mia@example.com",
            "fulfillment_method": "pickup",
            "valid_until": (date.today() + timedelta(days=7)).isoformat(),
            "delivery_address": "",
            "message_to_customer": "",
            "delivery_fee": "0.00",
            "discount": "0.00",
            "item_id[]": [""],
            "product_id[]": [str(product_id)],
            "quantity[]": ["2"],
            "unit[]": ["bag"],
            "unit_price[]": ["250.00"],
        },
    )

    assert response.status_code == 302
    with app.app_context():
        quotation = db.session.scalar(
            db.select(Quotation).where(
                Quotation.owner_id == owner_id,
                Quotation.customer_name == "Mia Ramos",
            )
        )
        assert quotation is not None
        assert quotation.quotation_number.startswith(f"Q-{owner_id}-")
        assert quotation.status == "draft"
        assert quotation.subtotal == Decimal("500.00")
        assert quotation.quotation_total == Decimal("500.00")
        item = db.session.scalar(
            db.select(QuotationItem).where(
                QuotationItem.quotation_id == quotation.quotation_id
            )
        )
        assert item.product_id == product_id
        assert item.quantity == 2
        assert item.line_total == Decimal("500.00")


def test_prepare_quotation_save_draft_updates_items_and_totals(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("quotation-save-owner@example.com")
        product = _create_material(owner.id)
        quotation = _create_quotation(owner.id, "Q-402", "Mia Ramos", "to_review")
        db.session.commit()
        owner_id = owner.id
        quotation_id = quotation.quotation_id
        product_id = product.product_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        f"/owner/quotations/{quotation_id}/prepare",
        data={
            "csrf_token": token,
            "action": "save_draft",
            "customer_id": "",
            "customer_name": "Mia Ramos",
            "project_name": "Santos Residence",
            "contact_number": "09171234567",
            "email_address": "mia@example.com",
            "fulfillment_method": "delivery",
            "valid_until": (date.today() + timedelta(days=7)).isoformat(),
            "delivery_address": "24 Sampaguita St.",
            "message_to_customer": "Delivery schedule to follow.",
            "delivery_fee": "750.00",
            "discount": "400.00",
            "item_id[]": [""],
            "product_id[]": [str(product_id)],
            "quantity[]": ["50"],
            "unit[]": ["bag"],
            "unit_price[]": ["265.00"],
        },
    )

    assert response.status_code == 302
    with app.app_context():
        quotation = db.session.get(Quotation, quotation_id)
        item = db.session.scalar(
            db.select(QuotationItem).where(
                QuotationItem.quotation_id == quotation_id
            )
        )
        assert quotation.status == "draft"
        assert quotation.subtotal == Decimal("13250.00")
        assert quotation.delivery_fee == Decimal("750.00")
        assert quotation.discount == Decimal("400.00")
        assert quotation.quotation_total == Decimal("13600.00")
        assert quotation.project_name == "Santos Residence"
        assert item.product_id == product_id
        assert item.quantity == 50
        assert item.line_total == Decimal("13250.00")


def test_prepare_quotation_send_rejects_products_owned_by_another_store(
    app,
    client,
    csrf_token_for,
):
    with app.app_context():
        owner = _create_owner("quotation-send-owner@example.com")
        other_owner = _create_owner("quotation-send-other@example.com")
        product = _create_material(other_owner.id)
        quotation = _create_quotation(owner.id, "Q-403", "Mia Ramos", "to_review")
        db.session.commit()
        owner_id = owner.id
        quotation_id = quotation.quotation_id
        product_id = product.product_id

    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        f"/owner/quotations/{quotation_id}/prepare",
        data={
            "csrf_token": token,
            "action": "send",
            "customer_id": "",
            "customer_name": "Mia Ramos",
            "project_name": "Santos Residence",
            "contact_number": "09171234567",
            "email_address": "",
            "fulfillment_method": "pickup",
            "valid_until": (date.today() + timedelta(days=7)).isoformat(),
            "delivery_address": "",
            "message_to_customer": "",
            "delivery_fee": "0.00",
            "discount": "0.00",
            "item_id[]": [""],
            "product_id[]": [str(product_id)],
            "quantity[]": ["1"],
            "unit[]": ["bag"],
            "unit_price[]": ["250.00"],
        },
    )

    assert response.status_code == 400
    assert b"Choose an active product from your store." in response.data
    with app.app_context():
        quotation = db.session.get(Quotation, quotation_id)
        assert quotation.status == "to_review"


def test_prepare_quotation_emails_customer_and_marks_quote_sent(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_owner("quotation-email-owner@example.com")
        product = _create_material(owner.id)
        quotation = _create_quotation(owner.id, "Q-404", "Mia Ramos", "to_review")
        owner_id = owner.id
        quotation_id = quotation.quotation_id
        product_id = product.product_id
        db.session.commit()

    sent_emails = []

    def fake_send_email(recipient, subject, text_body, html_body):
        sent_emails.append((recipient, subject, text_body, html_body))
        return True

    monkeypatch.setattr(owner_routes, "send_platform_email", fake_send_email)
    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        f"/owner/quotations/{quotation_id}/prepare",
        data={
            "csrf_token": token,
            "action": "send",
            "customer_id": "",
            "customer_name": "Mia Ramos",
            "project_name": "Santos Residence",
            "contact_number": "09171234567",
            "email_address": "mia@example.com",
            "fulfillment_method": "pickup",
            "valid_until": (date.today() + timedelta(days=7)).isoformat(),
            "delivery_address": "",
            "message_to_customer": "Thank you for your request.",
            "delivery_fee": "0.00",
            "discount": "0.00",
            "item_id[]": [""],
            "product_id[]": [str(product_id)],
            "quantity[]": ["2"],
            "unit[]": ["bag"],
            "unit_price[]": ["265.00"],
        },
    )

    assert response.status_code == 302
    assert len(sent_emails) == 1
    recipient, subject, text_body, html_body = sent_emails[0]
    assert recipient == "mia@example.com"
    assert "Q-404" in subject
    assert "Santos Residence" in text_body
    assert "Portland cement" in html_body
    with app.app_context():
        quotation = db.session.get(Quotation, quotation_id)
        assert quotation.status == "sent"
        assert quotation.quotation_total == Decimal("530.00")


def test_prepare_quotation_keeps_draft_when_email_delivery_fails(
    app,
    client,
    csrf_token_for,
    monkeypatch,
):
    with app.app_context():
        owner = _create_owner("quotation-email-failure@example.com")
        product = _create_material(owner.id)
        quotation = _create_quotation(owner.id, "Q-405", "Mia Ramos", "to_review")
        owner_id = owner.id
        quotation_id = quotation.quotation_id
        product_id = product.product_id
        db.session.commit()

    monkeypatch.setattr(owner_routes, "send_platform_email", lambda *args: False)
    token = csrf_token_for(client)
    _login_as(client, owner_id)
    response = client.post(
        f"/owner/quotations/{quotation_id}/prepare",
        data={
            "csrf_token": token,
            "action": "send",
            "customer_id": "",
            "customer_name": "Mia Ramos",
            "project_name": "Santos Residence",
            "contact_number": "09171234567",
            "email_address": "mia@example.com",
            "fulfillment_method": "pickup",
            "valid_until": (date.today() + timedelta(days=7)).isoformat(),
            "delivery_address": "",
            "message_to_customer": "",
            "delivery_fee": "0.00",
            "discount": "0.00",
            "item_id[]": [""],
            "product_id[]": [str(product_id)],
            "quantity[]": ["1"],
            "unit[]": ["bag"],
            "unit_price[]": ["250.00"],
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert b"Quotation saved as a draft, but the email could not be sent." in response.data
    with app.app_context():
        quotation = db.session.get(Quotation, quotation_id)
        assert quotation.status == "draft"
