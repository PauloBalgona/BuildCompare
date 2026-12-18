from app.routes.owner import (
    MAX_WALK_IN_AMOUNT,
    WALK_IN_PAGE_SIZE,
    WALK_IN_PAYMENT_METHODS,
    WALK_IN_PREVIEW_SIZE,
    Decimal,
    InvalidOperation,
    Order,
    Product,
    Quotation,
    SQLAlchemyError,
    WalkInSale,
    WalkInSaleItem,
    _owner_local_time,
    _product_search_filter,
    _record_stock_movement,
    _require_approved_store_staff,
    abort,
    ceil,
    current_app,
    datetime,
    db,
    flash,
    func,
    login_required,
    owner_bp,
    redirect,
    render_template,
    request,
    selectinload,
    timezone,
    url_for,
    uuid4,
)


def _new_walk_in_sale(owner_id):
    local_now = _owner_local_time(datetime.now(timezone.utc))
    return WalkInSale(
        owner_id=owner_id,
        transaction_code=f"WIS-{local_now:%Y%m%d}-{uuid4().hex[:8].upper()}",
        status="unsaved",
    )


def _walk_in_sale_total(sale):
    return sum(
        (Decimal(item.line_total) for item in sale.items),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))


def _walk_in_sale_for_owner(sale_id, owner_id):
    sale = db.session.scalar(
        db.select(WalkInSale)
        .options(
            selectinload(WalkInSale.items).selectinload(WalkInSaleItem.product)
        )
        .where(
            WalkInSale.sale_id == sale_id,
            WalkInSale.owner_id == owner_id,
        )
    )
    if sale is None:
        abort(404)
    return sale


def _latest_walk_in_draft(owner_id):
    return db.session.scalar(
        db.select(WalkInSale)
        .options(
            selectinload(WalkInSale.items).selectinload(WalkInSaleItem.product)
        )
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "unsaved",
        )
        .order_by(WalkInSale.created_at.desc(), WalkInSale.sale_id.desc())
        .limit(1)
    )


def _commit_walk_in_sale(owner_id, sale_id, action):
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Walk-in sale update failed | owner_id=%s sale_id=%s action=%s",
            owner_id,
            sale_id,
            action,
        )
        raise


