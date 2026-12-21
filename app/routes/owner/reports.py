from app.routes.owner import (
    REPORT_TIMEZONE,
    UTC,
    Decimal,
    Order,
    OrderItem,
    Payment,
    Product,
    StockMovement,
    StringIO,
    WalkInSale,
    WalkInSaleItem,
    _owner_layout_context,
    _owner_local_time,
    _require_approved_owner,
    _sum_sales,
    abort,
    case,
    csv,
    current_app,
    date,
    datetime,
    datetime_time,
    db,
    func,
    login_required,
    owner_bp,
    render_template,
    request,
    timedelta,
)


def _owner_report_period():
    period = request.args.get("period", "this_month").strip().lower()
    now = _owner_local_time(datetime.now(UTC))
    today = now.date()
    if period == "this_month":
        start_date = date(today.year, today.month, 1)
        end_date = today
    elif period == "last_month":
        end_date = date(today.year, today.month, 1) - timedelta(days=1)
        start_date = date(end_date.year, end_date.month, 1)
    elif period == "custom":
        try:
            start_date = date.fromisoformat(request.args.get("from_date", ""))
            end_date = date.fromisoformat(request.args.get("to_date", ""))
        except ValueError:
            abort(400)
        if end_date < start_date or (end_date - start_date).days > 365:
            abort(400)
    else:
        abort(400)

    start_at = datetime.combine(
        start_date,
        datetime_time.min,
        tzinfo=REPORT_TIMEZONE,
    ).astimezone(UTC)
    end_at = datetime.combine(
        end_date + timedelta(days=1),
        datetime_time.min,
        tzinfo=REPORT_TIMEZONE,
    ).astimezone(UTC)
    return period, start_date, end_date, start_at, end_at


