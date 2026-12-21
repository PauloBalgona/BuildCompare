from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from flask import (
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import case, func, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models.delivery import Delivery
from app.models.order_cases import CODCollection, OrderDispute, OrderDisputeEvidence
from app.models.orders import Order, OrderActivity, OrderItem
from app.models.payments import Payment
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole
from app.routes.admin import _is_admin, admin_bp
from app.routes.owner import _cancel_order_and_restore_stock, _refresh_delivery_driver
from app.services.order_evidence import private_order_image_path
from app.services.order_workflow import (
    ORDER_STATUS_LABELS,
    ORDER_STATUS_TRANSITIONS,
    apply_manual_order_refund,
    apply_verified_paymongo_refund,
    complete_order_if_ready,
    notify_customer_dispute_update,
    notify_customer_order_status,
    order_completion_blocker,
    record_order_activity,
    transition_order_status,
)
from app.services.paymongo import PayMongoError, create_refund
from app.utils.team_permissions import (
    STAFF_PERMISSION_KEYS,
    TEAM_PERMISSION_DESCRIPTIONS,
    TEAM_PERMISSION_LABELS,
    team_permissions_for,
)

ADMIN_ORDER_PAGE_SIZE = 20
ORDER_STATUSES = tuple(ORDER_STATUS_LABELS)


def _require_admin():
    if not _is_admin():
        abort(403)


def _parse_filter_date(raw_value):
    if not raw_value:
        return None
    try:
        return date.fromisoformat(raw_value)
    except ValueError:
        abort(400)


def _order_or_404(order_id, *, include_activities=False, lock=False):
    options = [
        selectinload(Order.items).selectinload(OrderItem.product),
        joinedload(Order.owner),
        joinedload(Order.customer),
    ]
    if include_activities:
        options.append(
            selectinload(Order.activities)
            .selectinload(OrderActivity.actor)
        )
        options.append(
            selectinload(Order.activities)
            .selectinload(OrderActivity.assigned_staff)
        )
    options.extend(
        [
            selectinload(Order.disputes).selectinload(OrderDispute.evidence),
            selectinload(Order.disputes).joinedload(OrderDispute.customer),
            selectinload(Order.disputes).joinedload(OrderDispute.responded_by),
            selectinload(Order.disputes).joinedload(
                OrderDispute.admin_responded_by
            ),
        ]
    )
    statement = (
        db.select(Order)
        .options(*options)
        .where(Order.order_id == order_id)
    )
    if lock:
        statement = statement.with_for_update()
    order = db.session.scalar(statement)
    if order is None:
        abort(404)
    return order


def _recent_payment(order, *, lock=False):
    statement = (
        db.select(Payment)
        .options(joinedload(Payment.recorded_by))
        .where(Payment.order_id == order.order_id)
        .order_by(Payment.created_at.desc(), Payment.payment_id.desc())
        .limit(1)
    )
    if lock:
        statement = statement.with_for_update()
    return db.session.scalar(statement)


def _commit_order_update(order, action):
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Admin order update failed | order_id=%s action=%s",
            order.order_id,
            action,
        )
        raise


@admin_bp.get("/orders")
@login_required
def orders():
    _require_admin()
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "all").strip().lower()
    if status_filter not in {"all", *ORDER_STATUSES}:
        abort(400)
    date_from = _parse_filter_date(request.args.get("date_from", ""))
    date_to = _parse_filter_date(request.args.get("date_to", ""))
    if date_from and date_to and date_from > date_to:
        abort(400)

    filters = []
    if status_filter != "all":
        filters.append(Order.order_status == status_filter)
    if date_from:
        filters.append(
            Order.created_at
            >= datetime.combine(date_from, time.min, tzinfo=UTC)
        )
    if date_to:
        filters.append(
            Order.created_at
            < datetime.combine(
                date_to + timedelta(days=1),
                time.min,
                tzinfo=UTC,
            )
        )
    if search_term:
        escaped = (
            search_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        pattern = f"%{escaped}%"
        filters.append(
            or_(
                Order.order_id.ilike(pattern, escape="\\"),
                Order.customer_name.ilike(pattern, escape="\\"),
            )
        )

    status_counts = dict(
        db.session.execute(
            db.select(
                Order.order_status,
                func.count(Order.order_id),
            ).group_by(Order.order_status)
        ).all()
    )
    paid_order_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(Order.payment_status == "paid")
    ) or 0
    metric_statuses = (
        ("all", "Total orders"),
        ("paid", "Paid orders"),
        ("processing", "Processing"),
        ("preparing", "Preparing"),
        ("ready_for_delivery", "Ready for delivery"),
        ("delivered", "Delivered"),
        ("completed", "Completed"),
    )
    metric_counts = {
        status: (
            sum(status_counts.values())
            if status == "all"
            else paid_order_count
            if status == "paid"
            else status_counts.get(status, 0)
        )
        for status, _ in metric_statuses
    }

    total_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(*filters)
    ) or 0
    page_count = max(
        1,
        (total_count + ADMIN_ORDER_PAGE_SIZE - 1) // ADMIN_ORDER_PAGE_SIZE,
    )
    page = min(max(1, request.args.get("page", 1, type=int) or 1), page_count)
    orders = db.session.scalars(
        db.select(Order)
        .options(joinedload(Order.owner))
        .where(*filters)
        .order_by(Order.created_at.desc(), Order.order_id.desc())
        .limit(ADMIN_ORDER_PAGE_SIZE)
        .offset((page - 1) * ADMIN_ORDER_PAGE_SIZE)
    ).all()
    return render_template(
        "admin/orders.html",
        orders=orders,
        search_term=search_term,
        status_filter=status_filter,
        status_options=ORDER_STATUS_LABELS,
        metric_statuses=metric_statuses,
        metric_counts=metric_counts,
        total_count=total_count,
        page=page,
        page_count=page_count,
        date_from=date_from.isoformat() if date_from else "",
        date_to=date_to.isoformat() if date_to else "",
    )


