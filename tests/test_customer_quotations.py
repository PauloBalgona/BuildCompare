import hashlib
import hmac
import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from time import time

from sqlalchemy.dialects import postgresql

from app.extensions import db
from app.models.catalog import StockMovement
from app.models.comparison import CustomerComparisonItem, CustomerComparisonList
from app.models.customer_cart import CustomerCart, CustomerCartItem
from app.models.delivery import Delivery
from app.models.orders import Order, OrderItem
from app.models.payments import Payment
from app.models.product import Product
from app.models.quotations import Quotation, QuotationItem
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.routes.main import _customer_cart_statement


def test_locked_customer_cart_query_only_locks_cart_row_in_postgresql():
    statement = _customer_cart_statement(1, 2, for_update=True)

    sql = str(statement.compile(dialect=postgresql.dialect()))

    assert "LEFT OUTER JOIN users" in sql
    assert sql.endswith("FOR UPDATE OF customer_carts")


def _create_user(email, role, *, store_name=None):
    user = User(
        first_name="Quote",
        last_name="Customer" if role == UserRole.CUSTOMER.value else "Store",
        email=email,
        role=role,
        account_status=AccountStatus.APPROVED.value,
        store_name=store_name,
        is_active=True,
    )
    user.set_password("Password123!")
    db.session.add(user)
    db.session.flush()
    return user


def _create_quote(customer_id, owner_id, product, number, status="sent"):
    quotation = Quotation(
        owner_id=owner_id,
        customer_id=customer_id,
        quotation_number=number,
        customer_name="Quote Customer",
        email_address="quote-customer@example.com",
        project_name="Home renovation",
        fulfillment_method="delivery",
        delivery_address="1 Main Street",
        valid_until=date.today() + timedelta(days=7),
        subtotal=Decimal("200.00"),
        delivery_fee=Decimal("25.00"),
        discount=Decimal("5.00"),
        quotation_total=Decimal("220.00"),
        status=status,
    )
    quotation.items.append(
        QuotationItem(
            product=product,
            product_name=product.product_name,
            specification=product.specification,
            quantity=2,
            unit="bags",
            unit_price=Decimal("100.00"),
            line_total=Decimal("200.00"),
        )
    )
    db.session.add(quotation)
    db.session.flush()
    return quotation


def _create_product(owner_id):
    product = Product(
        owner_id=owner_id,
        sku="QUOTE-CART-001",
        product_name="Portland cement",
        specification="40 kg · Type 1",
        retail_price=Decimal("100.00"),
        stock_quantity=20,
        low_stock_threshold=2,
        product_status="active",
    )
    db.session.add(product)
    db.session.flush()
    return product


def _login(client, user_id):
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
        session["_auth_version"] = 0


def _csrf_token(response):
    match = re.search(
        rb'name="csrf_token"[^>]*value="([^"]+)"',
        response.data,
    )
    assert match is not None
    return match.group(1).decode()


def test_customer_sidebar_marks_browse_and_learn_as_coming_soon(app, client):
    with app.app_context():
        customer = _create_user(
            "customer-browse-learn-soon@example.com",
            UserRole.CUSTOMER.value,
        )
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)
    response = client.get("/customer/orders")

    assert response.status_code == 200
    assert b'aria-disabled="true" title="Browse and learn is coming soon"' in response.data
    assert (
        b'<i class="bi bi-book" aria-hidden="true"></i>'
        b"<span>Browse &amp; learn</span><small>Soon</small>"
    ) in response.data


def test_customer_quotation_page_shows_connected_quote_details(app, client):
    with app.app_context():
        customer = _create_user(
            "customer-quotation-page@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-quotation-store@example.com",
            UserRole.OWNER.value,
            store_name="Commonwealth Hardware",
        )
        product = _create_product(owner.id)
        quotation = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-2026-014",
        )
        quotation_id = quotation.quotation_id
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)
    response = client.get(f"/customer/quotations?quotation_id={quotation_id}")

    assert response.status_code == 200
    assert b"Quotation requests" in response.data
    assert b"Commonwealth Hardware" in response.data
    assert b"QT-2026-014" in response.data
    assert b"Portland cement" in response.data
    assert b"Accept &amp; add to cart" in response.data
    assert b"Cancel quotation" in response.data


def test_request_quotation_button_starts_flow_from_quotations(app, client):
    with app.app_context():
        customer = _create_user(
            "customer-quotation-start@example.com",
            UserRole.CUSTOMER.value,
        )
        customer_id = customer.id
        comparison_list = CustomerComparisonList(
            customer_id=customer_id,
            project_name="Kitchen renovation",
        )
        comparison_list.items.append(
            CustomerComparisonItem(
                product_name="Portland cement",
                specification="40 kg",
                unit="bags",
                quantity=4,
            )
        )
        db.session.add(comparison_list)
        db.session.commit()
        list_id = comparison_list.list_id

    _login(client, customer_id)
    quotations_page = client.get("/customer/quotations")
    assert b'href="/customer/quotations/request"' in quotations_page.data

    start_response = client.get("/customer/quotations/request")
    assert start_response.status_code == 302
    assert start_response.headers["Location"].endswith(
        f"/customer/quotations/request/{list_id}"
    )
    request_page = client.get(start_response.headers["Location"])
    assert request_page.status_code == 200
    assert b"Request quotation" in request_page.data
    assert b"Kitchen renovation" in request_page.data


