from flask import send_file
from sqlalchemy.orm import joinedload

from app.models.order_cases import CODCollection, OrderDispute, OrderDisputeEvidence
from app.models.user import AccountStatus, User, UserRole
from app.routes.owner import (
    ORDER_PAGE_SIZE,
    ORDER_PREVIEW_SIZE,
    ORDER_STATUS_LABELS,
    PAYMENT_METHOD_LABELS,
    PAYMENT_PAGE_SIZE,
    PAYMENT_PREVIEW_SIZE,
    PAYMENT_STATUS_LABELS,
    Decimal,
    Delivery,
    InvalidOperation,
    Order,
    OrderItem,
    Payment,
    Quotation,
    SQLAlchemyError,
    StoreDetails,
    WalkInSale,
    _cancel_order_and_restore_stock,
    _owner_local_time,
    _refresh_delivery_driver,
    _require_approved_store_staff,
    abort,
    ceil,
    current_app,
    current_user,
    datetime,
    db,
    flash,
    func,
    login_required,
    or_,
    owner_bp,
    redirect,
    render_template,
    request,
    selectinload,
    team_permissions_for,
    timedelta,
    timezone,
    url_for,
    uuid4,
)
from app.services.order_evidence import private_order_image_path
from app.services.order_workflow import (
    apply_manual_order_refund,
    apply_verified_paymongo_refund,
    complete_order_if_ready,
    notify_admin_order_dispute,
    notify_customer_dispute_update,
    notify_customer_order_status,
    order_completion_blocker,
    record_order_activity,
    send_order_receipt,
    transition_order_status,
)
from app.services.paymongo import PayMongoError, create_refund


