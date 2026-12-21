from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from flask import current_app, render_template, url_for
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db, socketio
from app.models.orders import OrderActivity
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.utils.email import send_platform_email

ORDER_STATUS_LABELS = {
    "to_process": "To process",
    "paid": "Paid",
    "processing": "Processing",
    "preparing": "Preparing",
    "ready_for_delivery": "Ready for delivery",
    "out_for_delivery": "Out for delivery",
    "delivered": "Delivered",
    "completed": "Completed",
    "cancelled": "Cancelled",
    "refunded": "Refunded",
}

ORDER_STATUS_TRANSITIONS = {
    "to_process": {"processing", "cancelled"},
    "paid": {"processing", "cancelled"},
    "processing": {"preparing", "cancelled"},
    "preparing": {"ready_for_delivery", "cancelled"},
    "ready_for_delivery": {"out_for_delivery", "delivered", "cancelled"},
    "out_for_delivery": {"delivered"},
    "delivered": {"completed"},
    "completed": set(),
    "cancelled": set(),
    "refunded": set(),
}


def record_order_activity(
    order,
    event_type,
    *,
    actor_id=None,
    from_status=None,
    to_status=None,
    assigned_staff_id=None,
    note=None,
):
    activity = OrderActivity(
        order=order,
        actor_id=actor_id,
        assigned_staff_id=assigned_staff_id,
        event_type=event_type,
        from_status=from_status,
        to_status=to_status,
        note=note,
        created_at=datetime.now(UTC),
    )
    db.session.add(activity)
    return activity


def transition_order_status(order, next_status, *, actor_id, note=None):
    current_status = order.order_status
    if next_status not in ORDER_STATUS_TRANSITIONS.get(current_status, set()):
        raise ValueError(
            f"Order cannot move from {current_status} to {next_status}."
        )
    if next_status == "out_for_delivery" and order.fulfillment_method != "delivery":
        raise ValueError("Only delivery orders can be dispatched.")
    if (
        next_status == "delivered"
        and order.fulfillment_method == "delivery"
        and current_status != "out_for_delivery"
    ):
        raise ValueError("A delivery must be dispatched before it is delivered.")
    if (
        next_status == "delivered"
        and order.fulfillment_method == "pickup"
        and current_status != "ready_for_delivery"
    ):
        raise ValueError("A pickup must be ready before it can be collected.")
    order.order_status = next_status
    return record_order_activity(
        order,
        "status",
        actor_id=actor_id,
        from_status=current_status,
        to_status=next_status,
        note=note,
    )


def order_completion_blocker(order, delivery):
    if order.payment_status != "paid":
        return "Verify payment before completing the order."
    if any(dispute.status in {"open", "escalated"} for dispute in order.disputes):
        return "Resolve the open customer dispute before completing the order."
    if order.fulfillment_method == "delivery":
        if delivery is None or delivery.status != "delivered":
            return "The delivery must be completed before closing the order."
        if not delivery.receiver_name or not delivery.proof_of_delivery_key:
            return "Delivery proof and receiver details are required."
        if not delivery.items or any(
            item.delivered_quantity is None
            or item.delivered_quantity < 0
            or item.delivered_quantity > item.quantity
            for item in delivery.items
        ):
            return "Record delivered quantities before completing the order."
        if delivery.customer_confirmed_at is None:
            return "Waiting for the customer to confirm receipt."
    elif order.fulfillment_method != "pickup":
        return "Set a fulfillment method before completing the order."
    return None


def complete_order_if_ready(order, delivery, *, actor_id):
    if (
        order.order_status != "delivered"
        or order_completion_blocker(order, delivery) is not None
    ):
        return False
    transition_order_status(
        order,
        "completed",
        actor_id=actor_id,
    )
    return True


