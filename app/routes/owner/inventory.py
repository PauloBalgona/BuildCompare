from app.routes.owner import (
    INVENTORY_PAGE_SIZE,
    INVENTORY_PREVIEW_SIZE,
    Decimal,
    Product,
    Quotation,
    SQLAlchemyError,
    StockMovement,
    _owner_local_time,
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
    or_,
    owner_bp,
    redirect,
    render_template,
    request,
    selectinload,
    timezone,
    url_for,
)


def _render_inventory_page(
    owner_id,
    search_term="",
    stock_filter="all",
    show_all=False,
    page=1,
    modal_open=False,
    modal_product=None,
    form_values=None,
    errors=None,
    status=200,
):
    now = datetime.now(timezone.utc)
    active_product_filters = [
        Product.owner_id == owner_id,
        Product.product_status == "active",
    ]
    all_product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(*active_product_filters)
    ) or 0
    low_stock_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            *active_product_filters,
            Product.stock_quantity > 0,
            Product.stock_quantity <= Product.low_stock_threshold,
        )
    ) or 0
    out_of_stock_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            *active_product_filters,
            Product.stock_quantity == 0,
        )
    ) or 0
    total_stock_value = db.session.scalar(
        db.select(func.sum(Product.retail_price * Product.stock_quantity)).where(
            *active_product_filters
        )
    )
    total_stock_value = (
        Decimal(str(total_stock_value))
        if total_stock_value is not None
        else Decimal("0.00")
    )
    escaped_search = (
        search_term.replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
    search_pattern = f"%{escaped_search}%"
    product_filters = list(active_product_filters)
    if stock_filter == "low":
        product_filters.extend(
            (
                Product.stock_quantity > 0,
                Product.stock_quantity <= Product.low_stock_threshold,
            )
        )
    elif stock_filter == "out":
        product_filters.append(Product.stock_quantity == 0)
    if search_term:
        product_filters.append(
            or_(
                Product.product_name.ilike(search_pattern, escape="\\"),
                Product.sku.ilike(search_pattern, escape="\\"),
            )
        )

    if stock_filter == "history":
        history_filters = [
            Product.owner_id == owner_id,
            Product.product_status == "active",
        ]
        if search_term:
            history_filters.append(
                or_(
                    Product.product_name.ilike(search_pattern, escape="\\"),
                    Product.sku.ilike(search_pattern, escape="\\"),
                    StockMovement.movement_reason.ilike(
                        search_pattern,
                        escape="\\",
                    ),
                )
            )
        filtered_count = db.session.scalar(
            db.select(func.count(StockMovement.movement_id))
            .join(Product, StockMovement.product_id == Product.product_id)
            .where(*history_filters)
        ) or 0
    else:
        filtered_count = db.session.scalar(
            db.select(func.count(Product.product_id)).where(*product_filters)
        ) or 0
    page_size = INVENTORY_PAGE_SIZE if show_all else INVENTORY_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_count / page_size))
    page = min(max(1, page), total_pages) if show_all else 1
    if stock_filter == "history":
        inventory_rows = db.session.scalars(
            db.select(StockMovement)
            .join(Product, StockMovement.product_id == Product.product_id)
            .options(
                selectinload(StockMovement.product).selectinload(Product.category),
                selectinload(StockMovement.product).selectinload(
                    Product.measurement_unit
                ),
            )
            .where(*history_filters)
            .order_by(
                StockMovement.created_at.desc(),
                StockMovement.movement_id.desc(),
            )
            .limit(page_size)
            .offset((page - 1) * page_size)
        ).all()
    else:
        inventory_rows = db.session.scalars(
            db.select(Product)
            .options(
                selectinload(Product.category),
                selectinload(Product.measurement_unit),
            )
            .where(*product_filters)
            .order_by(Product.product_name, Product.product_id)
            .limit(page_size)
            .offset((page - 1) * page_size)
        ).all()
    recent_movements = db.session.scalars(
        db.select(StockMovement)
        .join(Product, StockMovement.product_id == Product.product_id)
        .options(
            selectinload(StockMovement.product).selectinload(Product.category),
            selectinload(StockMovement.product).selectinload(
                Product.measurement_unit
            ),
        )
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
        .order_by(
            StockMovement.created_at.desc(),
            StockMovement.movement_id.desc(),
        )
        .limit(5)
    ).all()
    movement_rows = [
        {
            "movement": movement,
            "created_at": _owner_local_time(movement.created_at),
        }
        for movement in recent_movements
    ]
    products_for_picker = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.measurement_unit))
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
        .order_by(Product.product_name, Product.product_id)
    ).all()
    if form_values is None:
        selected_product = modal_product or (
            products_for_picker[0] if products_for_picker else None
        )
        form_values = {
            "product_id": (
                str(selected_product.product_id) if selected_product else ""
            ),
            "quantity": "",
            "reason": "Supplier delivery",
            "reference_notes": "",
        }
        modal_product = selected_product
    return (
        render_template(
            "staff/inventory.html",
            current_year=now.year,
            pending_quotations_count=db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            ) or 0,
            search_term=search_term,
            all_product_count=all_product_count,
            total_stock_value=total_stock_value,
            low_stock_count=low_stock_count,
            out_of_stock_count=out_of_stock_count,
            stock_filter=stock_filter,
            show_all=show_all,
            page=page,
            total_pages=total_pages,
            page_numbers=(
                list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
                if show_all
                else []
            ),
            filtered_count=filtered_count,
            inventory_rows=inventory_rows,
            movement_rows=movement_rows,
            products_for_picker=products_for_picker,
            modal_open=modal_open,
            modal_product=modal_product,
            form_values=form_values,
            form_errors=errors or [],
            inventory_return_url=url_for(
                "owner.inventory",
                q=search_term or None,
                stock=stock_filter if stock_filter != "all" else None,
                view="all" if show_all else None,
                page=page if show_all else None,
            ),
            inventory_form_action=url_for(
                "owner.inventory",
                q=search_term or None,
                stock=stock_filter if stock_filter != "all" else None,
                view="all" if show_all else None,
                page=page if show_all else None,
            ),
        ),
        status,
    )