@owner_bp.get("/orders")
@login_required
def orders():
    owner_id = _require_approved_store_staff("orders")
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "all").strip().lower()
    focus_filter = request.args.get("focus", "").strip().lower()
    focus_filters = {
        "",
        "new",
        "processing",
        "preparing",
        "ready_dispatch",
        "in_delivery",
        "awaiting_confirmation",
        "cod_remittance",
        "disputed",
        "completed",
    }
    if focus_filter not in focus_filters:
        abort(400)
    date_from = request.args.get("date_from", "").strip()
    date_to = request.args.get("date_to", "").strip()
    try:
        date_from_value = (
            datetime.strptime(date_from, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if date_from
            else None
        )
        date_to_value = (
            datetime.strptime(date_to, "%Y-%m-%d").replace(
                tzinfo=timezone.utc
            )
            + timedelta(days=1)
            if date_to
            else None
        )
    except ValueError:
        abort(400)
    if date_from_value and date_to_value and date_from_value >= date_to_value:
        abort(400)
    sort_key = request.args.get("sort", "newest").strip().lower()
    sort_columns = {
        "newest": (Order.created_at.desc(), Order.order_id.desc()),
        "oldest": (Order.created_at.asc(), Order.order_id.asc()),
        "updated": (Order.updated_at.desc(), Order.order_id.desc()),
        "amount_high": (Order.amount.desc(), Order.created_at.desc()),
        "amount_low": (Order.amount.asc(), Order.created_at.desc()),
    }
    if sort_key not in sort_columns:
        abort(400)
    status_tabs = (
        ("all", "All orders"),
        ("to_process", "To process"),
        ("paid", "Paid"),
        ("processing", "Processing"),
        ("preparing", "Preparing"),
        ("ready_for_delivery", "Ready for delivery"),
        ("out_for_delivery", "Out for delivery"),
        ("delivered", "Delivered"),
        ("completed", "Completed"),
        ("cancelled", "Cancelled"),
        ("refunded", "Refunded"),
    )
    valid_status_filters = {status for status, _ in status_tabs}
    if status_filter not in valid_status_filters:
        abort(400)

    show_all = request.args.get("view") == "all"
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    order_scope = [Order.owner_id == owner_id]
    if current_user.role == "staff":
        order_scope.append(Order.assigned_staff_id == current_user.id)
    order_status_counts = dict(
        db.session.execute(
            db.select(Order.order_status, func.count(Order.order_id))
            .where(*order_scope)
            .group_by(Order.order_status)
        ).all()
    )
    order_count = sum(order_status_counts.values())
    tab_counts = {
        "all": order_count,
        "to_process": order_status_counts.get("to_process", 0),
        "paid": order_status_counts.get("paid", 0),
        "processing": order_status_counts.get("processing", 0),
        "preparing": order_status_counts.get("preparing", 0),
        "ready_for_delivery": order_status_counts.get("ready_for_delivery", 0),
        "out_for_delivery": order_status_counts.get("out_for_delivery", 0),
        "delivered": order_status_counts.get("delivered", 0),
        "completed": order_status_counts.get("completed", 0),
        "cancelled": order_status_counts.get("cancelled", 0),
        "refunded": order_status_counts.get("refunded", 0),
    }

    order_filters = list(order_scope)
    if status_filter != "all":
        order_filters.append(Order.order_status == status_filter)
    if search_term:
        escaped_search = (
            search_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        search_pattern = f"%{escaped_search}%"
        order_filters.append(
            or_(
                Order.order_id.ilike(search_pattern, escape="\\"),
                Order.customer_name.ilike(search_pattern, escape="\\"),
            )
        )
    if date_from_value:
        order_filters.append(Order.created_at >= date_from_value)
    if date_to_value:
        order_filters.append(Order.created_at < date_to_value)
    if focus_filter == "new":
        order_filters.append(Order.order_status.in_(("to_process", "paid")))
    elif focus_filter == "processing":
        order_filters.append(Order.order_status == "processing")
    elif focus_filter == "preparing":
        order_filters.append(Order.order_status == "preparing")
    elif focus_filter == "ready_dispatch":
        order_filters.append(Order.order_status == "ready_for_delivery")
    elif focus_filter == "in_delivery":
        order_filters.append(Order.order_status == "out_for_delivery")
    elif focus_filter == "awaiting_confirmation":
        awaiting_confirmation = db.select(Delivery.delivery_id).where(
            Delivery.order_id == Order.order_id,
            Delivery.owner_id == owner_id,
            Delivery.status == "delivered",
            Delivery.customer_confirmed_at.is_(None),
        ).exists()
        order_filters.append(
            (Order.order_status == "delivered")
            & (Order.fulfillment_method == "delivery")
            & awaiting_confirmation
        )
    elif focus_filter == "cod_remittance":
        pending_cod = db.select(CODCollection.collection_id).where(
            CODCollection.order_id == Order.order_id,
            CODCollection.owner_id == owner_id,
            CODCollection.status != "verified",
        ).exists()
        order_filters.append(pending_cod)
    elif focus_filter == "disputed":
        open_dispute = db.select(OrderDispute.dispute_id).where(
            OrderDispute.order_id == Order.order_id,
            OrderDispute.owner_id == owner_id,
            OrderDispute.status.in_(("open", "escalated")),
        ).exists()
        disputed_cod = db.select(CODCollection.collection_id).where(
            CODCollection.order_id == Order.order_id,
            CODCollection.owner_id == owner_id,
            CODCollection.status == "disputed",
        ).exists()
        order_filters.append(open_dispute | disputed_cod)
    elif focus_filter == "completed":
        order_filters.append(Order.order_status == "completed")

    filtered_order_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(*order_filters)
    ) or 0
    page_size = ORDER_PAGE_SIZE if show_all else ORDER_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_order_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    order_records = db.session.scalars(
        db.select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.assigned_staff),
            selectinload(Order.disputes),
        )
        .where(*order_filters)
        .order_by(*sort_columns[sort_key])
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    order_ids = [order.order_id for order in order_records]
    delivery_by_order = {}
    if order_ids:
        deliveries = db.session.scalars(
            db.select(Delivery)
            .options(joinedload(Delivery.driver))
            .where(
                Delivery.owner_id == owner_id,
                Delivery.order_id.in_(order_ids),
            )
            .order_by(Delivery.created_at.desc(), Delivery.delivery_id.desc())
        ).all()
        delivery_by_order = {
            delivery.order_id: delivery
            for delivery in reversed(deliveries)
        }
    order_rows = [
        {
            "order": order,
            "status_label": ORDER_STATUS_LABELS.get(order.order_status, "Unknown"),
            "first_item": order.items[0] if order.items else None,
            "delivery": delivery_by_order.get(order.order_id),
            "has_open_dispute": any(
                dispute.status in {"open", "escalated"}
                for dispute in order.disputes
            ),
            "fulfillment_label": {
                "delivery": "Delivery",
                "pickup": "Pickup",
            }.get(order.fulfillment_method, "Not set"),
        }
        for order in order_records
    ]

    now = _owner_local_time(datetime.now(timezone.utc))
    owner_action_rows = []
    if current_user.role == UserRole.OWNER.value:
        pending_orders = db.session.scalars(
            db.select(Order)
            .where(
                Order.owner_id == owner_id,
                Order.order_status.in_(("to_process", "paid")),
            )
            .order_by(Order.created_at.asc(), Order.order_id.asc())
            .limit(3)
        ).all()
        owner_action_rows.extend(
            {
                "order": order,
                "title": "Review new order",
                "description": "Check availability and begin order processing.",
                "action": "Review order",
            }
            for order in pending_orders
        )
        driver_assignment_exists = db.select(Delivery.delivery_id).where(
            Delivery.order_id == Order.order_id,
            Delivery.owner_id == owner_id,
            Delivery.driver_id.is_not(None),
        ).exists()
        ready_orders = db.session.scalars(
            db.select(Order)
            .where(
                Order.owner_id == owner_id,
                Order.fulfillment_method == "delivery",
                Order.order_status == "ready_for_delivery",
                ~driver_assignment_exists,
            )
            .order_by(Order.updated_at.asc(), Order.order_id.asc())
            .limit(2)
        ).all()
        owner_action_rows.extend(
            {
                "order": order,
                "title": "Assign a driver",
                "description": "This prepared delivery has no assigned driver.",
                "action": "Schedule delivery",
            }
            for order in ready_orders
        )
        pending_collection_exists = db.select(CODCollection.collection_id).where(
            CODCollection.order_id == Order.order_id,
            CODCollection.owner_id == owner_id,
            CODCollection.status.in_(("pending_remittance", "disputed")),
        ).exists()
        pending_collections = db.session.scalars(
            db.select(Order)
            .where(
                Order.owner_id == owner_id,
                pending_collection_exists,
            )
            .order_by(Order.updated_at.asc(), Order.order_id.asc())
            .limit(2)
        ).all()
        owner_action_rows.extend(
            {
                "order": order,
                "title": "Verify COD remittance",
                "description": "Review the driver's collection and remittance details.",
                "action": "Verify remittance",
            }
            for order in pending_collections
        )
        open_dispute_exists = db.select(OrderDispute.dispute_id).where(
            OrderDispute.order_id == Order.order_id,
            OrderDispute.owner_id == owner_id,
            OrderDispute.status.in_(("open", "escalated")),
        ).exists()
        disputed_orders = db.session.scalars(
            db.select(Order)
            .where(
                Order.owner_id == owner_id,
                open_dispute_exists,
            )
            .order_by(Order.updated_at.asc(), Order.order_id.asc())
            .limit(2)
        ).all()
        owner_action_rows.extend(
            {
                "order": order,
                "title": "Customer dispute needs attention",
                "description": "Review the issue and provide a response.",
                "action": "Open dispute",
            }
            for order in disputed_orders
        )
    else:
        staff_work = db.session.scalars(
            db.select(Order)
            .where(
                *order_scope,
                Order.order_status.in_(("to_process", "paid", "processing", "preparing")),
            )
            .order_by(Order.updated_at.asc(), Order.order_id.asc())
            .limit(4)
        ).all()
        owner_action_rows.extend(
            {
                "order": order,
                "title": "Assigned order needs processing",
                "description": f"Current status: {ORDER_STATUS_LABELS.get(order.order_status, 'Unknown')}.",
                "action": "Open order",
            }
            for order in staff_work
        )

    dashboard_filters = [Order.owner_id == owner_id]
    if current_user.role == UserRole.STAFF.value:
        dashboard_filters.append(Order.assigned_staff_id == current_user.id)
    dashboard_counts = {
        "total": order_count,
        "new": tab_counts["to_process"] + tab_counts["paid"],
        "processing": tab_counts["processing"],
        "preparing": tab_counts["preparing"],
        "ready_dispatch": tab_counts["ready_for_delivery"],
        "in_delivery": tab_counts["out_for_delivery"],
        "awaiting_confirmation": db.session.scalar(
            db.select(func.count(Order.order_id))
            .where(
                *dashboard_filters,
                Order.order_status == "delivered",
                Order.fulfillment_method == "delivery",
                db.select(Delivery.delivery_id)
                .where(
                    Delivery.order_id == Order.order_id,
                    Delivery.owner_id == owner_id,
                    Delivery.status == "delivered",
                    Delivery.customer_confirmed_at.is_(None),
                )
                .exists(),
            )
        )
        or 0,
        "cod_remittance": db.session.scalar(
            db.select(func.count(func.distinct(CODCollection.order_id)))
            .join(Order, Order.order_id == CODCollection.order_id)
            .where(
                *dashboard_filters,
                CODCollection.owner_id == owner_id,
                CODCollection.status.in_(("pending_remittance", "disputed")),
            )
        )
        or 0,
        "disputed": db.session.scalar(
            db.select(func.count(Order.order_id))
            .where(
                *dashboard_filters,
                (
                    db.select(OrderDispute.dispute_id)
                    .where(
                        OrderDispute.order_id == Order.order_id,
                        OrderDispute.owner_id == owner_id,
                        OrderDispute.status.in_(("open", "escalated")),
                    )
                    .exists()
                    | db.select(CODCollection.collection_id)
                    .where(
                        CODCollection.order_id == Order.order_id,
                        CODCollection.owner_id == owner_id,
                        CODCollection.status == "disputed",
                    )
                    .exists()
                ),
            )
        )
        or 0,
        "completed": tab_counts["completed"],
    }
    recent_orders = db.session.scalars(
        db.select(Order)
        .where(*order_scope)
        .order_by(Order.updated_at.desc(), Order.order_id.desc())
        .limit(4)
    ).all()
    activity_rows = []
    for order in recent_orders:
        updated_at = _owner_local_time(order.updated_at or order.created_at)
        activity_rows.append(
            {
                "time_label": updated_at.strftime("%I:%M %p").lstrip("0")
                if updated_at
                else "—",
                "description": (
                    f"{order.order_id} · {order.customer_name} — "
                    f"{ORDER_STATUS_LABELS.get(order.order_status, 'Unknown')}"
                ),
            }
        )

    return render_template(
        "staff/orders.html",
        current_year=now.year,
        search_term=search_term,
        focus_filter=focus_filter,
        date_from=date_from,
        date_to=date_to,
        sort_key=sort_key,
        status_filter=status_filter,
        status_tabs=status_tabs,
        tab_counts=tab_counts,
        order_rows=order_rows,
        filtered_order_count=filtered_order_count,
        orders_count=order_count,
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=(
            list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
            if show_all and total_pages > 1
            else []
        ),
        activity_rows=activity_rows,
        dashboard_counts=dashboard_counts,
        owner_action_rows=owner_action_rows,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
    )