def apply_verified_paymongo_refund(payment, refund, *, actor_id=None):
    if (
        refund.get("payment_id") != payment.provider_payment_id
        or refund.get("amount")
        != int(
            (Decimal(payment.amount) * 100).quantize(
                Decimal(1),
                rounding=ROUND_HALF_UP,
            )
        )
        or refund.get("livemode") is not payment.provider_livemode
        or refund.get("status") not in {"pending", "succeeded", "failed"}
    ):
        raise ValueError("The PayMongo refund does not match the stored payment.")
    order = payment.order
    if payment.status == "refunded":
        if (
            payment.provider_refund_id != refund["id"]
            or refund["status"] != "succeeded"
        ):
            raise ValueError("The payment has already been refunded.")
        return False
    if order is None or order.order_status != "cancelled":
        raise ValueError("Only a cancelled order can be refunded.")

    previous_refund_status = payment.provider_refund_status
    payment.provider_refund_id = refund["id"]
    payment.provider_refund_status = refund["status"]
    if refund["status"] == "succeeded":
        if payment.status != "paid":
            raise ValueError("Only a paid payment can be refunded.")
        payment.status = "refunded"
        order.payment_status = "refunded"
        order.order_status = "refunded"
        record_order_activity(
            order,
            "refund",
            actor_id=actor_id,
            from_status="cancelled",
            to_status="refunded",
            note=f"PayMongo confirmed refund {refund['id']}.",
        )
    elif previous_refund_status != refund["status"]:
        record_order_activity(
            order,
            "refund",
            actor_id=actor_id,
            from_status="cancelled",
            to_status="cancelled",
            note=f"PayMongo refund {refund['id']} is {refund['status']}.",
        )
    return True


def apply_manual_order_refund(payment, refund_reference, *, actor_id):
    reference = (refund_reference or "").strip()
    order = payment.order
    if (
        not reference
        or len(reference) > 150
        or order is None
        or order.order_status != "cancelled"
        or order.payment_method == "paymongo"
        or payment.status != "paid"
    ):
        raise ValueError("A valid completed refund and reference are required.")
    payment.status = "refunded"
    order.payment_status = "refunded"
    order.order_status = "refunded"
    record_order_activity(
        order,
        "refund",
        actor_id=actor_id,
        from_status="cancelled",
        to_status="refunded",
        note=f"Refund recorded with reference {reference}.",
    )


def notify_customer_order_status(order):
    if not order.customer_email:
        return
    status_label = ORDER_STATUS_LABELS.get(order.order_status, "Updated")
    text_body = (
        f"Your BuildCompare order {order.order_id} is now {status_label}.\n\n"
        "Sign in to BuildCompare to view your order details."
    )
    html_body = render_template(
        "emails/order_status_update.html",
        order=order,
        status_label=status_label,
    )
    if not send_platform_email(
        order.customer_email,
        f"Order {order.order_id} update: {status_label}",
        text_body,
        html_body,
    ):
        current_app.logger.warning(
            "Order status email could not be sent | order_id=%s customer_id=%s",
            order.order_id,
            order.customer_id,
        )


def notify_paid_order(order):
    notify_customer_order_status(order)


def notify_admin_order_dispute(dispute, admin_url):
    administrators = db.session.scalars(
        db.select(User).where(
            User.role == UserRole.ADMIN.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
            User.email.is_not(None),
        )
    ).all()
    text_body = (
        f"Order {dispute.order_id} was escalated to Marketplace Admin.\n"
        f"Issue: {dispute.issue_type.replace('_', ' ').title()}\n\n"
        f"Review the dispute: {admin_url}"
    )
    html_body = render_template(
        "emails/order_dispute_notice.html",
        heading="Customer dispute escalated to Marketplace Admin",
        message=(
            f"{dispute.issue_type.replace('_', ' ').title()} · "
            f"Order {dispute.order_id}"
        ),
        admin_url=admin_url,
        link=admin_url,
        link_label="Review escalated order",
    )
    for administrator in administrators:
        if not send_platform_email(
            administrator.email,
            f"Dispute escalated for order {dispute.order_id}",
            text_body,
            html_body,
        ):
            current_app.logger.warning(
                "Order dispute escalation email could not be sent | order_id=%s admin_id=%s",
                dispute.order_id,
                administrator.id,
            )
    socketio.emit(
        "order_dispute_escalated",
        {
            "order_id": dispute.order_id,
            "dispute_id": dispute.dispute_id,
            "issue_type": dispute.issue_type,
            "admin_url": admin_url,
        },
        namespace="/admin",
        to="administrators",
    )


