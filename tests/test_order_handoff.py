import re
from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO

from PIL import Image
from werkzeug.datastructures import FileStorage

from app.extensions import db
from app.models.delivery import Delivery, DeliveryItem
from app.models.order_cases import OrderDispute, OrderDisputeEvidence
from app.models.orders import Order
from app.models.user import AccountStatus, User, UserRole
from app.services.order_evidence import save_private_order_image


def _create_user(email, role):
    user = User(
        first_name="Order",
        last_name="Participant",
        email=email,
        role=role,
        account_status=AccountStatus.APPROVED.value,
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


def _csrf_token(response):
    match = re.search(rb'name="csrf_token"[^>]*value="([^"]+)"', response.data)
    assert match is not None
    return match.group(1).decode()


def _image_upload():
    stream = BytesIO()
    Image.new("RGB", (4, 4), color="orange").save(stream, format="PNG")
    stream.seek(0)
    return stream, "evidence.png"


def test_customer_confirms_delivery_and_reports_issue_with_private_evidence(
    app,
    client,
    monkeypatch,
):
    monkeypatch.setattr(
        "app.services.order_workflow.send_platform_email",
        lambda *args, **kwargs: True,
    )
    with app.app_context():
        owner = _create_user("handoff-owner@example.com", UserRole.OWNER.value)
        customer = _create_user(
            "handoff-customer@example.com",
            UserRole.CUSTOMER.value,
        )
        order = Order(
            order_id="HANDOFF-ONLINE-001",
            owner_id=owner.id,
            customer_id=customer.id,
            customer_name=customer.full_name,
            customer_email=customer.email,
            amount=Decimal("480.00"),
            payment_method="paymongo",
            payment_status="paid",
            order_status="delivered",
            fulfillment_method="delivery",
        )
        db.session.add(order)
        db.session.flush()
        proof_stream, proof_filename = _image_upload()
        proof_key, _, _ = save_private_order_image(
            FileStorage(stream=proof_stream, filename=proof_filename)
        )
        delivery = Delivery(
            owner_id=owner.id,
            order_id=order.order_id,
            customer_name=order.customer_name,
            delivery_address="12 BuildCompare Road",
            delivery_date=date.today(),
            time_slot="9:00 AM - 12:00 PM",
            total_amount=order.amount,
            status="delivered",
            receiver_name=customer.full_name,
            proof_of_delivery_key=proof_key,
            proof_uploaded_at=datetime.now(UTC),
            delivered_at=datetime.now(UTC),
        )
        db.session.add(delivery)
        db.session.flush()
        item = DeliveryItem(
            delivery_id=delivery.delivery_id,
            item_name="Portland cement",
            quantity=2,
            unit="bags",
            line_total=Decimal("480.00"),
            delivered_quantity=1,
        )
        db.session.add(item)
        customer_id = customer.id
        owner_id = owner.id
        delivery_id = delivery.delivery_id
        evidence_order_id = order.order_id
        db.session.commit()

    _login_as(client, customer_id)
    details = client.get(f"/customer/orders/{evidence_order_id}")
    assert details.status_code == 200
    assert b"Confirm I received this order" in details.data
    assert b"View delivery proof" in details.data
    assert b"1 / 2 bags" in details.data
    assert client.get(
        f"/customer/orders/{evidence_order_id}/delivery-proof"
    ).status_code == 200

    confirmed = client.post(
        f"/customer/orders/{evidence_order_id}/confirm-receipt",
        data={"csrf_token": _csrf_token(details)},
    )
    assert confirmed.status_code == 302
    with app.app_context():
        order = db.session.get(Order, evidence_order_id)
        delivery = db.session.get(Delivery, delivery_id)
        assert delivery.customer_confirmed_at is not None
        assert order.order_status == "completed"

    detail_after_confirmation = client.get(
        f"/customer/orders/{evidence_order_id}"
    )
    dispute_response = client.post(
        f"/customer/orders/{evidence_order_id}/disputes",
        data={
            "csrf_token": _csrf_token(detail_after_confirmation),
            "issue_type": "damaged_items",
            "description": "One bag was damaged on arrival.",
            "evidence": _image_upload(),
        },
        content_type="multipart/form-data",
    )
    assert dispute_response.status_code == 302
    with app.app_context():
        dispute = db.session.scalar(
            db.select(OrderDispute).where(OrderDispute.order_id == evidence_order_id)
        )
        evidence = db.session.scalar(
            db.select(OrderDisputeEvidence).where(
                OrderDisputeEvidence.dispute_id == dispute.dispute_id
            )
        )
        dispute_id = dispute.dispute_id
        evidence_id = evidence.evidence_id
        assert dispute.status == "open"

    evidence_url = (
        f"/customer/orders/{evidence_order_id}/disputes/{dispute_id}"
        f"/evidence/{evidence_id}"
    )
    evidence_response = client.get(evidence_url)
    assert evidence_response.status_code == 200
    assert evidence_response.headers["Cache-Control"] == "private, no-store"

    with app.app_context():
        another_customer = _create_user(
            "other-handoff-customer@example.com",
            UserRole.CUSTOMER.value,
        )
        another_customer_id = another_customer.id
        db.session.commit()
    _login_as(client, another_customer_id)
    assert client.get(evidence_url).status_code == 404

    _login_as(client, owner_id)
    owner_details = client.get(f"/owner/orders/{evidence_order_id}/view")
    assert owner_details.status_code == 200
    assert b"One bag was damaged on arrival." in owner_details.data
    assert b"View evidence 1" in owner_details.data
    owner_evidence_url = (
        f"/owner/orders/{evidence_order_id}/disputes/{dispute_id}"
        f"/evidence/{evidence_id}"
    )
    assert client.get(owner_evidence_url).status_code == 200

    escalated = client.post(
        f"/owner/orders/{evidence_order_id}/view",
        data={
            "csrf_token": _csrf_token(owner_details),
            "action": "dispute_response",
            "dispute_id": str(dispute_id),
            "dispute_action": "escalate",
        },
    )
    assert escalated.status_code == 302
    with app.app_context():
        dispute = db.session.get(OrderDispute, dispute_id)
        assert dispute.status == "escalated"
        administrator = _create_user(
            "handoff-admin@example.com",
            UserRole.ADMIN.value,
        )
        administrator_id = administrator.id
        db.session.commit()

    _login_as(client, administrator_id)
    admin_details = client.get(f"/admin/orders/{evidence_order_id}")
    assert admin_details.status_code == 200
    assert b"One bag was damaged on arrival." in admin_details.data
    assert b"View evidence 1" in admin_details.data
    admin_evidence_url = (
        f"/admin/orders/{evidence_order_id}/disputes/{dispute_id}"
        f"/evidence/{evidence_id}"
    )
    assert client.get(admin_evidence_url).status_code == 200
    admin_response = client.post(
        f"/admin/orders/{evidence_order_id}",
        data={
            "csrf_token": _csrf_token(admin_details),
            "action": "dispute_response",
            "dispute_id": str(dispute_id),
            "dispute_action": "resolve",
            "admin_response": "The store will replace the damaged bag.",
        },
    )
    assert admin_response.status_code == 302
    with app.app_context():
        dispute = db.session.get(OrderDispute, dispute_id)
        assert dispute.status == "resolved"
        assert dispute.admin_response == "The store will replace the damaged bag."