def _render_payments_page(
    owner_id,
    status_filter="all",
    search_term="",
    show_all=False,
    page=1,
    record_open=False,
    form_values=None,
):
    now = datetime.now(timezone.utc)
    local_now = _owner_local_time(now)
    start_of_today = local_now.replace(
        hour=0,
        minute=0,
        second=0,
        microsecond=0,
    ).astimezone(timezone.utc)
    start_of_tomorrow = start_of_today + timedelta(days=1)

    payments = db.session.scalars(
        db.select(Payment)
        .options(selectinload(Payment.order), selectinload(Payment.recorded_by))
        .where(
            Payment.owner_id == owner_id,
            or_(
                Payment.customer_cart_id.is_(None),
                Payment.order_id.is_not(None),
            ),
        )
        .order_by(
            func.coalesce(Payment.paid_at, Payment.created_at).desc(),
            Payment.payment_id.desc(),
        )
    ).all()
    paid_by_order = dict(
        db.session.execute(
            db.select(Payment.order_id, func.coalesce(func.sum(Payment.amount), 0))
            .where(
                Payment.owner_id == owner_id,
                Payment.order_id.is_not(None),
                Payment.status.in_(("paid", "partial")),
            )
            .group_by(Payment.order_id)
        ).all()
    )
    outstanding_orders = db.session.scalars(
        db.select(Order)
        .where(
            Order.owner_id == owner_id,
            Order.payment_status.in_(("awaiting_payment", "partial", "failed")),
            Order.order_status != "cancelled",
            Order.payment_method != "paymongo",
        )
        .order_by(Order.created_at.desc(), Order.order_id.desc())
    ).all()
    awaiting_payment_order_ids = {
        payment.order_id
        for payment in payments
        if payment.order_id and payment.status == "awaiting_payment"
    }

    rows = []
    for payment in payments:
        method_key = (payment.collection_method or "").strip().lower()
        order = payment.order
        recorded_at = payment.paid_at or payment.created_at
        rows.append(
            {
                "reference": order.order_id if order else payment.reference_code,
                "reference_detail": payment.payment_reference or "",
                "customer_name": payment.customer_name,
                "method": PAYMENT_METHOD_LABELS.get(
                    method_key,
                    method_key.replace("_", " ").title() or "Not specified",
                ),
                "amount": payment.amount,
                "status": payment.status,
                "status_label": PAYMENT_STATUS_LABELS.get(
                    payment.status,
                    "Unknown",
                ),
                "timestamp": _owner_local_time(recorded_at),
                "order_id": payment.order_id,
                "recorded_by": (
                    payment.recorded_by.full_name
                    if payment.recorded_by
                    else "Online payment"
                    if order and order.order_source == "online"
                    else "Not recorded"
                ),
                "source_label": "Order payment" if order else "Payment",
                "is_cod": method_key == "cod"
                or bool(order and order.payment_method == "cod"),
                "is_in_store": method_key in {"cash", "in_store"},
            }
        )

    for sale in db.session.scalars(
        db.select(WalkInSale)
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
        )
        .order_by(WalkInSale.created_at.desc(), WalkInSale.sale_id.desc())
    ).all():
        method_key = (sale.payment_method or "").strip().lower()
        rows.append(
            {
                "reference": sale.transaction_code,
                "reference_detail": "",
                "customer_name": sale.customer_label,
                "method": PAYMENT_METHOD_LABELS.get(
                    method_key,
                    method_key.replace("_", " ").title() or "Not specified",
                ),
                "amount": sale.total_amount,
                "status": "paid",
                "status_label": "Paid",
                "timestamp": _owner_local_time(sale.created_at),
                "order_id": None,
                "recorded_by": "Walk-in sale",
                "source_label": "In-store sale",
                "is_cod": False,
                "is_in_store": True,
            }
        )

    recordable_orders = []
    for order in outstanding_orders:
        remaining_amount = order.amount - paid_by_order.get(
            order.order_id,
            Decimal("0.00"),
        )
        if remaining_amount <= 0:
            continue
        recordable_orders.append(
            {
                "order": order,
                "remaining": remaining_amount,
            }
        )
        if order.order_id in awaiting_payment_order_ids:
            continue
        rows.append(
            {
                "reference": order.order_id,
                "reference_detail": "",
                "customer_name": order.customer_name,
                "method": PAYMENT_METHOD_LABELS.get(
                    order.payment_method,
                    order.payment_method.replace("_", " ").title(),
                ),
                "amount": remaining_amount,
                "status": "awaiting_payment",
                "status_label": "Awaiting payment",
                "timestamp": _owner_local_time(order.created_at),
                "order_id": order.order_id,
                "recorded_by": "Awaiting collection",
                "source_label": "Order balance",
                "is_cod": order.payment_method == "cod",
                "is_in_store": order.payment_method == "cash",
            }
        )

    rows.sort(
        key=lambda row: row["timestamp"] or datetime.min.replace(tzinfo=timezone.utc),
        reverse=True,
    )
    search_pattern = search_term.casefold()
    if search_pattern:
        matching_rows = [
            row
            for row in rows
            if any(
                search_pattern in str(value or "").casefold()
                for value in (
                    row["reference"],
                    row["reference_detail"],
                    row["customer_name"],
                    row["method"],
                    row["status_label"],
                )
            )
        ]
    else:
        matching_rows = rows

    tab_counts = {
        "all": len(matching_rows),
        "paid": sum(row["status"] in {"paid", "partial"} for row in matching_rows),
        "refunded": sum(
            row["status"] == "refunded" for row in matching_rows
        ),
        "awaiting_payment": sum(
            row["status"] == "awaiting_payment" for row in matching_rows
        ),
        "cod": sum(row["is_cod"] for row in matching_rows),
        "in_store": sum(row["is_in_store"] for row in matching_rows),
    }
    if status_filter == "paid":
        filtered_rows = [
            row for row in matching_rows if row["status"] in {"paid", "partial"}
        ]
    elif status_filter == "refunded":
        filtered_rows = [
            row for row in matching_rows if row["status"] == "refunded"
        ]
    elif status_filter == "awaiting_payment":
        filtered_rows = [
            row for row in matching_rows if row["status"] == "awaiting_payment"
        ]
    elif status_filter == "cod":
        filtered_rows = [row for row in matching_rows if row["is_cod"]]
    elif status_filter == "in_store":
        filtered_rows = [row for row in matching_rows if row["is_in_store"]]
    else:
        filtered_rows = matching_rows

    recent_collection = next(
        (
            row
            for row in filtered_rows
            if row["status"] in {"paid", "partial"}
            and row["source_label"] == "Order payment"
        ),
        None,
    )
    page_size = PAYMENT_PAGE_SIZE if show_all else PAYMENT_PREVIEW_SIZE
    total_pages = max(1, ceil(len(filtered_rows) / page_size))
    page = min(page, total_pages) if show_all else 1
    payment_rows = filtered_rows[
        (page - 1) * page_size : page * page_size
    ]

    collected_from_payments = db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.owner_id == owner_id,
            Payment.status.in_(("paid", "partial")),
            func.coalesce(Payment.paid_at, Payment.created_at) >= start_of_today,
            func.coalesce(Payment.paid_at, Payment.created_at) < start_of_tomorrow,
        )
    ) or Decimal("0.00")
    in_store_collections = db.session.scalar(
        db.select(func.coalesce(func.sum(WalkInSale.total_amount), 0)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_of_today,
            WalkInSale.created_at < start_of_tomorrow,
        )
    ) or Decimal("0.00")
    awaiting_unlinked_payments = db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.owner_id == owner_id,
            Payment.order_id.is_(None),
            Payment.status == "awaiting_payment",
        )
    ) or Decimal("0.00")
    awaiting_total = sum(
        (row["remaining"] for row in recordable_orders),
        Decimal("0.00"),
    ) + awaiting_unlinked_payments
    walk_in_today_count = db.session.scalar(
        db.select(func.count(WalkInSale.sale_id)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_of_today,
            WalkInSale.created_at < start_of_tomorrow,
        )
    ) or 0
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    selected_order_id = (form_values or {}).get("order_id", "")
    selected_order = next(
        (
            entry
            for entry in recordable_orders
            if entry["order"].order_id == selected_order_id
        ),
        recordable_orders[0] if recordable_orders else None,
    )
    values = dict(form_values or {})
    values.setdefault("order_id", selected_order["order"].order_id if selected_order else "")
    values.setdefault(
        "amount",
        f"{selected_order['remaining']:.2f}" if selected_order else "",
    )
    values.setdefault(
        "collection_method",
        selected_order["order"].payment_method
        if selected_order
        and selected_order["order"].payment_method in PAYMENT_METHOD_LABELS
        else "cash",
    )
    values.setdefault("payment_reference", "")

    return render_template(
        "staff/payments.html",
        current_year=now.year,
        store=store,
        search_term=search_term,
        status_filter=status_filter,
        status_tabs=(
            ("all", "All payments"),
            ("paid", "Paid"),
            ("refunded", "Refunded"),
            ("awaiting_payment", "Awaiting payment"),
            ("cod", "Cash on delivery"),
            ("in_store", "In-store"),
        ),
        tab_counts=tab_counts,
        payment_rows=payment_rows,
        filtered_payment_count=len(filtered_rows),
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=(
            list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
            if show_all and total_pages > 1
            else []
        ),
        record_open=record_open,
        form_values=values,
        recordable_orders=recordable_orders,
        selected_order=selected_order,
        collected_today=collected_from_payments + in_store_collections,
        awaiting_total=awaiting_total,
        in_store_collections=in_store_collections,
        walk_in_today_count=walk_in_today_count,
        recent_collection=recent_collection,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
        orders_count=db.session.scalar(
            db.select(func.count(Order.order_id)).where(Order.owner_id == owner_id)
        )
        or 0,
    )