def test_request_quotation_start_guides_customer_without_material_lists(
    app,
    client,
):
    with app.app_context():
        customer = _create_user(
            "customer-quotation-start-empty@example.com",
            UserRole.CUSTOMER.value,
        )
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)
    response = client.get("/customer/quotations/request")

    assert response.status_code == 200
    assert b"Start a quotation request" in response.data
    assert b'name="project_name"' in response.data
    assert b"Your next steps" in response.data
    assert b'href="/compare-prices/lists/new"' not in response.data

    invalid_response = client.post(
        "/customer/quotations/request",
        data={
            "csrf_token": _csrf_token(response),
            "project_name": " ",
        },
    )
    assert invalid_response.status_code == 400
    assert b"Enter a project name of 1 to 150 characters." in invalid_response.data

    created_response = client.post(
        "/customer/quotations/request",
        data={
            "csrf_token": _csrf_token(response),
            "project_name": "Bathroom renovation",
        },
    )
    assert created_response.status_code == 302
    assert created_response.headers["Location"].startswith(
        "/materials?comparison_list_id="
    )
    assert "&flow=quotation" in created_response.headers["Location"]

    materials_page = client.get(created_response.headers["Location"])
    assert materials_page.status_code == 200
    assert b"Add materials" in materials_page.data
    assert b"Bathroom renovation" in materials_page.data
    assert b'href="/compare-prices/lists/' not in materials_page.data

    with app.app_context():
        comparison_list = db.session.scalar(
            db.select(CustomerComparisonList).where(
                CustomerComparisonList.customer_id == customer_id,
                CustomerComparisonList.project_name == "Bathroom renovation",
            )
        )
        assert comparison_list is not None
        assert comparison_list.items == []


def test_customer_quotation_history_is_paginated_five_requests_per_page(app, client):
    with app.app_context():
        customer = _create_user(
            "customer-quotation-pagination@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-quotation-pagination-store@example.com",
            UserRole.OWNER.value,
            store_name="Pagination Hardware",
        )
        product = _create_product(owner.id)
        for number in range(1, 12):
            _create_quote(
                customer.id,
                owner.id,
                product,
                f"QT-PAGE-{number:02}",
            )
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)
    first_page = client.get("/customer/quotations")
    second_page = client.get("/customer/quotations?page=2")
    third_page = client.get("/customer/quotations?page=3")

    assert first_page.status_code == 200
    assert b"Page 1 of 3" in first_page.data
    assert b"QT-PAGE-11" in first_page.data
    assert b"QT-PAGE-01" not in first_page.data
    assert second_page.status_code == 200
    assert b"Page 2 of 3" in second_page.data
    assert b"QT-PAGE-06" in second_page.data
    assert b"QT-PAGE-01" not in second_page.data
    assert third_page.status_code == 200
    assert b"Page 3 of 3" in third_page.data
    assert b"QT-PAGE-01" in third_page.data


def test_accepting_sent_quotation_copies_items_to_store_cart(app, client):
    with app.app_context():
        customer = _create_user(
            "customer-quotation-accept@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-quotation-accept-store@example.com",
            UserRole.OWNER.value,
            store_name="BuildRight Supply",
        )
        product = _create_product(owner.id)
        quotation = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-ACCEPT-01",
        )
        quotation_id = quotation.quotation_id
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)
    quote_page = client.get(f"/customer/quotations?quotation_id={quotation_id}")
    response = client.post(
        f"/customer/quotations/{quotation_id}/accept",
        data={"csrf_token": _csrf_token(quote_page)},
    )

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/customer/cart")
    with app.app_context():
        quotation = db.session.get(Quotation, quotation_id)
        cart = db.session.scalar(
            db.select(CustomerCart).where(
                CustomerCart.customer_id == customer_id,
                CustomerCart.owner_id == quotation.owner_id,
                CustomerCart.status == "active",
            )
        )
        assert quotation.status == "accepted"
        assert cart is not None
        assert len(cart.items) == 1
        assert cart.items[0].product_name == "Portland cement"
        assert cart.items[0].quantity == 2
        assert cart.items[0].line_total == Decimal("200.00")
        cart_id = cart.cart_id
        cart_item_id = cart.items[0].cart_item_id

    cart_page = client.get("/customer/cart")
    assert cart_page.status_code == 200
    assert b"BuildRight Supply" in cart_page.data
    assert b"QT-ACCEPT-01" in cart_page.data
    assert "₱220.00".encode() in cart_page.data
    assert b"Cart (1)" in cart_page.data
    assert b"Continue to delivery" in cart_page.data
    assert b"Checkout is not available yet" not in cart_page.data

    quantity_response = client.post(
        f"/customer/cart/{cart_id}/items/{cart_item_id}/quantity",
        data={"csrf_token": _csrf_token(cart_page), "change": "1"},
    )
    assert quantity_response.status_code == 302
    with app.app_context():
        cart_item = db.session.get(CustomerCartItem, cart_item_id)
        assert cart_item.quantity == 3
        assert cart_item.line_total == Decimal("300.00")

    repeated = client.post(
        f"/customer/quotations/{quotation_id}/accept",
        data={"csrf_token": _csrf_token(cart_page)},
    )
    assert repeated.status_code == 302
    with app.app_context():
        assert db.session.scalar(
            db.select(db.func.count(CustomerCartItem.cart_item_id))
        ) == 1

    remove_response = client.post(
        f"/customer/cart/{cart.cart_id}/quotations/{quotation_id}/remove",
        data={"csrf_token": _csrf_token(cart_page)},
    )
    assert remove_response.status_code == 302
    with app.app_context():
        assert db.session.scalar(db.select(CustomerCart)) is None