@admin_bp.route("/orders/<string:order_id>", methods=["GET", "POST"])
@login_required
def order_detail(order_id):
    _require_admin()
    order = _order_or_404(
        order_id,
        include_activities=True,
        lock=request.method == "POST",
    )
    if request.method == "POST":
        action = request.form.get("action", "").strip()
        status_changed = False
        dispute_update = None

        if action == "status":
            next_status = request.form.get("status", "").strip().lower()
            if (
                next_status not in ORDER_STATUS_LABELS
                or next_status in {"paid", "refunded"}
                or next_status
                not in ORDER_STATUS_TRANSITIONS.get(order.order_status, set())
            ):
                abort(400)
            if next_status == "cancelled":
                if not _cancel_order_and_restore_stock(
                    order,
                    allow_paid_paymongo=True,
                ):
                    flash("This order can no longer be cancelled.", "warning")
                    return redirect(url_for(                    "admin.order_detail", order_id=order_id))
                delivery = db.session.scalar(
                    db.select(Delivery)
                    .where(Delivery.order_id == order.order_id)
                    .order_by(Delivery.created_at.desc())
                    .limit(1)
                )
                if delivery and delivery.status != "delivered":
                    delivery.status = "cancelled"
                    _refresh_delivery_driver(order.owner_id, delivery.driver_id)
            else:
                delivery = db.session.scalar(
                    db.select(Delivery)
                    .where(Delivery.order_id == order.order_id)
                    .order_by(Delivery.created_at.desc())
                    .limit(1)
                )
                if (
                    order.payment_method == "paymongo"
                    and order.payment_status != "paid"
                ):
                    flash("Confirm the PayMongo payment before processing this order.", "warning")
                    return redirect(url_for("admin.order_detail", order_id=order_id))
                if (
                    next_status in {"delivered", "completed"}
                    and order.payment_method in {"cod", "cash"}
                    and order.payment_status != "paid"
                ):
                    flash("Record payment before completing this order.", "warning")
                    return redirect(url_for("admin.order_detail", order_id=order_id))
                if (
                    next_status == "delivered"
                    and order.fulfillment_method == "delivery"
                    and (
                        delivery is None
                        or delivery.status != "delivered"
                        or not delivery.receiver_name
                        or not delivery.proof_of_delivery_key
                        or not delivery.items
                        or any(
                            item.delivered_quantity is None
                            or item.delivered_quantity < 0
                            or item.delivered_quantity > item.quantity
                            for item in delivery.items
                        )
                    )
                ):
                    flash(
                        "A Driver must record the receiver, delivered quantities, and proof before this delivery can be marked delivered.",
                        "warning",
                    )
                    return redirect(url_for("admin.order_detail", order_id=order_id))
                if next_status == "completed":
                    blocker = order_completion_blocker(order, delivery)
                    if blocker:
                        flash(blocker, "warning")
                        return redirect(url_for("admin.order_detail", order_id=order_id))
                if next_status == "out_for_delivery" and (
                    delivery is None
                    or delivery.driver_id is None
                    or delivery.accepted_at is None
                ):
                    flash("Assign a driver and wait for confirmation before dispatch.", "warning")
                    return redirect(url_for("admin.order_detail", order_id=order_id))
                try:
                    transition_order_status(
                        order,
                        next_status,
                        actor_id=current_user.id,
                    )
                except ValueError:
                    abort(400)
                if delivery and next_status == "out_for_delivery":
                    delivery.status = next_status
                    delivery.started_at = datetime.now(UTC)
                    _refresh_delivery_driver(order.owner_id, delivery.driver_id)
            status_changed = True
            success_message = (
                "Order cancelled."
                if next_status == "cancelled"
                else f"Order moved to {ORDER_STATUS_LABELS[next_status].lower()}."
            )
        elif action == "assign":
            assigned_id = request.form.get("staff_id", "").strip()
            staff = None
            if assigned_id:
                if not assigned_id.isdecimal():
                    abort(400)
                staff = db.session.scalar(
                    db.select(User).where(
                        User.id == int(assigned_id),
                        User.owner_id == order.owner_id,
                        User.role == UserRole.STAFF.value,
                        User.account_status == AccountStatus.APPROVED.value,
                        User.is_active.is_(True),
                    )
                )
                if staff is None or not team_permissions_for(staff).get("orders"):
                    flash(
                        "Choose an active staff member who has order access.",
                        "warning",
                    )
                    return redirect(url_for("admin.order_detail", order_id=order_id))
            previous_id = order.assigned_staff_id
            if previous_id != (staff.id if staff else None):
                order.assigned_staff = staff
                record_order_activity(
                    order,
                    "assignment",
                    actor_id=current_user.id,
                    assigned_staff_id=staff.id if staff else previous_id,
                    note=(
                        f"Assigned to {staff.full_name}."
                        if staff
                        else "Order unassigned."
                    ),
                )
            success_message = "Order assignment updated."
        elif action == "note":
            note = request.form.get("note", "").strip()
            if not note or len(note) > 2000:
                flash("Enter an internal note up to 2,000 characters.", "warning")
                return redirect(url_for("admin.order_detail", order_id=order_id))
            record_order_activity(
                order,
                "note",
                actor_id=current_user.id,
                note=note,
            )
            success_message = "Internal note added."
        elif action == "dispute_response":
            dispute_id = request.form.get("dispute_id", "").strip()
            if not dispute_id.isdecimal():
                abort(400)
            dispute = db.session.scalar(
                db.select(OrderDispute)
                .where(
                    OrderDispute.dispute_id == int(dispute_id),
                    OrderDispute.order_id == order.order_id,
                    OrderDispute.owner_id == order.owner_id,
                )
                .with_for_update()
            )
            if dispute is None:
                abort(404)
            if dispute.status != "escalated":
                abort(400)
            response_text = request.form.get("admin_response", "").strip()
            dispute_action = request.form.get("dispute_action", "").strip()
            if (
                dispute_action not in {"respond", "resolve"}
                or not response_text
                or len(response_text) > 3000
            ):
                flash("Enter an Admin response of up to 3,000 characters.", "warning")
                return redirect(url_for("admin.order_detail", order_id=order_id))
            now = datetime.now(UTC)
            dispute.admin_response = response_text
            dispute.admin_responded_by_id = current_user.id
            dispute.admin_responded_at = now
            if dispute_action == "resolve":
                dispute.status = "resolved"
                dispute.resolution = response_text
                dispute.resolved_by_id = current_user.id
                dispute.resolved_at = now
                status_changed = complete_order_if_ready(
                    order,
                    db.session.scalar(
                        db.select(Delivery)
                        .where(Delivery.order_id == order.order_id)
                        .order_by(Delivery.created_at.desc())
                        .limit(1)
                    ),
                    actor_id=current_user.id,
                )
                success_message = (
                    "Dispute resolved and order completed."
                    if status_changed
                    else "Dispute resolved."
                )
            else:
                success_message = "Admin response sent to the customer."
            record_order_activity(
                order,
                "note",
                actor_id=current_user.id,
                note=(
                    f"Marketplace Admin "
                    f"{'resolved' if dispute_action == 'resolve' else 'responded to'} "
                    f"dispute #{dispute.dispute_id}."
                ),
            )
            order.updated_at = now
            dispute_update = dispute
        elif action == "refund":
            if order.order_status != "cancelled":
                flash("Cancel the order before processing its refund.", "warning")
                return redirect(url_for("admin.order_detail", order_id=order_id))
            payment = _recent_payment(order, lock=True)
            if payment is None or payment.status != "paid":
                flash("There is no fully paid transaction to refund.", "warning")
                return redirect(url_for("admin.order_detail", order_id=order_id))
            if order.payment_method == "paymongo":
                mode = current_app.config.get("PAYMONGO_MODE", "test")
                secret_key = current_app.config.get("PAYMONGO_SECRET_KEY", "")
                expected_prefix = "sk_live_" if mode == "live" else "sk_test_"
                if (
                    mode not in {"test", "live"}
                    or not isinstance(secret_key, str)
                    or not secret_key.startswith(expected_prefix)
                    or payment.provider_livemode is not (mode == "live")
                ):
                    flash("PayMongo refund configuration is invalid.", "danger")
                    return redirect(url_for("admin.order_detail", order_id=order_id))
                if payment.provider_refund_status == "pending":
                    flash("A PayMongo refund is already pending.", "info")
                    return redirect(url_for("admin.order_detail", order_id=order_id))
                try:
                    refund = create_refund(
                        secret_key,
                        payment_id=payment.provider_payment_id,
                        amount=payment.amount,
                        timeout=current_app.config.get(
                            "PAYMONGO_REQUEST_TIMEOUT_SECONDS",
                            15,
                        ),
                    )
                    changed = apply_verified_paymongo_refund(
                        payment,
                        refund,
                        actor_id=current_user.id,
                    )
                except (PayMongoError, ValueError) as exc:
                    db.session.rollback()
                    current_app.logger.warning(
                        "PayMongo refund request failed | order_id=%s error=%s",
                        order.order_id,
                        exc,
                    )
                    flash("PayMongo could not verify the refund request.", "danger")
                    return redirect(url_for("admin.order_detail", order_id=order_id))
                success_message = (
                    "Refund confirmed by PayMongo."
                    if refund["status"] == "succeeded"
                    else f"Refund request is {refund['status']}."
                )
                status_changed = changed and refund["status"] == "succeeded"
            else:
                try:
                    apply_manual_order_refund(
                        payment,
                        request.form.get("refund_reference", ""),
                        actor_id=current_user.id,
                    )
                except ValueError:
                    flash(
                        "Enter the completed refund's transaction reference.",
                        "warning",
                    )
                    return redirect(url_for("admin.order_detail", order_id=order_id))
                success_message = "Refund recorded."
                status_changed = True
        else:
            abort(400)

        _commit_order_update(order, action)
        flash(success_message, "success")
        if status_changed:
            notify_customer_order_status(order)
        if dispute_update is not None:
            notify_customer_dispute_update(dispute_update)
        return redirect(url_for("admin.order_detail", order_id=order_id))

    staff_members = db.session.scalars(
        db.select(User)
        .where(
            User.owner_id == order.owner_id,
            User.role == UserRole.STAFF.value,
        )
        .order_by(User.first_name, User.last_name)
    ).all()
    assignable_staff = [
        member
        for member in staff_members
        if member.is_active
        and member.account_status == AccountStatus.APPROVED.value
        and team_permissions_for(member).get("orders")
    ]
    payment = _recent_payment(order)
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(joinedload(Delivery.driver))
        .where(Delivery.order_id == order.order_id)
        .order_by(Delivery.created_at.desc())
        .limit(1)
    )
    cod_collection = (
        db.session.scalar(
            db.select(CODCollection)
            .options(
                joinedload(CODCollection.collected_by),
                joinedload(CODCollection.verified_by),
            )
            .where(
                CODCollection.order_id == order.order_id,
                CODCollection.owner_id == order.owner_id,
            )
            .order_by(
                CODCollection.created_at.desc(),
                CODCollection.collection_id.desc(),
            )
            .limit(1)
        )
        if delivery is not None
        else None
    )
    store_details = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == order.owner_id)
    )
    allowed_statuses = [
        status
        for status in ORDER_STATUS_TRANSITIONS.get(order.order_status, set())
    ]
    allowed_statuses.sort(key=ORDER_STATUS_LABELS.__getitem__)
    return render_template(
        "admin/order_detail.html",
        order=order,
        payment=payment,
        delivery=delivery,
        cod_collection=cod_collection,
        store_details=store_details,
        allowed_statuses=allowed_statuses,
        status_labels=ORDER_STATUS_LABELS,
        staff_members=staff_members,
        assignable_staff=assignable_staff,
        permission_keys=STAFF_PERMISSION_KEYS,
        permission_labels=TEAM_PERMISSION_LABELS,
        permission_descriptions=TEAM_PERMISSION_DESCRIPTIONS,
        staff_permissions={
            member.id: team_permissions_for(member) for member in staff_members
        },
    )