@owner_bp.route("/payments", methods=["GET", "POST"])
@login_required
def payments():
    owner_id = _require_approved_store_staff("payments")
    search_term = request.values.get("q", "").strip()[:100]
    status_filter = request.values.get("status", "all").strip().lower()
    valid_status_filters = {
        "all",
        "paid",
        "refunded",
        "awaiting_payment",
        "cod",
        "in_store",
    }
    if status_filter not in valid_status_filters:
        abort(400)
    show_all = request.values.get("view") == "all"
    requested_page = max(1, request.values.get("page", 1, type=int) or 1)

    if request.method == "POST":
        if current_user.role == "staff":
            abort(403)
        order_id = request.form.get("order_id", "").strip()
        order_statement = db.select(Order).where(
                Order.order_id == order_id,
                Order.owner_id == owner_id,
            ).with_for_update()
        order = db.session.scalar(order_statement)
        if order is None:
            abort(404)

        collection_method = request.form.get("collection_method", "").strip().lower()
        payment_reference = request.form.get("payment_reference", "").strip()[:150]
        raw_amount = request.form.get("amount", "").strip()
        errors = []
        if order.order_status == "cancelled":
            errors.append("Payments cannot be recorded for cancelled orders.")
        if order.payment_method == "paymongo":
            errors.append("PayMongo payments are confirmed by the verified webhook.")
        if (
            order.payment_method == "cod"
            and order.fulfillment_method == "delivery"
        ):
            errors.append(
                "Record delivery COD from the assigned Driver, then verify remittance from the order details."
            )
        if order.payment_status not in {"awaiting_payment", "partial", "failed"}:
            errors.append("This order is already fully paid.")
        if collection_method not in PAYMENT_METHOD_LABELS:
            errors.append("Select a valid payment method.")
        try:
            amount = Decimal(raw_amount)
            if not amount.is_finite() or amount <= 0:
                errors.append("Enter a payment amount greater than zero.")
        except (InvalidOperation, ValueError):
            amount = Decimal("0.00")
            errors.append("Enter a valid payment amount.")

        amount_paid = db.session.scalar(
            db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.owner_id == owner_id,
                Payment.order_id == order.order_id,
                Payment.status.in_(("paid", "partial")),
            )
        ) or Decimal("0.00")
        remaining_amount = order.amount - amount_paid
        if remaining_amount <= 0:
            errors.append("This order has no outstanding balance.")
        elif amount > remaining_amount:
            errors.append("Payment amount cannot exceed the outstanding balance.")

        form_values = {
            "order_id": order.order_id,
            "collection_method": collection_method,
            "payment_reference": payment_reference,
            "amount": raw_amount,
        }
        if errors:
            flash(errors[0], "danger")
            return _render_payments_page(
                owner_id,
                status_filter=status_filter,
                search_term=search_term,
                show_all=show_all,
                page=requested_page,
                record_open=True,
                form_values=form_values,
            )

        payment_status = "paid" if amount == remaining_amount else "partial"
        recorded_at = datetime.now(timezone.utc)
        payment = Payment(
            owner_id=owner_id,
            reference_code=f"PAY-{uuid4().hex[:12].upper()}",
            order_id=order.order_id,
            customer_id=order.customer_id,
            customer_name=order.customer_name,
            collection_method=collection_method,
            amount=amount,
            status=payment_status,
            payment_reference=payment_reference or None,
            recorded_by_id=current_user.id,
            paid_at=recorded_at,
            created_at=recorded_at,
        )
        db.session.add(payment)
        previous_payment_status = order.payment_status
        order.payment_status = payment_status
        record_order_activity(
            order,
            "payment",
            actor_id=current_user.id,
            from_status=previous_payment_status,
            to_status=payment_status,
            note="Payment recorded by the store.",
        )
        status_changed = False
        if payment_status == "paid" and order.order_status == "to_process":
            previous_order_status = order.order_status
            order.order_status = "paid"
            record_order_activity(
                order,
                "status",
                actor_id=current_user.id,
                from_status=previous_order_status,
                to_status="paid",
            )
            status_changed = True
        db.session.commit()
        if payment_status == "paid":
            send_order_receipt(order, payment)
        if status_changed:
            notify_customer_order_status(order)
        flash(
            "Payment recorded. The order balance has been updated.",
            "success",
        )
        return redirect(
            url_for(
                "owner.payments",
                status=status_filter,
                q=search_term or None,
                view="all" if show_all else None,
            )
        )

    selected_order_id = request.args.get("order_id", "").strip()
    form_values = {"order_id": selected_order_id} if selected_order_id else None
    return _render_payments_page(
        owner_id,
        status_filter=status_filter,
        search_term=search_term,
        show_all=show_all,
        page=requested_page,
        record_open=request.args.get("record") == "1",
        form_values=form_values,
    )