def test_customer_cart_quantity_updates_allow_rapid_adjustment(app, client):
    with app.app_context():
        customer = _create_user(
            "customer-rapid-cart@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-rapid-cart-store@example.com",
            UserRole.OWNER.value,
            store_name="BuildRight Supply",
        )
        product = _create_product(owner.id)
        product.stock_quantity = 200
        quotation = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-RAPID-CART-01",
        )
        customer_id = customer.id
        quotation_id = quotation.quotation_id
        db.session.commit()

    _login(client, customer_id)
    quotation_page = client.get(
        f"/customer/quotations?quotation_id={quotation_id}"
    )
    accept_response = client.post(
        f"/customer/quotations/{quotation_id}/accept",
        data={"csrf_token": _csrf_token(quotation_page)},
    )
    assert accept_response.status_code == 302

    with app.app_context():
        cart = db.session.scalar(
            db.select(CustomerCart).where(
                CustomerCart.customer_id == customer_id,
                CustomerCart.status == "active",
            )
        )
        cart_id = cart.cart_id
        cart_item_id = cart.items[0].cart_item_id

    app.config["RATELIMIT_ENABLED"] = True
    cart_page = client.get("/customer/cart")
    csrf_token = _csrf_token(cart_page)
    for _ in range(31):
        response = client.post(
            f"/customer/cart/{cart_id}/items/{cart_item_id}/quantity",
            data={"csrf_token": csrf_token, "change": "1"},
        )
        assert response.status_code == 302

    with app.app_context():
        cart_item = db.session.get(CustomerCartItem, cart_item_id)
        assert cart_item.quantity == 33