def _report_csv_text(value):
    text = str(value or "")
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _owner_report_data(owner_id, start_date, end_date, start_at, end_at, search_term):
    walk_in_revenue = db.session.scalar(
        db.select(func.coalesce(func.sum(WalkInSale.total_amount), 0)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_at,
            WalkInSale.created_at < end_at,
        )
    ) or Decimal("0.00")
    payment_at = func.coalesce(Payment.paid_at, Payment.created_at)
    online_payment_filters = (
        Payment.owner_id == owner_id,
        Payment.order_id.is_not(None),
        Payment.status.in_(("paid", "partial")),
        payment_at >= start_at,
        payment_at < end_at,
    )
    online_revenue = db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            *online_payment_filters
        )
    ) or Decimal("0.00")
    revenue_total = Decimal(str(walk_in_revenue + online_revenue)).quantize(
        Decimal("0.01")
    )
    walk_in_count = db.session.scalar(
        db.select(func.count(WalkInSale.sale_id)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_at,
            WalkInSale.created_at < end_at,
        )
    ) or 0
    online_order_count = db.session.scalar(
        db.select(func.count(func.distinct(Payment.order_id))).where(
            *online_payment_filters
        )
    ) or 0

    online_order_ids = (
        db.select(Payment.order_id)
        .where(*online_payment_filters)
        .distinct()
    )
    walk_in_product_rows = db.session.execute(
        db.select(
            WalkInSaleItem.product_name,
            WalkInSaleItem.unit,
            func.sum(WalkInSaleItem.quantity),
            func.sum(WalkInSaleItem.line_total),
        )
        .join(WalkInSale, WalkInSaleItem.sale_id == WalkInSale.sale_id)
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start_at,
            WalkInSale.created_at < end_at,
        )
        .group_by(
            WalkInSaleItem.product_name,
            WalkInSaleItem.unit,
        )
    ).all()
    online_product_rows = db.session.execute(
        db.select(
            OrderItem.product_name,
            OrderItem.unit,
            func.sum(OrderItem.quantity),
            func.sum(OrderItem.line_total),
        )
        .join(Order, OrderItem.order_id == Order.order_id)
        .where(
            Order.owner_id == owner_id,
            OrderItem.order_id.in_(online_order_ids),
        )
        .group_by(
            OrderItem.product_name,
            OrderItem.unit,
        )
    ).all()
    product_totals = {}
    for product_name, unit, quantity, line_total in (
        walk_in_product_rows + online_product_rows
    ):
        key = (product_name, unit)
        product = product_totals.setdefault(
            key,
            {
                "product_name": product_name,
                "unit": unit,
                "units_sold": 0,
                "revenue": Decimal("0.00"),
            },
        )
        product["units_sold"] += int(quantity or 0)
        product["revenue"] += Decimal(str(line_total or 0))

    product_revenue_total = sum(
        (product["revenue"] for product in product_totals.values()),
        Decimal("0.00"),
    )
    all_product_rows = sorted(
        product_totals.values(),
        key=lambda product: (
            product["units_sold"],
            product["revenue"],
            product["product_name"].casefold(),
        ),
        reverse=True,
    )
    total_units_sold = sum(
        product["units_sold"] for product in all_product_rows
    )
    for product in all_product_rows:
        product["share"] = (
            (product["revenue"] / product_revenue_total * Decimal(100)).quantize(
                Decimal("0.1")
            )
            if product_revenue_total
            else Decimal("0.0")
        )
    product_rows = all_product_rows
    if search_term:
        normalized_search = search_term.casefold()
        product_rows = [
            product
            for product in all_product_rows
            if normalized_search in product["product_name"].casefold()
        ]

    order_period_filter = (
        Order.owner_id == owner_id,
        Order.created_at >= start_at,
        Order.created_at < end_at,
    )
    eligible_orders = db.session.scalar(
        db.select(func.count(Order.order_id)).where(
            *order_period_filter,
            Order.order_status != "cancelled",
        )
    ) or 0
    completed_orders = db.session.scalar(
        db.select(func.count(Order.order_id)).where(
            *order_period_filter,
            Order.order_status.in_(("delivered", "completed")),
        )
    ) or 0
    completion_rate = (
        round(completed_orders / eligible_orders * 100, 1)
        if eligible_orders
        else 0
    )

    stock_received = db.session.scalar(
        db.select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            StockMovement.quantity_change > 0,
                            StockMovement.quantity_change,
                        ),
                        else_=0,
                    )
                ),
                0,
            )
        )
        .join(Product, StockMovement.product_id == Product.product_id)
        .where(
            Product.owner_id == owner_id,
            StockMovement.created_at >= start_at,
            StockMovement.created_at < end_at,
        )
    ) or 0
    stock_reduced = db.session.scalar(
        db.select(
            func.coalesce(
                func.sum(
                    case(
                        (
                            StockMovement.quantity_change < 0,
                            -StockMovement.quantity_change,
                        ),
                        else_=0,
                    )
                ),
                0,
            )
        )
        .join(Product, StockMovement.product_id == Product.product_id)
        .where(
            Product.owner_id == owner_id,
            StockMovement.created_at >= start_at,
            StockMovement.created_at < end_at,
        )
    ) or 0
    closing_stock = db.session.scalar(
        db.select(func.coalesce(func.sum(Product.stock_quantity), 0)).where(
            Product.owner_id == owner_id
        )
    ) or 0

    weekly_sales = []
    bucket_start = start_date
    week_index = 0
    while bucket_start <= end_date:
        bucket_end = min(
            end_date + timedelta(days=1),
            bucket_start + timedelta(days=7 - bucket_start.weekday()),
        )
        bucket_start_at = datetime.combine(
            bucket_start,
            datetime_time.min,
            tzinfo=REPORT_TIMEZONE,
        ).astimezone(UTC)
        bucket_end_at = datetime.combine(
            bucket_end,
            datetime_time.min,
            tzinfo=REPORT_TIMEZONE,
        ).astimezone(UTC)
        amount = _sum_sales(owner_id, bucket_start_at, bucket_end_at)
        weekly_sales.append(
            {
                "label": f"Week {week_index + 1}",
                "start_date": bucket_start,
                "end_date": bucket_end - timedelta(days=1),
                "amount": Decimal(str(amount or 0)).quantize(Decimal("0.01")),
            }
        )
        bucket_start = bucket_end
        week_index += 1

    chart_max = max(
        (week["amount"] for week in weekly_sales),
        default=Decimal("0.00"),
    )
    for week in weekly_sales:
        week["height"] = (
            round(float(week["amount"]) / float(chart_max) * 100)
            if chart_max
            else 0
        )

    period_length = end_at - start_at
    previous_revenue = _sum_sales(
        owner_id,
        start_at - period_length,
        start_at,
    )
    previous_revenue = Decimal(str(previous_revenue or 0)).quantize(
        Decimal("0.01")
    )
    revenue_change = (
        ((revenue_total - previous_revenue) / previous_revenue * Decimal(100)).quantize(
            Decimal("0.1")
        )
        if previous_revenue
        else None
    )
    total_transactions = int(walk_in_count) + int(online_order_count)
    channels = [
        {
            "label": "Walk-in sales",
            "amount": walk_in_revenue,
            "transactions": int(walk_in_count),
            "share": (
                (Decimal(str(walk_in_revenue)) / revenue_total * Decimal(100)).quantize(
                    Decimal("0.1")
                )
                if revenue_total
                else Decimal("0.0")
            ),
        },
        {
            "label": "Online orders",
            "amount": online_revenue,
            "transactions": int(online_order_count),
            "share": (
                (Decimal(str(online_revenue)) / revenue_total * Decimal(100)).quantize(
                    Decimal("0.1")
                )
                if revenue_total
                else Decimal("0.0")
            ),
        },
    ]
    return {
        "period_label": f"{start_date:%d %b} – {end_date:%d %b %Y}",
        "revenue_total": revenue_total,
        "revenue_change": revenue_change,
        "completed_transactions": total_transactions,
        "walk_in_count": int(walk_in_count),
        "online_order_count": int(online_order_count),
        "total_units_sold": total_units_sold,
        "completed_orders": int(completed_orders),
        "eligible_orders": int(eligible_orders),
        "completion_rate": completion_rate,
        "weekly_sales": weekly_sales,
        "chart_max": chart_max,
        "channels": channels,
        "top_products": product_rows[:5],
        "product_rows": product_rows,
        "product_revenue_total": product_revenue_total,
        "stock_received": int(stock_received),
        "stock_reduced": int(stock_reduced),
        "closing_stock": int(closing_stock),
    }