def _next_order_status(order, delivery=None):
    if order.order_status == "to_process":
        return "processing"
    if order.order_status == "paid":
        return "processing"
    if order.order_status == "processing":
        return "preparing"
    if order.order_status == "preparing":
        return "ready_for_delivery"
    if (
        order.order_status == "ready_for_delivery"
        and order.fulfillment_method == "pickup"
    ):
        return "delivered"
    if order.order_status == "delivered":
        return (
            "completed"
            if order_completion_blocker(order, delivery) is None
            else None
        )
    return None


def _order_progress_steps(order):
    steps = [
        ("to_process", "To process"),
        ("paid", "Paid"),
        ("processing", "Processing"),
        ("preparing", "Preparing"),
        ("ready_for_delivery", "Ready for delivery"),
    ]
    if order.fulfillment_method == "delivery":
        steps.append(("out_for_delivery", "Out for delivery"))
    final_label = "Picked up" if order.fulfillment_method == "pickup" else "Delivered"
    steps.append(("delivered", final_label))
    steps.append(("completed", "Completed"))
    current_index = next(
        (
            index
            for index, (status, _) in enumerate(steps)
            if status == order.order_status
        ),
        -1,
    )
    return [
        {
            "label": label,
            "state": (
                "complete"
                if index < current_index
                or (
                    index == current_index
                    and order.order_status == "delivered"
                )
                else "current"
                if index == current_index
                else "upcoming"
            ),
        }
        for index, (_, label) in enumerate(steps)
    ]