def test_customer_delivery_checkout_places_order_and_restores_stock_on_cancel(
    app,
    client,
):
    with app.app_context():
        app.config.update(
            PAYMONGO_MODE="test",
            PAYMONGO_SECRET_KEY="",
            PAYMONGO_PUBLIC_KEY="",
            PAYMONGO_TEST_WEBHOOK_SECRET="",
            PAYMONGO_RETURN_BASE_URL="",
        )
        customer = _create_user(
            "customer-checkout@example.com",
            UserRole.CUSTOMER.value,
        )
        customer.phone = "09171234567"
        owner = _create_user(
            "customer-checkout-store@example.com",
            UserRole.OWNER.value,
            store_name="Checkout Hardware",
        )
        owner.store_location = "12 Market Road, San Fernando"
        product = _create_product(owner.id)
        quotation = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-CHECKOUT-01",
        )
        quotation_id = quotation.quotation_id
        product_id = product.product_id
        customer_id = customer.id
        owner_id = owner.id
        db.session.commit()

    _login(client, customer_id)
    quotation_page = client.get(
        f"/customer/quotations?quotation_id={quotation_id}"
    )
    accept_response = client.post(
        f"/customer/quotations/{quotation_id}/accept",
        data={"csrf_token": _csrf_token(quotation_page)},
    )
    assert accept_response.status_code == 302
    with app.app_context():
        cart = db.session.scalar(
            db.select(CustomerCart).where(
                CustomerCart.customer_id == customer_id,
                CustomerCart.owner_id == owner_id,
                CustomerCart.status == "active",
            )
        )
        cart_id = cart.cart_id

    delivery_page = client.get(f"/customer/cart/{cart_id}/delivery")
    assert delivery_page.status_code == 200
    assert b"Delivery and pickup" in delivery_page.data
    assert b"Store delivery" in delivery_page.data
    assert b"In-store pickup" in delivery_page.data
    assert b"data-delivery-location-map" in delivery_page.data
    assert b"Use my location" in delivery_page.data
    assert b"/static/vendor/leaflet/leaflet.js?v=1.9.4" in delivery_page.data
    assert b"/static/js/common/openstreetmap_tiles.js" in delivery_page.data
    assert b"unpkg.com/leaflet" not in delivery_page.data
    delivery_form = {
        "csrf_token": _csrf_token(delivery_page),
        "fulfillment_method": "delivery",
        "recipient_name": "Checkout Customer",
        "contact_number": "09171234567",
        "delivery_address": "12 Example Street",
        "delivery_city_municipality": "San Fernando",
        "delivery_instructions": "Call on arrival",
        "delivery_date": (date.today() + timedelta(days=1)).isoformat(),
        "time_slot": "9:00 AM - 12:00 PM",
    }
    missing_pin_response = client.post(
        f"/customer/cart/{cart_id}/delivery",
        data=delivery_form,
    )
    assert missing_pin_response.status_code == 400
    assert b"Pin the exact delivery location on the map." in missing_pin_response.data
    unconfirmed_pin_response = client.post(
        f"/customer/cart/{cart_id}/delivery",
        data={
            **delivery_form,
            "delivery_latitude": "15.0289",
            "delivery_longitude": "120.6895",
        },
    )
    assert unconfirmed_pin_response.status_code == 400
    assert b"Confirm that the map pin marks the delivery drop-off." in (
        unconfirmed_pin_response.data
    )
    delivery_response = client.post(
        f"/customer/cart/{cart_id}/delivery",
        data={
            **delivery_form,
            "delivery_latitude": "15.0289",
            "delivery_longitude": "120.6895",
            "delivery_pin_confirmed": "yes",
        },
    )
    assert delivery_response.status_code == 302
    assert delivery_response.headers["Location"].endswith(
        f"/customer/cart/{cart_id}/payment"
    )

    payment_page = client.get(delivery_response.headers["Location"])
    assert payment_page.status_code == 200
    assert b"Cash on delivery" in payment_page.data
    assert b"Online payment is temporarily unavailable" in payment_page.data
    assert b"Complete payment securely through PayMongo" not in payment_page.data
    assert "₱220.00".encode() in payment_page.data
    order_response = client.post(
        delivery_response.headers["Location"],
        data={
            "csrf_token": _csrf_token(payment_page),
            "payment_method": "cod",
        },
    )
    assert order_response.status_code == 302
    assert "/customer/orders/BC-" in order_response.headers["Location"]

    with app.app_context():
        order = db.session.scalar(
            db.select(Order).where(Order.customer_id == customer_id)
        )
        assert order is not None
        order_id = order.order_id
        assert order.order_source == "online"
        assert order.order_status == "to_process"
        assert order.payment_method == "cod"
        assert order.customer_contact_number == "09171234567"
        assert order.amount == Decimal("220.00")
        assert len(order.items) == 1
        assert db.session.scalar(
            db.select(db.func.count(Payment.payment_id)).where(
                Payment.order_id == order_id,
                Payment.status == "awaiting_payment",
            )
        ) == 1
        delivery = db.session.scalar(
            db.select(Delivery).where(Delivery.order_id == order_id)
        )
        assert delivery is not None
        assert delivery.delivery_fee == Decimal("25.00")
        assert delivery.delivery_latitude == 15.0289
        assert delivery.delivery_longitude == 120.6895
        assert delivery.delivery_instructions == "Call on arrival"
        assert db.session.get(Product, product_id).stock_quantity == 18
        assert db.session.get(CustomerCart, cart_id).status == "submitted"

    orders_page = client.get("/customer/orders")
    deliveries_page = client.get("/customer/deliveries")
    payments_page = client.get("/customer/payments")
    assert orders_page.status_code == 200
    assert b"commerce-tabs" in orders_page.data
    assert b"commerce-record-row" in orders_page.data
    assert b"Order summary" in orders_page.data
    assert deliveries_page.status_code == 200
    assert b"commerce-record-row" in deliveries_page.data
    assert b"FULFILLMENT SUMMARY" in deliveries_page.data
    assert payments_page.status_code == 200
    assert b"commerce-record-row" in payments_page.data
    assert b"PAYMENT SUMMARY" in payments_page.data
    assert client.get(order_response.headers["Location"]).status_code == 200

    duplicate_order = client.post(
        f"/customer/cart/{cart_id}/payment",
        data={
            "csrf_token": _csrf_token(payment_page),
            "payment_method": "cod",
        },
    )
    assert duplicate_order.status_code == 404

    _login(client, owner_id)
    owner_order_page = client.get(f"/owner/orders/{order_id}/view")
    assert owner_order_page.status_code == 200
    cancel_response = client.post(
        f"/owner/orders/{order_id}/view",
        data={
            "csrf_token": _csrf_token(owner_order_page),
            "action": "cancel",
        },
    )
    assert cancel_response.status_code == 302
    with app.app_context():
        assert db.session.get(Product, product_id).stock_quantity == 20
        assert db.session.scalar(
            db.select(db.func.count(StockMovement.movement_id)).where(
                StockMovement.product_id == product_id,
                StockMovement.movement_reason == "Cancelled online order",
                StockMovement.reference_notes == order_id,
            )
        ) == 1