@owner_bp.route("/inventory", methods=["GET", "POST"])
@login_required
def inventory():
    owner_id = _require_approved_store_staff("inventory")
    search_term = request.args.get("q", "").strip()[:100]
    stock_filter = request.args.get("stock", "all").strip().lower()
    if stock_filter not in {"all", "low", "out", "history"}:
        abort(400)
    show_all = request.args.get("view") == "all"
    page = request.args.get("page", 1, type=int) or 1

    if request.method == "POST":
        form_values = request.form
        product_value = request.form.get("product_id", "").strip()
        quantity_value = request.form.get("quantity", "").strip()
        reason = request.form.get("reason", "").strip()
        reference_notes = request.form.get("reference_notes", "").strip()
        errors = []
        product = None
        try:
            product_id = int(product_value)
        except ValueError:
            errors.append("Choose an active product from your store.")
        else:
            product = db.session.scalar(
                db.select(Product).where(
                    Product.product_id == product_id,
                    Product.owner_id == owner_id,
                    Product.product_status == "active",
                )
            )
            if product is None:
                errors.append("Choose an active product from your store.")
        try:
            quantity = int(quantity_value)
            if quantity < 1:
                errors.append("Quantity to add must be at least 1.")
            elif quantity > 2_147_483_647 - (product.stock_quantity if product else 0):
                errors.append("The resulting stock quantity is too large.")
        except ValueError:
            errors.append("Enter a whole-number quantity to add.")
            quantity = None
        if not reason or len(reason) > 100:
            errors.append("Movement reason is required and must be 100 characters or fewer.")
        if len(reference_notes) > 255:
            errors.append("Reference notes must be 255 characters or fewer.")
        if errors:
            return _render_inventory_page(
                owner_id,
                search_term=search_term,
                stock_filter=stock_filter,
                show_all=show_all,
                page=page,
                modal_open=True,
                modal_product=product,
                form_values=form_values,
                errors=errors,
                status=400,
            )
        if product is None or quantity is None:
            abort(400)
        product.stock_quantity += quantity
        _record_stock_movement(product, quantity, reason, reference_notes)
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Stock addition failed | owner_id=%s product_id=%s",
                owner_id,
                product.product_id,
            )
            raise
        flash("Stock added and movement recorded.", "success")
        return redirect(
            url_for(
                "owner.inventory",
                q=search_term or None,
                stock=stock_filter if stock_filter != "all" else None,
                view="all" if show_all else None,
                page=page if show_all else None,
            )
        )

    modal_product = None
    modal_product_id = request.args.get("add_stock_product", type=int)
    if modal_product_id is not None:
        modal_product = db.session.scalar(
            db.select(Product).where(
                Product.product_id == modal_product_id,
                Product.owner_id == owner_id,
                Product.product_status == "active",
            )
        )
        if modal_product is None:
            abort(404)
    modal_open = (
        request.args.get("add_stock") == "1" or modal_product is not None
    )
    return _render_inventory_page(
        owner_id,
        search_term=search_term,
        stock_filter=stock_filter,
        show_all=show_all,
        page=page,
        modal_open=modal_open,
        modal_product=modal_product,
    )