@owner_bp.route("/walk-in-sales", methods=["GET", "POST"])
@login_required
def walk_in_sales():
    owner_id = _require_approved_store_staff("walk_in_sales")
    search_term = request.values.get("q", "").strip()[:100]

    if request.method == "POST":
        action = request.form.get("action", "")
        sale_id_value = request.form.get("sale_id", "").strip()
        sale = None
        if sale_id_value:
            try:
                sale_id = int(sale_id_value)
            except ValueError:
                abort(400)
            sale = _walk_in_sale_for_owner(sale_id, owner_id)
        elif action not in {"add_item", "start"}:
            abort(400)

        if action == "start":
            existing_draft = _latest_walk_in_draft(owner_id)
            if existing_draft:
                flash(
                    "Finish or cancel the current draft before starting another transaction.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=existing_draft.sale_id,
                        q=search_term or None,
                    )
                )
            sale = _new_walk_in_sale(owner_id)
            db.session.add(sale)
            db.session.flush()
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("New walk-in transaction started.", "success")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        if action not in {"add_item", "update_quantity", "remove_item", "complete", "cancel"}:
            abort(400)
        if action == "add_item" and sale is None:
            sale = _latest_walk_in_draft(owner_id)
        if sale is not None and sale.status != "unsaved":
            abort(400)

        if action == "add_item":
            product_id = request.form.get("product_id", type=int)
            if product_id is None:
                abort(400)
            product = db.session.scalar(
                db.select(Product)
                .options(selectinload(Product.measurement_unit))
                .where(
                    Product.product_id == product_id,
                    Product.owner_id == owner_id,
                    Product.product_status == "active",
                )
                .with_for_update()
            )
            if product is None:
                abort(404)
            if product.stock_quantity < 1:
                flash("This product is out of stock.", "warning")
                return redirect(url_for("owner.walk_in_sales", q=search_term or None))

            existing_item = next(
                (
                    item
                    for item in sale.items
                    if item.product_id == product.product_id
                ),
                None,
            ) if sale else None
            current_quantity = existing_item.quantity if existing_item else 0
            if current_quantity + 1 > product.stock_quantity:
                flash("There is not enough stock to add another unit.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id if sale else None,
                        q=search_term or None,
                    )
                )

            unit_price = Decimal(product.retail_price).quantize(Decimal("0.01"))
            new_line_total = unit_price * (current_quantity + 1)
            current_total = sale.total_amount if sale else Decimal("0.00")
            if current_total - (
                existing_item.line_total if existing_item else Decimal("0.00")
            ) + new_line_total > MAX_WALK_IN_AMOUNT:
                flash("The transaction total is too large to record.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id if sale else None,
                        q=search_term or None,
                    )
                )

            if sale is None:
                sale = _new_walk_in_sale(owner_id)
                db.session.add(sale)
                db.session.flush()
            if existing_item:
                existing_item.quantity += 1
                existing_item.line_total = new_line_total
            else:
                sale.items.append(
                    WalkInSaleItem(
                        product_id=product.product_id,
                        product_name=product.product_name,
                        specification=product.specification,
                        quantity=1,
                        unit=(
                            product.measurement_unit.abbreviation
                            if product.measurement_unit
                            else "unit"
                        ),
                        unit_price=unit_price,
                        line_total=unit_price,
                    )
                )
            sale.total_amount = _walk_in_sale_total(sale)
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("Product added to the transaction.", "success")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        if sale is None:
            abort(400)

        if action == "update_quantity":
            item_id = request.form.get("item_id", type=int)
            quantity = request.form.get("quantity", type=int)
            if item_id is None or quantity is None:
                abort(400)
            item = next(
                (item for item in sale.items if item.sale_item_id == item_id),
                None,
            )
            if item is None:
                abort(404)
            if quantity < 1 or item.product_id is None:
                flash("Choose a valid quantity for an available product.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            product = db.session.scalar(
                db.select(Product)
                .where(
                    Product.product_id == item.product_id,
                    Product.owner_id == owner_id,
                    Product.product_status == "active",
                )
                .with_for_update()
            )
            if product is None:
                flash("This product is no longer available.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            if quantity > product.stock_quantity:
                flash(
                    f"Only {product.stock_quantity} units are currently in stock.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            new_line_total = item.unit_price * quantity
            if (
                sale.total_amount - item.line_total + new_line_total
                > MAX_WALK_IN_AMOUNT
            ):
                flash("The transaction total is too large to record.", "warning")
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            item.quantity = quantity
            item.line_total = new_line_total
            sale.total_amount = _walk_in_sale_total(sale)
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("Quantity updated.", "success")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        if action == "remove_item":
            item_id = request.form.get("item_id", type=int)
            if item_id is None:
                abort(400)
            item = next(
                (item for item in sale.items if item.sale_item_id == item_id),
                None,
            )
            if item is None:
                abort(404)
            sale.items.remove(item)
            sale.total_amount = _walk_in_sale_total(sale)
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("Product removed from the transaction.", "success")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        if action == "cancel":
            sale.status = "cancelled"
            _commit_walk_in_sale(owner_id, sale.sale_id, action)
            flash("Draft transaction cancelled.", "success")
            return redirect(url_for("owner.walk_in_sales", q=search_term or None))

        if not sale.items:
            flash("Add at least one product before completing the sale.", "warning")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )

        checkout_quantities = {
            item.sale_item_id: item.quantity for item in sale.items
        }
        submitted_item_ids = request.form.getlist("cart_item_id")
        submitted_quantities = request.form.getlist("cart_quantity")
        if submitted_item_ids or submitted_quantities:
            try:
                parsed_item_ids = [int(value) for value in submitted_item_ids]
                parsed_quantities = [int(value) for value in submitted_quantities]
            except ValueError:
                parsed_item_ids = []
                parsed_quantities = []

            if (
                len(parsed_item_ids) != len(checkout_quantities)
                or len(parsed_quantities) != len(checkout_quantities)
                or len(set(parsed_item_ids)) != len(parsed_item_ids)
                or set(parsed_item_ids) != set(checkout_quantities)
                or any(quantity < 1 for quantity in parsed_quantities)
            ):
                flash(
                    "Enter a valid quantity for every product before completing the sale.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            checkout_quantities = dict(zip(parsed_item_ids, parsed_quantities))

        total_amount = sum(
            (
                Decimal(item.unit_price) * checkout_quantities[item.sale_item_id]
                for item in sale.items
            ),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"))
        if total_amount > MAX_WALK_IN_AMOUNT:
            flash("The transaction total is too large to record.", "warning")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )
        payment_method = request.form.get("payment_method", "").strip().lower()
        if payment_method not in WALK_IN_PAYMENT_METHODS:
            flash("Choose a valid payment method.", "warning")
            return redirect(
                url_for(
                    "owner.walk_in_sales",
                    sale_id=sale.sale_id,
                    q=search_term or None,
                )
            )
        if payment_method == "cash":
            try:
                amount_received = Decimal(
                    request.form.get("amount_received", "").strip()
                ).quantize(Decimal("0.01"))
            except (InvalidOperation, ValueError):
                amount_received = Decimal("-1.00")
            if (
                not amount_received.is_finite()
                or amount_received < total_amount
                or amount_received > MAX_WALK_IN_AMOUNT
            ):
                flash(
                    "Cash received must be a valid amount at least equal to the total.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
        else:
            amount_received = total_amount

        quantities_by_product = {}
        for item in sale.items:
            if item.product_id is None:
                flash(
                    "A product in this draft is no longer available. Remove it before checkout.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            quantities_by_product[item.product_id] = (
                    quantities_by_product.get(item.product_id, 0)
                    + checkout_quantities[item.sale_item_id]
            )
        products_by_id = {
            product.product_id: product
            for product in db.session.scalars(
                db.select(Product)
                .where(
                    Product.owner_id == owner_id,
                    Product.product_id.in_(quantities_by_product),
                )
                .with_for_update()
            ).all()
        }
        for product_id, quantity in quantities_by_product.items():
            product = products_by_id.get(product_id)
            if product is None or product.product_status != "active":
                flash(
                    "A product in this draft is no longer available. Remove it before checkout.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )
            if quantity > product.stock_quantity:
                flash(
                    f"Insufficient stock for {product.product_name}; update the cart before checkout.",
                    "warning",
                )
                return redirect(
                    url_for(
                        "owner.walk_in_sales",
                        sale_id=sale.sale_id,
                        q=search_term or None,
                    )
                )

        for item in sale.items:
            item.quantity = checkout_quantities[item.sale_item_id]
            item.line_total = item.unit_price * item.quantity

        for product_id, quantity in quantities_by_product.items():
            product = products_by_id[product_id]
            product.stock_quantity -= quantity
            _record_stock_movement(
                product,
                -quantity,
                "Walk-in sale",
                f"Transaction {sale.transaction_code}",
            )
        sale.customer_label = (
            request.form.get("customer_label", "").strip()[:150]
            or "Walk-in customer"
        )
        sale.total_amount = total_amount
        sale.payment_method = payment_method
        sale.amount_received = amount_received
        sale.change_due = amount_received - total_amount
        sale.status = "completed"
        sale.created_at = datetime.now(timezone.utc)
        _commit_walk_in_sale(owner_id, sale.sale_id, action)
        flash("Sale completed. Your receipt is ready.", "success")
        return redirect(
            url_for(
                "owner.walk_in_sales",
                sale_id=sale.sale_id,
                q=search_term or None,
            )
        )

    sale_id_value = request.args.get("sale_id", "").strip()
    sale = None
    if sale_id_value:
        try:
            sale_id = int(sale_id_value)
        except ValueError:
            abort(400)
        sale = _walk_in_sale_for_owner(sale_id, owner_id)
    else:
        sale = _latest_walk_in_draft(owner_id)

    show_all = request.args.get("view") == "all"
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    product_filters = [
        Product.owner_id == owner_id,
        Product.product_status == "active",
        Product.stock_quantity > 0,
    ]
    if search_term:
        product_filters.append(_product_search_filter(owner_id, search_term))
    available_product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(*product_filters)
    ) or 0
    page_size = WALK_IN_PAGE_SIZE if show_all else WALK_IN_PREVIEW_SIZE
    total_pages = max(1, ceil(available_product_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    available_products = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.measurement_unit))
        .where(*product_filters)
        .order_by(Product.product_id)
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    latest_transaction = db.session.scalar(
        db.select(WalkInSale)
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
        )
        .order_by(WalkInSale.created_at.desc(), WalkInSale.sale_id.desc())
        .limit(1)
    )
    latest_transaction_time = (
        _owner_local_time(latest_transaction.created_at)
        if latest_transaction
        else None
    )

    return render_template(
        "staff/walk_in_sales.html",
        current_year=datetime.now(timezone.utc).year,
        search_term=search_term,
        sale=sale,
        active_sale=sale if sale and sale.status == "unsaved" else None,
        receipt_sale=sale if sale and sale.status == "completed" else None,
        available_products=available_products,
        available_product_count=available_product_count,
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=(
            list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
            if show_all and total_pages > 1
            else []
        ),
        latest_transaction=latest_transaction,
        latest_transaction_time=latest_transaction_time,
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