def test_customer_order_delivery_and_payment_history_are_paginated_five_per_page(
    app,
    client,
):
    with app.app_context():
        customer = _create_user(
            "customer-commerce-pages@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-commerce-pages-store@example.com",
            UserRole.OWNER.value,
            store_name="Commerce Page Hardware",
        )
        for index in range(1, 7):
            order_id = f"BC-PAGE-{index:04d}"
            created_at = datetime(2026, 1, index, tzinfo=UTC)
            order = Order(
                order_id=order_id,
                owner_id=owner.id,
                customer_id=customer.id,
                customer_name="Commerce Customer",
                amount=Decimal("100.00"),
                payment_method="cash",
                payment_status="paid",
                fulfillment_method="pickup",
                order_status="delivered",
                created_at=created_at,
            )
            order.items.append(
                OrderItem(
                    product_name=f"Material {index}",
                    quantity=1,
                    unit="pcs",
                    unit_price=Decimal("100.00"),
                    line_total=Decimal("100.00"),
                )
            )
            db.session.add(order)
            db.session.add(
                Payment(
                    owner_id=owner.id,
                    reference_code=f"PAY-PAGE-{index:04d}",
                    order_id=order_id,
                    customer_id=customer.id,
                    customer_name="Commerce Customer",
                    collection_method="cash",
                    amount=Decimal("100.00"),
                    status="paid",
                    created_at=created_at,
                )
            )
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)

    for endpoint in ("orders", "deliveries", "payments"):
        first_page = client.get(f"/customer/{endpoint}")
        second_page = client.get(f"/customer/{endpoint}?page=2")
        out_of_range_page = client.get(f"/customer/{endpoint}?page=99")
        assert first_page.status_code == 200
        assert first_page.data.count(b"data-commerce-record=") == 5
        assert b"Page 1 of 2" in first_page.data
        assert second_page.status_code == 200
        assert second_page.data.count(b"data-commerce-record=") == 1
        assert b"Page 2 of 2" in second_page.data
        assert out_of_range_page.status_code == 200
        assert out_of_range_page.data.count(b"data-commerce-record=") == 1

    selected_order = client.get(
        "/customer/orders?page=1&order_id=BC-PAGE-0005"
    )
    selected_payment = client.get("/customer/payments?page=1&payment_id=5")
    assert b"BC-PAGE-0005" in selected_order.data
    assert b"Material 5" in selected_order.data
    assert b"PAY-PAGE-0005" in selected_payment.data
    assert b"Material 5" in selected_payment.data


def test_customer_pickup_checkout_uses_pay_at_store_without_delivery_record(
    app,
    client,
):
    with app.app_context():
        customer = _create_user(
            "customer-pickup-checkout@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-pickup-store@example.com",
            UserRole.OWNER.value,
            store_name="Pickup Hardware",
        )
        product = _create_product(owner.id)
        quotation = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-PICKUP-01",
        )
        quotation.fulfillment_method = "pickup"
        quotation_id = quotation.quotation_id
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)
    quotation_page = client.get(
        f"/customer/quotations?quotation_id={quotation_id}"
    )
    client.post(
        f"/customer/quotations/{quotation_id}/accept",
        data={"csrf_token": _csrf_token(quotation_page)},
    )
    with app.app_context():
        cart = db.session.scalar(
            db.select(CustomerCart).where(
                CustomerCart.customer_id == customer_id,
                CustomerCart.status == "active",
            )
        )
        cart_id = cart.cart_id

    delivery_page = client.get(f"/customer/cart/{cart_id}/delivery")
    response = client.post(
        f"/customer/cart/{cart_id}/delivery",
        data={
            "csrf_token": _csrf_token(delivery_page),
            "fulfillment_method": "pickup",
            "recipient_name": "Pickup Customer",
            "contact_number": "09171234567",
        },
    )
    assert response.status_code == 302
    payment_page = client.get(response.headers["Location"])
    assert payment_page.status_code == 200
    assert b"Pay in store" in payment_page.data
    assert "₱195.00".encode() in payment_page.data
    order_response = client.post(
        response.headers["Location"],
        data={
            "csrf_token": _csrf_token(payment_page),
            "payment_method": "cash",
        },
    )
    assert order_response.status_code == 302
    with app.app_context():
        order = db.session.scalar(
            db.select(Order).where(Order.customer_id == customer_id)
        )
        assert order is not None
        assert order.fulfillment_method == "pickup"
        assert order.payment_method == "cash"
        assert order.customer_contact_number == "09171234567"
        assert order.amount == Decimal("195.00")
        assert db.session.scalar(
            db.select(db.func.count(Delivery.delivery_id)).where(
                Delivery.order_id == order.order_id
            )
        ) == 0
        payment = db.session.scalar(
            db.select(Payment).where(Payment.order_id == order.order_id)
        )
        assert payment.collection_method == "cash"