@owner_bp.route(
    "/orders/<string:order_id>/view",
    methods=["GET", "POST"],
)
@login_required
def order_view(order_id):
    owner_id = _require_approved_store_staff("orders")
    order_statement = (
        db.select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.customer),
            selectinload(Order.disputes).selectinload(OrderDispute.evidence),
            selectinload(Order.disputes).joinedload(OrderDispute.customer),
            selectinload(Order.disputes).joinedload(OrderDispute.responded_by),
        )
        .where(
            Order.order_id == order_id,
            Order.owner_id == owner_id,
            *(
                [Order.assigned_staff_id == current_user.id]
                if current_user.role == "staff"
                else []
            ),
        )
    )
    if request.method == "POST":
        order_statement = order_statement.with_for_update()
    order = db.session.scalar(order_statement)
    if order is None:
        abort(404)

    delivery = db.session.scalar(
        db.select(Delivery)
        .options(
            joinedload(Delivery.driver),
            selectinload(Delivery.items),
        )
        .where(
            Delivery.order_id == order_id,
            Delivery.owner_id == owner_id,
        )
        .order_by(Delivery.created_at.desc(), Delivery.delivery_id.desc())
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
                CODCollection.order_id == order_id,
                CODCollection.owner_id == owner_id,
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

    if request.method == "POST":
        action = request.form.get("action", "")
        next_status = None
        success_message = ""
        status_changed = False
        notify_dispute_admin = False
        notify_dispute_customer = False
        receipt_payment = None
        feedback_category = "success"
        if action == "advance":
            next_status = _next_order_status(order, delivery)
            if next_status is None:
                if (
                    order.fulfillment_method == "delivery"
                    and order.order_status
                    in {"ready_for_delivery", "out_for_delivery"}
                ):
                    flash(
                        "Continue this delivery from Delivery coordination and the assigned driver's workspace.",
                        "info",
                    )
                elif order.order_status == "delivered":
                    flash(
                        order_completion_blocker(order, delivery)
                        or "This order cannot be completed yet.",
                        "info",
                    )
                else:
                    flash(
                        "This order cannot move to another status until its fulfillment method is set or its status changes.",
                        "warning",
                    )
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            if (
                order.payment_method == "paymongo"
                and order.payment_status != "paid"
            ):
                flash(
                    "Confirm the PayMongo payment before processing this order.",
                    "warning",
                )
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            if (
                next_status == "delivered"
                and order.payment_method in {"cod", "cash"}
                and order.payment_status != "paid"
            ):
                flash(
                    (
                        "Record the COD payment before completing this delivery."
                        if order.payment_method == "cod"
                        else "Record the in-store payment before completing this pickup."
                    ),
                    "warning",
                )
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            try:
                transition_order_status(
                    order,
                    next_status,
                    actor_id=current_user.id,
                )
            except ValueError:
                abort(400)
            if delivery and next_status in {"out_for_delivery", "delivered"}:
                delivery.status = next_status
                if next_status == "out_for_delivery":
                    dispatch_time = datetime.now(timezone.utc)
                    delivery.accepted_at = delivery.accepted_at or dispatch_time
                    delivery.started_at = delivery.started_at or dispatch_time
                else:
                    delivery.delivered_at = datetime.now(timezone.utc)
                _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = f"Order moved to {ORDER_STATUS_LABELS[next_status].lower()}."
            status_changed = True
        elif action == "cancel":
            if current_user.role != UserRole.OWNER.value:
                abort(403)
            if order.order_status not in {"to_process", "preparing"}:
                flash(
                    "Only orders that are to process or preparing can be cancelled.",
                    "warning",
                )
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            if not _cancel_order_and_restore_stock(order):
                flash(
                    "This order could not be safely cancelled. A PayMongo payment may still be active, or the order may already have changed.",
                    "warning",
                )
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            if delivery and delivery.status != "delivered":
                delivery.status = "cancelled"
                _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = "Order cancelled."
        elif action == "set_fulfillment":
            fulfillment_method = request.form.get("fulfillment_method", "").strip()
            if (
                order.fulfillment_method is not None
                or order.order_status
                not in {"to_process", "paid", "processing", "preparing"}
                or fulfillment_method not in {"delivery", "pickup"}
            ):
                abort(400)
            order.fulfillment_method = fulfillment_method
            success_message = "Fulfillment method saved."
        elif action == "assign_staff":
            if current_user.role != UserRole.OWNER.value:
                abort(403)
            raw_staff_id = request.form.get("staff_id", "").strip()
            staff = None
            if raw_staff_id:
                if not raw_staff_id.isdecimal():
                    abort(400)
                staff = db.session.scalar(
                    db.select(User).where(
                        User.id == int(raw_staff_id),
                        User.owner_id == owner_id,
                        User.role == UserRole.STAFF.value,
                        User.account_status == AccountStatus.APPROVED.value,
                        User.is_active.is_(True),
                    )
                )
                if (
                    staff is None
                    or not team_permissions_for(staff).get("orders", False)
                ):
                    flash(
                        "Choose an active staff member with order access.",
                        "warning",
                    )
                    return redirect(
                        url_for("owner.order_view", order_id=order.order_id)
                    )
            previous_id = order.assigned_staff_id
            next_staff_id = staff.id if staff else None
            if previous_id != next_staff_id:
                order.assigned_staff = staff
                record_order_activity(
                    order,
                    "assignment",
                    actor_id=current_user.id,
                    assigned_staff_id=next_staff_id or previous_id,
                    note=(
                        f"Assigned to {staff.full_name}."
                        if staff
                        else "Order unassigned."
                    ),
                )
            success_message = "Staff assignment updated."
        elif action == "verify_cod_remittance":
            if current_user.role != UserRole.OWNER.value:
                abort(403)
            if (
                order.payment_method != "cod"
                or order.order_status != "delivered"
                or order.payment_status == "paid"
                or delivery is None
                or delivery.status != "delivered"
                or cod_collection is None
                or cod_collection.status == "verified"
            ):
                abort(400)
            try:
                remitted_amount = Decimal(
                    request.form.get("remitted_amount", "").strip()
                )
            except (InvalidOperation, ValueError):
                flash("Enter the amount received from the driver.", "warning")
                return redirect(
                    url_for("owner.order_view", order_id=order.order_id)
                )
            remittance_reference = request.form.get(
                "remittance_reference",
                "",
            ).strip()
            discrepancy_note = request.form.get("discrepancy_note", "").strip()
            if (
                not remitted_amount.is_finite()
                or remitted_amount < 0
                or remitted_amount
                != remitted_amount.quantize(Decimal("0.01"))
                or len(remittance_reference) > 150
                or len(discrepancy_note) > 1000
            ):
                flash("Enter valid remittance details.", "warning")
                return redirect(
                    url_for("owner.order_view", order_id=order.order_id)
                )
            if remitted_amount != cod_collection.expected_amount:
                cod_collection.remitted_amount = remitted_amount
                cod_collection.remittance_reference = remittance_reference or None
                cod_collection.status = "disputed"
                cod_collection.discrepancy_note = (
                    discrepancy_note
                    or "Remitted amount does not match the outstanding order balance."
                )
                record_order_activity(
                    order,
                    "note",
                    actor_id=current_user.id,
                    note=(
                        f"COD remittance discrepancy: received "
                        f"₱{remitted_amount:,.2f}; expected "
                        f"₱{cod_collection.expected_amount:,.2f}."
                    ),
                )
                order.updated_at = datetime.now(timezone.utc)
                success_message = (
                    "Remittance discrepancy recorded. Payment remains unverified."
                )
                feedback_category = "warning"
            else:
                if (
                    cod_collection.collected_amount
                    != cod_collection.expected_amount
                    and not discrepancy_note
                ):
                    flash(
                        "Add a note explaining how the collection discrepancy was resolved.",
                        "warning",
                    )
                    return redirect(
                        url_for("owner.order_view", order_id=order.order_id)
                    )
                recorded_at = datetime.now(timezone.utc)
                previous_payment_status = order.payment_status
                payment = Payment(
                    owner_id=owner_id,
                    reference_code=f"PAY-{uuid4().hex[:12].upper()}",
                    order_id=order.order_id,
                    customer_id=order.customer_id,
                    customer_name=order.customer_name,
                    collection_method="cod",
                    amount=cod_collection.expected_amount,
                    status="paid",
                    payment_reference=remittance_reference or None,
                    recorded_by_id=current_user.id,
                    paid_at=recorded_at,
                    created_at=recorded_at,
                )
                db.session.add(payment)
                order.payment_status = "paid"
                cod_collection.remitted_amount = remitted_amount
                cod_collection.remittance_reference = remittance_reference or None
                cod_collection.status = "verified"
                cod_collection.discrepancy_note = discrepancy_note or None
                cod_collection.verified_by_id = current_user.id
                cod_collection.verified_at = recorded_at
                record_order_activity(
                    order,
                    "payment",
                    actor_id=current_user.id,
                    from_status=previous_payment_status,
                    to_status="paid",
                    note="Owner verified COD remittance.",
                )
                record_order_activity(
                    order,
                    "note",
                    actor_id=current_user.id,
                    note=(
                        f"COD remittance of ₱{remitted_amount:,.2f} verified"
                        + (
                            f". Resolution: {discrepancy_note}"
                            if discrepancy_note
                            else "."
                        )
                    ),
                )
                receipt_payment = payment
                status_changed = complete_order_if_ready(
                    order,
                    delivery,
                    actor_id=current_user.id,
                )
                success_message = (
                    "COD remittance verified and the order completed."
                    if status_changed
                    else "COD remittance verified. Payment is now marked paid."
                )
        elif action == "dispute_response":
            if current_user.role != UserRole.OWNER.value:
                abort(403)
            dispute_id = request.form.get("dispute_id", "").strip()
            if not dispute_id.isdecimal():
                abort(400)
            dispute = db.session.scalar(
                db.select(OrderDispute)
                .where(
                    OrderDispute.dispute_id == int(dispute_id),
                    OrderDispute.order_id == order.order_id,
                    OrderDispute.owner_id == owner_id,
                )
                .with_for_update()
            )
            if dispute is None:
                abort(404)
            if dispute.status == "resolved":
                abort(400)
            response_text = request.form.get("owner_response", "").strip()
            dispute_action = request.form.get("dispute_action", "").strip()
            if (
                dispute_action not in {"respond", "resolve", "escalate"}
                or len(response_text) > 3000
                or (dispute_action in {"respond", "resolve"} and not response_text)
            ):
                flash("Enter a response of up to 3,000 characters.", "warning")
                return redirect(
                    url_for("owner.order_view", order_id=order.order_id)
                )
            now = datetime.now(timezone.utc)
            if response_text:
                dispute.owner_response = response_text
                dispute.responded_by_id = current_user.id
                dispute.responded_at = now
            if dispute_action == "resolve":
                dispute.status = "resolved"
                dispute.resolution = response_text
                dispute.resolved_by_id = current_user.id
                dispute.resolved_at = now
                status_changed = complete_order_if_ready(
                    order,
                    delivery,
                    actor_id=current_user.id,
                )
                success_message = (
                    "Customer dispute resolved and the order completed."
                    if status_changed
                    else "Customer dispute resolved."
                )
            elif dispute_action == "escalate":
                if dispute.status == "escalated":
                    flash("This dispute has already been escalated.", "info")
                    return redirect(
                        url_for("owner.order_view", order_id=order.order_id)
                    )
                dispute.status = "escalated"
                dispute.escalated_by_id = current_user.id
                dispute.escalated_at = now
                notify_dispute_admin = True
                success_message = "Dispute escalated to Marketplace Admin."
            else:
                success_message = "Response sent to the customer."
            order.updated_at = now
            record_order_activity(
                order,
                "note",
                actor_id=current_user.id,
                note=(
                    {
                        "respond": f"Owner responded to dispute #{dispute.dispute_id}.",
                        "resolve": f"Owner resolved dispute #{dispute.dispute_id}.",
                        "escalate": (
                            f"Dispute #{dispute.dispute_id} escalated to Marketplace Admin."
                        ),
                    }[dispute_action]
                ),
            )
            notify_dispute_customer = True
        elif action == "add_note":
            note = request.form.get("note", "").strip()
            if not note or len(note) > 2000:
                flash("Enter an internal note up to 2,000 characters.", "warning")
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            record_order_activity(
                order,
                "note",
                actor_id=current_user.id,
                note=note,
            )
            success_message = "Internal note added."
        elif action == "refund":
            if (
                current_user.role == "staff"
                and not team_permissions_for(current_user).get("refunds", False)
            ):
                abort(403)
            if order.order_status != "cancelled":
                flash("Cancel the order before processing its refund.", "warning")
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            payment = db.session.scalar(
                db.select(Payment)
                .where(
                    Payment.order_id == order.order_id,
                    Payment.owner_id == owner_id,
                )
                .order_by(Payment.created_at.desc(), Payment.payment_id.desc())
                .limit(1)
                .with_for_update()
            )
            if payment is None or payment.status != "paid":
                flash("There is no fully paid transaction to refund.", "warning")
                return redirect(url_for("owner.order_view", order_id=order.order_id))
            if order.payment_method == "paymongo":
                mode = current_app.config.get("PAYMONGO_MODE", "test")
                secret_key = current_app.config.get("PAYMONGO_SECRET_KEY", "")
                expected_prefix = "sk_live_" if mode == "live" else "sk_test_"
                if (
                    mode not in {"test", "live"}
                    or not isinstance(secret_key, str)
                    or not secret_key.startswith(expected_prefix)
                    or payment.provider_livemode is not (mode == "live")
                    or payment.provider_refund_status == "pending"
                ):
                    flash("PayMongo refund configuration or state is invalid.", "danger")
                    return redirect(url_for("owner.order_view", order_id=order.order_id))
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
                    return redirect(url_for("owner.order_view", order_id=order.order_id))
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
                    return redirect(url_for("owner.order_view", order_id=order.order_id))
                success_message = "Refund recorded."
                status_changed = True
        else:
            abort(400)

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Order update failed | owner_id=%s order_id=%s action=%s",
                owner_id,
                order_id,
                action,
            )
            raise
        flash(success_message, feedback_category)
        if action in {"advance", "cancel"} or (
            action == "refund" and status_changed
        ) or (action in {"verify_cod_remittance", "dispute_response"} and status_changed):
            notify_customer_order_status(order)
        if receipt_payment is not None:
            send_order_receipt(order, receipt_payment)
        if notify_dispute_customer:
            notify_customer_dispute_update(dispute)
        if notify_dispute_admin:
            notify_admin_order_dispute(
                dispute,
                url_for(
                    "admin.order_detail",
                    order_id=order.order_id,
                    _external=True,
                ),
            )
        return redirect(url_for("owner.order_view", order_id=order.order_id))

    now = _owner_local_time(datetime.now(timezone.utc))
    created_at = _owner_local_time(order.created_at)
    next_status = _next_order_status(order, delivery)
    activity_rows = [
        {
            "activity": activity,
            "time_label": (
                _owner_local_time(activity.created_at).strftime(
                    "%d %b %Y, %I:%M %p"
                )
                if activity.created_at
                else "—"
            ),
        }
        for activity in order.activities
    ]
    action_labels = {
        "processing": "Start processing",
        "preparing": "Start preparing",
        "ready_for_delivery": "Mark ready",
        "out_for_delivery": "Mark out for delivery",
        "delivered": (
            "Complete pickup"
            if order.fulfillment_method == "pickup"
            else "Mark as delivered"
        ),
        "completed": "Complete order",
    }
    payment_labels = {
        "awaiting_payment": "Awaiting payment",
        "paid": "Paid",
        "partial": "Partially paid",
        "failed": "Payment failed",
        "refunded": "Refunded",
    }
    payment_record = db.session.scalar(
        db.select(Payment)
        .where(Payment.order_id == order.order_id)
        .order_by(Payment.created_at.desc(), Payment.payment_id.desc())
        .limit(1)
    )
    store_details = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    assignable_staff = []
    if current_user.role == UserRole.OWNER.value:
        staff_members = db.session.scalars(
            db.select(User)
            .where(
                User.owner_id == owner_id,
                User.role == UserRole.STAFF.value,
                User.account_status == AccountStatus.APPROVED.value,
                User.is_active.is_(True),
            )
            .order_by(User.first_name, User.last_name)
        ).all()
        assignable_staff = [
            member
            for member in staff_members
            if team_permissions_for(member).get("orders", False)
        ]
    can_refund = (
        order.order_status == "cancelled"
        and payment_record is not None
        and payment_record.status == "paid"
        and (
            current_user.role == "owner"
            or team_permissions_for(current_user).get("refunds", False)
        )
    )
    return render_template(
        "staff/order_view.html",
        current_year=now.year,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
        orders_count=db.session.scalar(
            db.select(func.count(Order.order_id)).where(
                Order.owner_id == owner_id,
                *(
                    [Order.assigned_staff_id == current_user.id]
                    if current_user.role == "staff"
                    else []
                ),
            )
        )
        or 0,
        order=order,
        delivery=delivery,
        cod_collection=cod_collection,
        disputes=order.disputes,
        has_open_dispute=any(
            dispute.status in {"open", "escalated"}
            for dispute in order.disputes
        ),
        status_label=ORDER_STATUS_LABELS.get(order.order_status, "Unknown"),
        payment_label=payment_labels.get(order.payment_status, "Unknown"),
        fulfillment_label={
            "delivery": "Delivery",
            "pickup": "Pickup",
        }.get(order.fulfillment_method, "Not set"),
        created_at_label=created_at.strftime("%d %b %Y, %I:%M %p").lstrip("0")
        if created_at
        else "—",
        progress_steps=_order_progress_steps(order),
        next_action=action_labels.get(next_status),
        can_cancel=(
            current_user.role == UserRole.OWNER.value
            and order.order_status in {"to_process", "preparing"}
        ),
        activity_rows=activity_rows,
        payment_record=payment_record,
        store_details=store_details,
        can_refund=can_refund,
        can_verify_cod_remittance=(
            current_user.role == UserRole.OWNER.value
            and cod_collection is not None
            and cod_collection.status != "verified"
            and order.order_status == "delivered"
        ),
        assignable_staff=assignable_staff,
        can_assign_staff=current_user.role == UserRole.OWNER.value,
        completion_blocker=order_completion_blocker(order, delivery),
        can_confirm_delivery=(
            current_user.role == UserRole.OWNER.value
            and delivery is not None
            and delivery.status == "delivered"
        ),
        can_manage_delivery=(
            current_user.role == "owner"
            or team_permissions_for(current_user).get(
                "delivery_coordinations",
                False,
            )
        ),
        needs_fulfillment=(
            order.fulfillment_method is None
            and order.order_status
            in {"to_process", "paid", "processing", "preparing"}
        ),
        assigned_staff=order.assigned_staff,
        can_manage_order_permissions=current_user.role == "owner",
        order_contact=(
            delivery.contact_number
            if delivery and delivery.contact_number
            else order.customer_contact_number
            if order.customer_contact_number
            else order.customer.phone
            if order.customer and order.customer.phone
            else "—"
        ),
    )


