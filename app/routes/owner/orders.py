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


@owner_bp.get("/orders")
@login_required
def orders():
    owner_id = _require_approved_store_staff("orders")
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "all").strip().lower()
    status_tabs = (
        ("all", "All orders"),
        ("to_process", "To process"),
        ("preparing", "Preparing"),
        ("out_for_delivery", "Delivery"),
        ("delivered", "Completed"),
        ("cancelled", "Cancelled"),
    )
    valid_status_filters = {status for status, _ in status_tabs}
    if status_filter not in valid_status_filters:
        abort(400)

    show_all = request.args.get("view") == "all"
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    order_status_counts = dict(
        db.session.execute(
            db.select(Order.order_status, func.count(Order.order_id))
            .where(Order.owner_id == owner_id)
            .group_by(Order.order_status)
        ).all()
    )
    order_count = sum(order_status_counts.values())
    tab_counts = {
        "all": order_count,
        "to_process": order_status_counts.get("to_process", 0),
        "preparing": order_status_counts.get("preparing", 0),
        "out_for_delivery": order_status_counts.get("out_for_delivery", 0),
        "delivered": order_status_counts.get("delivered", 0),
        "cancelled": order_status_counts.get("cancelled", 0),
    }

    order_filters = [Order.owner_id == owner_id]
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

    filtered_order_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(*order_filters)
    ) or 0
    page_size = ORDER_PAGE_SIZE if show_all else ORDER_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_order_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    order_records = db.session.scalars(
        db.select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product)
        )
        .where(*order_filters)
        .order_by(Order.created_at.desc(), Order.order_id.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    order_rows = [
        {
            "order": order,
            "status_label": ORDER_STATUS_LABELS.get(order.order_status, "Unknown"),
            "first_item": order.items[0] if order.items else None,
            "fulfillment_label": {
                "delivery": "Delivery",
                "pickup": "Pickup",
            }.get(order.fulfillment_method, "Not set"),
        }
        for order in order_records
    ]

    now = _owner_local_time(datetime.now(timezone.utc))
    recent_orders = db.session.scalars(
        db.select(Order)
        .where(Order.owner_id == owner_id)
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
    valid_status_filters = {"all", "paid", "awaiting_payment", "cod", "in_store"}
    if status_filter not in valid_status_filters:
        abort(400)
    show_all = request.values.get("view") == "all"
    requested_page = max(1, request.values.get("page", 1, type=int) or 1)

    if request.method == "POST":
        order_id = request.form.get("order_id", "").strip()
        order = db.session.scalar(
            db.select(Order).where(
                Order.order_id == order_id,
                Order.owner_id == owner_id,
            )
        )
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
        db.session.add(
            Payment(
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
        )
        order.payment_status = payment_status
        db.session.commit()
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


def _next_order_status(order):
    if order.order_status == "to_process":
        return "preparing"
    if (
        order.order_status == "preparing"
        and order.fulfillment_method == "pickup"
    ):
        return "delivered"
    return None


def _order_progress_steps(order):
    steps = [
        ("to_process", "To process"),
        ("preparing", "Preparing"),
    ]
    if order.fulfillment_method == "delivery":
        steps.append(("out_for_delivery", "Out for delivery"))
    final_label = "Picked up" if order.fulfillment_method == "pickup" else "Completed"
    steps.append(("delivered", final_label))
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
    order = db.session.scalar(
        db.select(Order)
        .options(
            selectinload(Order.items).selectinload(OrderItem.product),
            selectinload(Order.customer),
        )
        .where(
            Order.order_id == order_id,
            Order.owner_id == owner_id,
        )
    )
    if order is None:
        abort(404)

    delivery = db.session.scalar(
        db.select(Delivery)
        .where(
            Delivery.order_id == order_id,
            Delivery.owner_id == owner_id,
        )
        .order_by(Delivery.created_at.desc(), Delivery.delivery_id.desc())
        .limit(1)
    )

    if request.method == "POST":
        action = request.form.get("action", "")
        next_status = None
        success_message = ""
        if action == "advance":
            next_status = _next_order_status(order)
            if next_status is None:
                if (
                    order.fulfillment_method == "delivery"
                    and order.order_status in {"preparing", "out_for_delivery"}
                ):
                    flash(
                        "Continue this delivery from Delivery coordination and the assigned driver's workspace.",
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
            order.order_status = next_status
            if delivery and next_status in {"out_for_delivery", "delivered"}:
                delivery.status = next_status
                if next_status == "out_for_delivery":
                    dispatch_time = datetime.now(timezone.utc)
                    delivery.accepted_at = delivery.accepted_at or dispatch_time
                    delivery.started_at = delivery.started_at or dispatch_time
                else:
                    delivery.delivered_at = datetime.now(timezone.utc)
                _refresh_delivery_driver(owner_id, delivery.driver_id)
            success_message = (
                "Order marked as completed."
                if next_status == "delivered"
                else f"Order moved to {ORDER_STATUS_LABELS[next_status].lower()}."
            )
        elif action == "cancel":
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
                or order.order_status not in {"to_process", "preparing"}
                or fulfillment_method not in {"delivery", "pickup"}
            ):
                abort(400)
            order.fulfillment_method = fulfillment_method
            success_message = "Fulfillment method saved."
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
        flash(success_message, "success")
        return redirect(url_for("owner.order_view", order_id=order.order_id))

    now = _owner_local_time(datetime.now(timezone.utc))
    created_at = _owner_local_time(order.created_at)
    next_status = _next_order_status(order)
    action_labels = {
        "preparing": "Start processing",
        "out_for_delivery": "Mark out for delivery",
        "delivered": (
            "Complete pickup"
            if order.fulfillment_method == "pickup"
            else "Mark as delivered"
        ),
    }
    payment_labels = {
        "awaiting_payment": "Awaiting payment",
        "paid": "Paid",
        "partial": "Partially paid",
        "failed": "Payment failed",
    }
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
            db.select(func.count(Order.order_id)).where(Order.owner_id == owner_id)
        )
        or 0,
        order=order,
        delivery=delivery,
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
        can_cancel=order.order_status in {"to_process", "preparing"},
        can_manage_delivery=(
            current_user.role == "owner"
            or team_permissions_for(current_user).get(
                "delivery_coordinations",
                False,
            )
        ),
        needs_fulfillment=(
            order.fulfillment_method is None
            and order.order_status in {"to_process", "preparing"}
        ),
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