def test_customer_checkout_rechecks_stock_before_creating_an_order(app, client):
    with app.app_context():
        customer = _create_user(
            "customer-stock-check@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-stock-check-store@example.com",
            UserRole.OWNER.value,
            store_name="Stock Check Hardware",
        )
        product = _create_product(owner.id)
        quotation = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-STOCK-CHECK-01",
        )
        quotation_id = quotation.quotation_id
        product_id = product.product_id
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)
    quotation_page = client.get(
        f"/customer/quotations?quotation_id={quotation_id}"
    )
    client.post(
        f"/customer/quotations/{quotation_id}/accept",
        data={"csrf_token": _csrf_token(quotation_page)},
    )
    with app.app_context():
        cart = db.session.scalar(
            db.select(CustomerCart).where(
                CustomerCart.customer_id == customer_id,
                CustomerCart.status == "active",
            )
        )
        cart_id = cart.cart_id
        db.session.get(Product, product_id).stock_quantity = 1
        db.session.commit()

    delivery_page = client.get(f"/customer/cart/{cart_id}/delivery")
    response = client.post(
        f"/customer/cart/{cart_id}/delivery",
        data={
            "csrf_token": _csrf_token(delivery_page),
            "fulfillment_method": "pickup",
            "recipient_name": "Stock Check Customer",
            "contact_number": "09171234567",
        },
    )
    payment_page = client.get(response.headers["Location"])
    order_response = client.post(
        response.headers["Location"],
        data={
            "csrf_token": _csrf_token(payment_page),
            "payment_method": "cash",
        },
    )
    assert order_response.status_code == 302
    assert order_response.headers["Location"].endswith("/customer/cart")
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count(Order.order_id))) == 0
        assert db.session.get(Product, product_id).stock_quantity == 1
        cart = db.session.get(CustomerCart, cart_id)
        assert cart.status == "active"
        assert len(cart.items) == 1