@admin_bp.get(
    "/orders/<string:order_id>/disputes/<int:dispute_id>/evidence/<int:evidence_id>"
)
@login_required
def order_dispute_evidence(order_id, dispute_id, evidence_id):
    _require_admin()
    evidence = db.session.scalar(
        db.select(OrderDisputeEvidence)
        .join(OrderDispute)
        .where(
            OrderDisputeEvidence.evidence_id == evidence_id,
            OrderDispute.dispute_id == dispute_id,
            OrderDispute.order_id == order_id,
            OrderDisputeEvidence.dispute_id == OrderDispute.dispute_id,
        )
    )
    if evidence is None:
        abort(404)
    try:
        evidence_path = private_order_image_path(evidence.storage_key)
    except FileNotFoundError:
        abort(404)

    response = send_file(
        evidence_path,
        mimetype=evidence.content_type,
        conditional=True,
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@admin_bp.post("/orders/staff/<int:user_id>/permissions")
@login_required
def order_staff_permissions(user_id):
    _require_admin()
    order_id = request.form.get("order_id", "").strip()
    order = db.session.get(Order, order_id)
    if order is None:
        abort(404)
    staff = db.session.scalar(
        db.select(User).where(
            User.id == user_id,
            User.owner_id == order.owner_id,
            User.role == UserRole.STAFF.value,
        )
    )
    if staff is None:
        abort(404)
    selected = set(request.form.getlist("permissions"))
    if selected - set(STAFF_PERMISSION_KEYS):
        abort(400)
    permissions = (
        dict(staff.team_permissions)
        if isinstance(staff.team_permissions, dict)
        else {}
    )
    for key in STAFF_PERMISSION_KEYS:
        permissions[key] = key in selected
    staff.team_permissions = permissions
    db.session.commit()
    flash(f"Permissions updated for {staff.full_name}.", "success")
    return redirect(url_for("admin.order_detail", order_id=order.order_id))


@admin_bp.get("/orders/<string:order_id>/receipt")
@login_required
def order_receipt(order_id):
    _require_admin()
    order = _order_or_404(order_id)
    payment = _recent_payment(order)
    store_details = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == order.owner_id)
    )
    if payment is None or store_details is None:
        abort(404)
    return render_template(
        "emails/order_receipt.html",
        order=order,
        payment=payment,
        store_details=store_details,
    )