@owner_bp.get("/reports")
@login_required
def reports():
    owner_id = _require_approved_owner()
    period, start_date, end_date, start_at, end_at = _owner_report_period()
    search_term = request.args.get("q", "").strip()[:100]
    report_data = _owner_report_data(
        owner_id,
        start_date,
        end_date,
        start_at,
        end_at,
        search_term,
    )
    return render_template(
        "owner/reports.html",
        **_owner_layout_context(owner_id),
        report_data=report_data,
        selected_period=period,
        start_date=start_date,
        end_date=end_date,
        search_term=search_term,
    )


@owner_bp.get("/reports/export")
@login_required
def report_export():
    owner_id = _require_approved_owner()
    _period, start_date, end_date, start_at, end_at = _owner_report_period()
    search_term = request.args.get("q", "").strip()[:100]
    report_data = _owner_report_data(
        owner_id,
        start_date,
        end_date,
        start_at,
        end_at,
        search_term,
    )
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["BuildCompare owner report", report_data["period_label"]])
    writer.writerow([])
    writer.writerow(["Summary", "Value"])
    writer.writerow(["Sales revenue", report_data["revenue_total"]])
    writer.writerow(["Completed transactions", report_data["completed_transactions"]])
    writer.writerow(["Units sold", report_data["total_units_sold"]])
    writer.writerow(["Order completion rate", f'{report_data["completion_rate"]}%'])
    writer.writerow([])
    writer.writerow(["Sales by channel", "Revenue", "Transactions", "Share"])
    for channel in report_data["channels"]:
        writer.writerow(
            [
                channel["label"],
                channel["amount"],
                channel["transactions"],
                f'{channel["share"]}%',
            ]
        )
    writer.writerow([])
    writer.writerow(["Sales performance", "From", "To", "Revenue"])
    for week in report_data["weekly_sales"]:
        writer.writerow(
            [
                week["label"],
                week["start_date"].isoformat(),
                week["end_date"].isoformat(),
                week["amount"],
            ]
        )
    writer.writerow([])
    writer.writerow(["Most demanded products", "Units sold", "Revenue", "Share"])
    for product in report_data["product_rows"]:
        writer.writerow(
            [
                _report_csv_text(product["product_name"]),
                product["units_sold"],
                product["revenue"],
                f'{product["share"]}%',
            ]
        )
    writer.writerow([])
    writer.writerow(["Inventory movement", "Units"])
    writer.writerow(["Stock received", report_data["stock_received"]])
    writer.writerow(["Stock reduced", report_data["stock_reduced"]])
    writer.writerow(["Units sold", report_data["total_units_sold"]])
    writer.writerow(["Current closing stock", report_data["closing_stock"]])
    response = current_app.response_class(
        "\ufeff" + output.getvalue(),
        mimetype="text/csv",
    )
    response.headers["Content-Disposition"] = (
        f'attachment; filename="buildcompare-report-{start_date.isoformat()}-'
        f'{end_date.isoformat()}.csv"'
    )
    return response