def test_custom_paymongo_checkout_recovers_paid_order_without_webhook(
    app,
    client,
    monkeypatch,
):
    sent_emails = []
    monkeypatch.setattr(
        "app.services.order_workflow.send_platform_email",
        lambda recipient, subject, text, html: sent_emails.append(
            (recipient, subject, text, html)
        )
        or True,
    )

    with app.app_context():
        app.config.update(
            PAYMONGO_MODE="test",
            PAYMONGO_SECRET_KEY="sk_test_checkout",
            PAYMONGO_PUBLIC_KEY="pk_test_checkout",
            PAYMONGO_TEST_WEBHOOK_SECRET="whsec_test_checkout",
            PAYMONGO_PAYMENT_METHOD_TYPES="card,gcash,paymaya,qrph",
            PAYMONGO_RETURN_BASE_URL="https://buildcompare.example",
        )
        customer = _create_user(
            "customer-paymongo@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-paymongo-store@example.com",
            UserRole.OWNER.value,
            store_name="PayMongo Hardware",
        )
        db.session.add(
            StoreDetails(
                owner_id=owner.id,
                store_name="PayMongo Hardware",
                street_address="1 Main Street",
                city_municipality="Quezon City",
                province="Metro Manila",
                phone_number="09171234567",
                email_address=owner.email,
            )
        )
        product = _create_product(owner.id)
        quotation = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-PAYMONGO-01",
        )
        quotation_id = quotation.quotation_id
        customer_id = customer.id
        product_id = product.product_id
        db.session.commit()

    def create_intent(secret_key, **kwargs):
        assert secret_key == "sk_test_checkout"
        assert kwargs["cart_id"] == cart_id
        assert kwargs["amount"] == Decimal("195.00")
        assert kwargs["payment_method_types"] == (
            "card",
            "gcash",
            "paymaya",
            "qrph",
        )
        return {
            "id": "pi_test_checkout_123",
            "client_key": "pi_test_checkout_123_secret_test",
            "livemode": False,
        }

    intent_status = {
        "status": "awaiting_payment_method",
        "amount": 19500,
        "currency": "PHP",
    }

    def retrieve_intent(secret_key, intent_id, **kwargs):
        assert secret_key == "sk_test_checkout"
        assert intent_id == "pi_test_checkout_123"
        return {
            "id": intent_id,
            "status": intent_status["status"],
            "livemode": False,
            "amount": intent_status["amount"],
            "currency": intent_status["currency"],
            "payments": intent_status.get("payments", []),
        }

    from app.routes import main as customer_routes

    monkeypatch.setattr(
        customer_routes,
        "create_payment_intent",
        create_intent,
    )
    monkeypatch.setattr(
        customer_routes,
        "retrieve_payment_intent",
        retrieve_intent,
    )
    _login(client, customer_id)
    quotation_page = client.get(
        f"/customer/quotations?quotation_id={quotation_id}"
    )
    client.post(
        f"/customer/quotations/{quotation_id}/accept",
        data={"csrf_token": _csrf_token(quotation_page)},
    )
    with app.app_context():
        cart = db.session.scalar(
            db.select(CustomerCart).where(
                CustomerCart.customer_id == customer_id,
                CustomerCart.status == "active",
            )
        )
        cart_id = cart.cart_id

    delivery_page = client.get(f"/customer/cart/{cart_id}/delivery")
    delivery_response = client.post(
        f"/customer/cart/{cart_id}/delivery",
        data={
            "csrf_token": _csrf_token(delivery_page),
            "fulfillment_method": "pickup",
            "recipient_name": "PayMongo Customer",
            "contact_number": "09171234567",
        },
    )
    payment_page = client.get(delivery_response.headers["Location"])
    assert payment_page.status_code == 200
    assert b"Pay online" in payment_page.data
    assert b"PayMongo" in payment_page.data
    order_response = client.post(
        delivery_response.headers["Location"],
        data={
            "csrf_token": _csrf_token(payment_page),
            "payment_method": "paymongo",
        },
    )
    assert order_response.status_code == 302
    assert order_response.headers["Location"].endswith(
        f"/customer/cart/{cart_id}/paymongo"
    )

    custom_checkout = client.get(order_response.headers["Location"])
    assert custom_checkout.status_code == 200
    assert b"Choose how to pay" in custom_checkout.data
    assert b"Credit or debit card" in custom_checkout.data
    assert b"GCash" in custom_checkout.data
    assert b"Maya" in custom_checkout.data
    assert b"QR Ph" in custom_checkout.data
    assert b"BuildCompare never receives or stores your card number" in custom_checkout.data
    assert b"Your order is created only after payment is confirmed." in custom_checkout.data
    assert b"aria-label=\"Checkout progress\"" in custom_checkout.data
    assert b"checkout.paymongo.com" not in custom_checkout.data
    for field, invalid_value in (("amount", 19400), ("currency", "USD")):
        intent_status[field] = invalid_value
        assert client.get(order_response.headers["Location"]).status_code == 409
        intent_status[field] = 19500 if field == "amount" else "PHP"

    with app.app_context():
        payment = db.session.scalar(
            db.select(Payment).where(
                Payment.customer_cart_id == cart_id,
                Payment.order_id.is_(None),
            )
        )
        cart = db.session.get(CustomerCart, cart_id)
        assert db.session.scalar(
            db.select(db.func.count(Order.order_id)).where(
                Order.customer_id == customer_id
            )
        ) == 0
        assert cart.status == "active"
        assert len(cart.items) == 1
        assert db.session.get(Product, product_id).stock_quantity == 20
        assert payment.status == "awaiting_payment"
        assert payment.payment_intent_id == "pi_test_checkout_123"
        assert payment.provider_client_key == "pi_test_checkout_123_secret_test"
        assert payment.provider_livemode is False

    method_response = client.post(
        f"/customer/cart/{cart_id}/paymongo/method",
        data={
            "csrf_token": _csrf_token(custom_checkout),
            "payment_method_type": "gcash",
        },
    )
    assert method_response.status_code == 204
    with app.app_context():
        payment = db.session.scalar(
            db.select(Payment).where(
                Payment.customer_cart_id == cart_id,
                Payment.order_id.is_(None),
            )
        )
        assert payment.paymongo_method_type == "gcash"
    pending_status = client.get(
        f"/customer/cart/{cart_id}/paymongo/status"
    )
    assert pending_status.status_code == 200
    assert pending_status.json == {"status": "awaiting_payment"}

    _login(client, customer_id)
    return_response = client.get(
        f"/customer/cart/{cart_id}/paymongo/return?status=paid"
    )
    assert return_response.status_code == 302
    assert return_response.headers["Location"].startswith(
        f"/customer/cart/{cart_id}/paymongo?"
    )
    with app.app_context():
        assert db.session.scalar(
            db.select(db.func.count(Order.order_id)).where(
                Order.customer_id == customer_id
            )
        ) == 0

    intent_status["status"] = "succeeded"
    intent_status["payments"] = [
        {
            "id": "pay_test_checkout_123",
            "attributes": {
                "status": "paid",
                "livemode": False,
                "amount": 19500,
                "currency": "PHP",
                "source": {"type": "gcash"},
            },
        }
    ]
    payload = {
        "data": {
            "type": "payment.paid",
            "livemode": False,
            "data": {
                "id": "pay_test_checkout_123",
                "attributes": {
                    "livemode": False,
                    "payment_intent_id": "pi_test_checkout_123",
                    "amount": 19500,
                    "currency": "PHP",
                    "status": "paid",
                    "source": {"type": "gcash"},
                },
            },
        }
    }
    raw_body = json.dumps(payload, separators=(",", ":")).encode()
    timestamp = str(int(time()))
    signature = hmac.new(
        b"whsec_test_checkout",
        timestamp.encode() + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    headers = {
        "Paymongo-Signature": f"t={timestamp},te={signature},li=",
    }
    rejected = client.post(
        "/webhooks/paymongo/test",
        data=raw_body,
        headers={"Paymongo-Signature": f"t={timestamp},te=invalid,li="},
        content_type="application/json",
    )
    assert rejected.status_code == 400

    intent_status["payments"][0]["attributes"]["amount"] = 19400
    unverified_status = client.get(
        f"/customer/cart/{cart_id}/paymongo/status"
    )
    assert unverified_status.status_code == 503
    assert unverified_status.json["status"] == "awaiting_payment"
    intent_status["payments"][0]["attributes"]["amount"] = 19500

    reconciled_status = client.get(
        f"/customer/cart/{cart_id}/paymongo/status"
    )
    assert reconciled_status.status_code == 200
    assert reconciled_status.json == {"status": "paid"}
    with app.app_context():
        payment = db.session.scalar(
            db.select(Payment).where(Payment.customer_cart_id == cart_id)
        )
        order = db.session.get(Order, payment.order_id)
        assert order is not None
        assert payment.status == "paid"
        assert payment.provider_payment_id == "pay_test_checkout_123"
        assert payment.collection_method == "gcash"

    webhook_response = client.post(
        "/webhooks/paymongo/test",
        data=raw_body,
        headers=headers,
        content_type="application/json",
    )
    assert webhook_response.status_code == 200
    with app.app_context():
        payment = db.session.scalar(
            db.select(Payment).where(Payment.customer_cart_id == cart_id)
        )
        order = db.session.get(Order, payment.order_id)
        cart = db.session.get(CustomerCart, cart_id)
        assert order is not None
        assert order.order_id.startswith("BC-")
        assert order.payment_method == "paymongo"
        assert order.payment_status == "paid"
        assert cart.status == "submitted"
        assert len(cart.items) == 0
        assert db.session.get(Product, product_id).stock_quantity == 18
        assert payment.status == "paid"
        assert payment.provider_payment_id == "pay_test_checkout_123"
        assert payment.collection_method == "gcash"
        assert payment.checkout_snapshot is None
        assert order.receipt_email_status == "sent"
        assert order.receipt_sent_to == "customer-paymongo@example.com"
        receipt_messages = [
            message
            for message in sent_emails
            if message[1] == f"Payment receipt for order {order.order_id}"
        ]
        assert len(receipt_messages) == 1
        assert receipt_messages[0][0] == "customer-paymongo@example.com"
        assert any("update: Paid" in message[1] for message in sent_emails)
    paid_status = client.get(
        f"/customer/cart/{cart_id}/paymongo/status"
    )
    assert paid_status.status_code == 200
    assert paid_status.json == {"status": "paid"}

    repeated_webhook = client.post(
        "/webhooks/paymongo/test",
        data=raw_body,
        headers=headers,
        content_type="application/json",
    )
    assert repeated_webhook.status_code == 200


def test_customer_can_cancel_pending_quote_but_not_accepted_quote(app, client):
    with app.app_context():
        customer = _create_user(
            "customer-quotation-cancel@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-quotation-cancel-store@example.com",
            UserRole.OWNER.value,
            store_name="Northline Hardware",
        )
        product = _create_product(owner.id)
        pending = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-CANCEL-01",
            status="to_review",
        )
        accepted = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-CANCEL-02",
            status="accepted",
        )
        pending_id = pending.quotation_id
        accepted_id = accepted.quotation_id
        customer_id = customer.id
        db.session.commit()

    _login(client, customer_id)
    page = client.get("/customer/quotations")
    token = _csrf_token(page)
    cancel_pending = client.post(
        f"/customer/quotations/{pending_id}/cancel",
        data={"csrf_token": token},
    )
    cancel_accepted = client.post(
        f"/customer/quotations/{accepted_id}/cancel",
        data={"csrf_token": token},
    )

    assert cancel_pending.status_code == 302
    assert cancel_accepted.status_code == 302
    with app.app_context():
        assert db.session.get(Quotation, pending_id).status == "cancelled"
        assert db.session.get(Quotation, accepted_id).status == "accepted"