def notify_owner_order_dispute(dispute, owner_url):
    owner = db.session.get(User, dispute.owner_id)
    if owner is None or not owner.email:
        current_app.logger.error(
            "Order dispute has no reachable store owner | order_id=%s",
            dispute.order_id,
        )
        return
    html_body = render_template(
        "emails/order_dispute_notice.html",
        heading="A customer reported an order issue",
        message=(
            f"{dispute.issue_type.replace('_', ' ').title()} · "
            f"Order {dispute.order_id}"
        ),
        link=owner_url,
        link_label="Review order dispute",
    )
    if not send_platform_email(
        owner.email,
        f"Customer dispute for order {dispute.order_id}",
        f"A customer reported {dispute.issue_type.replace('_', ' ')} "
        f"for order {dispute.order_id}. Review: {owner_url}",
        html_body,
    ):
        current_app.logger.warning(
            "Order dispute email could not be sent | order_id=%s owner_id=%s",
            dispute.order_id,
            owner.id,
        )
    socketio.emit(
        "order_dispute_created",
        {"order_id": dispute.order_id, "dispute_id": dispute.dispute_id},
        namespace="/owner",
        to=f"store:{dispute.owner_id}",
    )
    socketio.emit(
        "order_dispute_created",
        {"order_id": dispute.order_id, "dispute_id": dispute.dispute_id},
        namespace="/staff",
        to=f"store:{dispute.owner_id}",
    )


def notify_customer_dispute_update(dispute):
    customer = db.session.get(User, dispute.customer_id) if dispute.customer_id else None
    if customer is None or not customer.email:
        return
    if dispute.status == "escalated":
        message = (
            f"Your dispute for order {dispute.order_id} was escalated to Marketplace Admin."
        )
    elif dispute.status == "resolved":
        message = f"Your dispute for order {dispute.order_id} was resolved."
    else:
        message = f"The store responded to your dispute for order {dispute.order_id}."
    html_body = render_template(
        "emails/order_dispute_notice.html",
        heading="Order dispute update",
        message=message,
        link=url_for(
            "main.customer_order_detail",
            order_id=dispute.order_id,
            _external=True,
        ),
        link_label="View order",
    )
    if not send_platform_email(
        customer.email,
        f"Dispute update for order {dispute.order_id}",
        message,
        html_body,
    ):
        current_app.logger.warning(
            "Customer dispute update email could not be sent | order_id=%s customer_id=%s",
            dispute.order_id,
            dispute.customer_id,
        )


def send_order_receipt(order, payment):
    if not order.customer_email:
        order.receipt_email_status = "skipped"
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Receipt email status could not be saved | order_id=%s",
                order.order_id,
            )
        return False

    store_details = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == order.owner_id)
    )
    if store_details is None:
        order.receipt_email_status = "failed"
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Receipt email failure status could not be saved | order_id=%s",
                order.order_id,
            )
        current_app.logger.error(
            "Receipt email cannot be rendered without store details | order_id=%s",
            order.order_id,
        )
        return False

    html_body = render_template(
        "emails/order_receipt.html",
        order=order,
        payment=payment,
        store_details=store_details,
    )
    text_body = render_template(
        "emails/order_receipt.txt",
        order=order,
        payment=payment,
        store_details=store_details,
    )
    sent = send_platform_email(
        order.customer_email,
        f"Payment receipt for order {order.order_id}",
        text_body,
        html_body,
    )
    order.receipt_email_status = "sent" if sent else "failed"
    if sent:
        order.receipt_sent_to = order.customer_email
        order.receipt_sent_at = datetime.now(UTC)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Receipt email status could not be saved | order_id=%s",
            order.order_id,
        )
    if not sent:
        current_app.logger.warning(
            "Payment receipt email could not be sent | order_id=%s",
            order.order_id,
        )
    return sent