@owner_bp.get("/orders/<string:order_id>/receipt")
@login_required
def order_receipt(order_id):
    owner_id = _require_approved_store_staff("orders")
    order = db.session.scalar(
        db.select(Order)
        .options(selectinload(Order.items))
        .where(
            Order.order_id == order_id,
            Order.owner_id == owner_id,
            *(
                [Order.assigned_staff_id == current_user.id]
                if current_user.role == UserRole.STAFF.value
                else []
            ),
        )
    )
    if order is None:
        abort(404)
    payment = db.session.scalar(
        db.select(Payment)
        .where(Payment.order_id == order.order_id, Payment.owner_id == owner_id)
        .order_by(Payment.created_at.desc(), Payment.payment_id.desc())
        .limit(1)
    )
    store_details = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    if payment is None or payment.status not in {"paid", "refunded"} or store_details is None:
        abort(404)
    return render_template(
        "emails/order_receipt.html",
        order=order,
        payment=payment,
        store_details=store_details,
    )


@owner_bp.get("/orders/<string:order_id>/delivery-proof")
@login_required
def owner_order_delivery_proof(order_id):
    owner_id = _require_approved_store_staff("orders")
    delivery = db.session.scalar(
        db.select(Delivery)
        .join(Order, Order.order_id == Delivery.order_id)
        .where(
            Order.order_id == order_id,
            Order.owner_id == owner_id,
            Delivery.owner_id == owner_id,
            *(
                [Order.assigned_staff_id == current_user.id]
                if current_user.role == UserRole.STAFF.value
                else []
            ),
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


@owner_bp.get(
    "/orders/<string:order_id>/disputes/<int:dispute_id>/evidence/<int:evidence_id>"
)
@login_required
def owner_order_dispute_evidence(order_id, dispute_id, evidence_id):
    owner_id = _require_approved_store_staff("orders")
    evidence = db.session.scalar(
        db.select(OrderDisputeEvidence)
        .join(OrderDispute)
        .join(Order, Order.order_id == OrderDispute.order_id)
        .where(
            OrderDispute.dispute_id == dispute_id,
            OrderDispute.order_id == order_id,
            OrderDispute.owner_id == owner_id,
            Order.owner_id == owner_id,
            OrderDisputeEvidence.evidence_id == evidence_id,
            *(
                [Order.assigned_staff_id == current_user.id]
                if current_user.role == UserRole.STAFF.value
                else []
            ),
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