def test_customer_cannot_accept_another_customer_quote(app):
    customer_client = app.test_client()
    other_client = app.test_client()
    with app.app_context():
        customer = _create_user(
            "customer-quotation-owner@example.com",
            UserRole.CUSTOMER.value,
        )
        other_customer = _create_user(
            "customer-quotation-other@example.com",
            UserRole.CUSTOMER.value,
        )
        owner = _create_user(
            "customer-quotation-private-store@example.com",
            UserRole.OWNER.value,
            store_name="Private Hardware",
        )
        product = _create_product(owner.id)
        quotation = _create_quote(
            customer.id,
            owner.id,
            product,
            "QT-PRIVATE-01",
        )
        quotation_id = quotation.quotation_id
        customer_id = customer.id
        other_customer_id = other_customer.id
        db.session.commit()

    _login(customer_client, customer_id)
    _login(other_client, other_customer_id)
    own_page = customer_client.get("/customer/quotations")
    other_page = other_client.get("/customer/quotations")
    assert b"QT-PRIVATE-01" in own_page.data
    assert b"QT-PRIVATE-01" not in other_page.data
    response = other_client.post(
        f"/customer/quotations/{quotation_id}/accept",
        data={"csrf_token": _csrf_token(other_page)},
    )
    assert response.status_code == 404

    with app.app_context():
        assert db.session.get(Quotation, quotation_id).status == "sent"
        assert db.session.scalar(db.select(CustomerCart)) is None