@admin_bp.get("/orders/<string:order_id>/delivery-proof")
@login_required
def order_delivery_proof(order_id):
    _require_admin()
    delivery = db.session.scalar(
        db.select(Delivery)
        .join(Order, Order.order_id == Delivery.order_id)
        .where(
            Order.order_id == order_id,
            Delivery.owner_id == Order.owner_id,
        )
        .order_by(Delivery.created_at.desc(), Delivery.delivery_id.desc())
        .limit(1)
    )
    if delivery is None or delivery.proof_of_delivery_key is None:
        abort(404)
    try:
        proof_path = private_order_image_path(delivery.proof_of_delivery_key)
    except FileNotFoundError:
        abort(404)
    response = send_file(proof_path, conditional=True, max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@admin_bp.get("/reports")
@login_required
def reports():
    _require_admin()
    date_from = _parse_filter_date(request.args.get("date_from", ""))
    date_to = _parse_filter_date(request.args.get("date_to", ""))
    if date_from and date_to and date_from > date_to:
        abort(400)
    filters = []
    if date_from:
        filters.append(
            Payment.created_at
            >= datetime.combine(date_from, time.min, tzinfo=UTC)
        )
    if date_to:
        filters.append(
            Payment.created_at
            < datetime.combine(
                date_to + timedelta(days=1),
                time.min,
                tzinfo=UTC,
            )
        )

    transactions = db.session.scalars(
        db.select(Payment)
        .options(
            joinedload(Payment.order),
            joinedload(Payment.owner),
        )
        .where(*filters)
        .order_by(Payment.created_at.desc(), Payment.payment_id.desc())
        .limit(100)
    ).all()
    totals = db.session.execute(
        db.select(
            func.count(Payment.payment_id),
            func.coalesce(
                func.sum(
                    case(
                        (Payment.status.in_(("paid", "partial")), Payment.amount),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case((Payment.status == "refunded", Payment.amount), else_=0)
                ),
                0,
            ),
            func.sum(case((Payment.status == "awaiting_payment", 1), else_=0)),
            func.sum(case((Payment.status == "failed", 1), else_=0)),
        ).where(*filters)
    ).one()
    return render_template(
        "admin/order_reports.html",
        transactions=transactions,
        transaction_count=totals[0] or 0,
        total_collected=Decimal(totals[1] or 0),
        total_refunded=Decimal(totals[2] or 0),
        pending_count=totals[3] or 0,
        failed_count=totals[4] or 0,
        date_from=date_from.isoformat() if date_from else "",
        date_to=date_to.isoformat() if date_to else "",
    )
