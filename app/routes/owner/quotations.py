from app.routes import owner as owner_routes
from app.routes.owner import (
    QUOTATION_PAGE_SIZE,
    QUOTATION_PREVIEW_SIZE,
    Decimal,
    InvalidOperation,
    MeasurementUnit,
    Product,
    Quotation,
    QuotationItem,
    SQLAlchemyError,
    StoreDetails,
    User,
    UserRole,
    _generate_quotation_number,
    _owner_local_time,
    _require_approved_store_staff,
    abort,
    ceil,
    current_app,
    current_user,
    date,
    datetime,
    db,
    flash,
    func,
    login_required,
    or_,
    owner_bp,
    parseaddr,
    redirect,
    render_template,
    request,
    selectinload,
    timedelta,
    timezone,
    url_for,
)


@owner_bp.get("/quotations")
@login_required
def quotations():
    owner_id = _require_approved_store_staff("quotations")
    search_term = request.args.get("q", "").strip()[:100]
    status_filter = request.args.get("status", "all").strip().lower()
    valid_status_filters = {"all", "to_review", "draft", "sent", "accepted"}
    if status_filter not in valid_status_filters:
        abort(400)

    show_all = request.args.get("view") == "all"
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    quotation_status_counts = dict(
        db.session.execute(
            db.select(Quotation.status, func.count(Quotation.quotation_id))
            .where(Quotation.owner_id == owner_id)
            .group_by(Quotation.status)
        ).all()
    )
    quotation_count = sum(quotation_status_counts.values())
    tab_counts = {
        "all": quotation_count,
        "to_review": quotation_status_counts.get("to_review", 0),
        "draft": quotation_status_counts.get("draft", 0),
        "sent": quotation_status_counts.get("sent", 0),
        "accepted": quotation_status_counts.get("accepted", 0)
        + quotation_status_counts.get("preparing", 0),
    }

    quotation_filters = [Quotation.owner_id == owner_id]
    if status_filter == "accepted":
        quotation_filters.append(Quotation.status.in_(("accepted", "preparing")))
    elif status_filter != "all":
        quotation_filters.append(Quotation.status == status_filter)
    if search_term:
        escaped_search = (
            search_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        search_pattern = f"%{escaped_search}%"
        quotation_filters.append(
            or_(
                Quotation.quotation_number.ilike(search_pattern, escape="\\"),
                Quotation.customer_name.ilike(search_pattern, escape="\\"),
                Quotation.project_name.ilike(search_pattern, escape="\\"),
            )
        )

    filtered_quotation_count = db.session.scalar(
        db.select(func.count(Quotation.quotation_id)).where(*quotation_filters)
    ) or 0
    page_size = QUOTATION_PAGE_SIZE if show_all else QUOTATION_PREVIEW_SIZE
    total_pages = max(1, ceil(filtered_quotation_count / page_size))
    page = min(requested_page, total_pages) if show_all else 1
    quotation_rows = db.session.scalars(
        db.select(Quotation)
        .options(
            selectinload(Quotation.items).selectinload(QuotationItem.product)
        )
        .where(*quotation_filters)
        .order_by(Quotation.created_at.desc(), Quotation.quotation_id.desc())
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    now = _owner_local_time(datetime.now(timezone.utc))
    rows = []
    for quotation in quotation_rows:
        received_at = _owner_local_time(quotation.created_at)
        rows.append(
            {
                "quotation": quotation,
                "received_label": (
                    "Today"
                    if received_at and received_at.date() == now.date()
                    else received_at.strftime("%d %b") if received_at else "—"
                ),
                "item_count": len(quotation.items),
                "first_item": quotation.items[0] if quotation.items else None,
                "status_label": {
                    "to_review": "To review",
                    "draft": "Draft",
                    "sent": "Sent",
                    "accepted": "Accepted",
                    "preparing": "Preparing",
                    "declined": "Declined",
                    "expired": "Expired",
                    "cancelled": "Cancelled by customer",
                }.get(quotation.status, "Unknown"),
                "action": (
                    "Prepare"
                    if quotation.status == "to_review"
                    else "Edit"
                    if quotation.status == "draft"
                    else "View"
                ),
            }
        )

    return render_template(
        "staff/quotations.html",
        current_year=now.year,
        pending_quotations_count=tab_counts["to_review"],
        search_term=search_term,
        status_filter=status_filter,
        tab_counts=tab_counts,
        quotation_rows=rows,
        filtered_quotation_count=filtered_quotation_count,
        show_all=show_all,
        page=page,
        total_pages=total_pages,
        page_numbers=(
            list(range(max(1, page - 1), min(total_pages, page + 1) + 1))
            if show_all
            else []
        ),
    )


def _quotation_money(value, field_label, errors):
    try:
        amount = Decimal(value)
        if (
            not amount.is_finite()
            or amount < 0
            or amount > Decimal("9999999999.99")
            or amount.quantize(Decimal("0.01")) != amount
        ):
            raise InvalidOperation
        return amount.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        errors.append(f"Enter a valid {field_label} with no more than 2 decimal places.")
        return None


def _render_quotation_prepare(
    owner_id,
    quotation,
    form_values=None,
    item_values=None,
    errors=None,
    status=200,
    is_new_quotation=False,
):
    products = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.measurement_unit))
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
        .order_by(Product.product_name, Product.product_id)
    ).all()
    product_by_id = {product.product_id: product for product in products}
    customers = db.session.scalars(
        db.select(User)
        .where(
            User.role == UserRole.CUSTOMER.value,
            User.id.in_(
                db.select(Quotation.customer_id).where(
                    Quotation.owner_id == owner_id
                )
            ),
        )
        .order_by(User.first_name, User.last_name, User.id)
    ).all()
    unit_options = db.session.scalars(
        db.select(MeasurementUnit.abbreviation)
        .where(MeasurementUnit.status == "active")
        .order_by(MeasurementUnit.abbreviation)
    ).all()
    for product in products:
        if (
            product.measurement_unit
            and product.measurement_unit.abbreviation not in unit_options
        ):
            unit_options.append(product.measurement_unit.abbreviation)
    if not unit_options:
        unit_options.append("unit")
    now = _owner_local_time(datetime.now(timezone.utc))
    if form_values is None:
        form_values = {
            "customer_id": str(quotation.customer_id or ""),
            "customer_name": quotation.customer_name or "",
            "project_name": quotation.project_name or "",
            "contact_number": quotation.contact_number or "",
            "email_address": quotation.email_address or "",
            "fulfillment_method": quotation.fulfillment_method or "delivery",
            "valid_until": (
                quotation.valid_until.isoformat()
                if quotation.valid_until
                else (now.date() + timedelta(days=7)).isoformat()
            ),
            "delivery_address": quotation.delivery_address or "",
            "message_to_customer": quotation.message_to_customer or "",
            "delivery_fee": str(quotation.delivery_fee or Decimal("0.00")),
            "discount": str(quotation.discount or Decimal("0.00")),
        }
    try:
        validity_date = date.fromisoformat(form_values["valid_until"])
        validity_display = validity_date.strftime("%d %b %Y")
    except ValueError:
        validity_display = form_values["valid_until"] or "Not set"
    if item_values is None:
        item_values = []
        for item in quotation.items:
            product_id = item.product_id if item.product_id in product_by_id else ""
            if not product_id:
                matching_product = next(
                    (
                        product
                        for product in products
                        if product.product_name.casefold()
                        == item.product_name.casefold()
                        and (product.specification or "").casefold()
                        == (item.specification or "").casefold()
                    ),
                    None,
                )
                product_id = matching_product.product_id if matching_product else ""
            item_values.append(
                {
                    "item_id": str(item.quotation_item_id),
                    "product_id": str(product_id),
                    "specification": item.specification or "",
                    "quantity": str(item.quantity),
                    "unit": item.unit or "",
                    "unit_price": str(item.unit_price),
                }
            )
        if not item_values and not is_new_quotation:
            item_values = [
                {
                    "item_id": "",
                    "product_id": "",
                    "specification": "",
                    "quantity": "1",
                    "unit": unit_options[0] if unit_options else "",
                    "unit_price": "",
                }
            ]
    for item_value in item_values:
        if item_value.get("unit") and item_value["unit"] not in unit_options:
            unit_options.append(item_value["unit"])

    return (
        render_template(
            "staff/quotation_prepare.html",
            current_year=now.year,
            pending_quotations_count=db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            ) or 0,
            quotation=quotation,
            is_new_quotation=is_new_quotation,
            products=products,
            product_by_id=product_by_id,
            customers=customers,
            unit_options=unit_options,
            form_values=form_values,
            validity_display=validity_display,
            item_values=item_values,
            errors=errors or [],
        ),
        status,
    )


@owner_bp.route(
    "/quotations/new",
    defaults={"quotation_id": None},
    methods=["GET", "POST"],
)
@owner_bp.route("/quotations/<int:quotation_id>/prepare", methods=["GET", "POST"])
@login_required
def quotation_prepare(quotation_id):
    owner_id = _require_approved_store_staff("quotations")
    is_new_quotation = quotation_id is None
    if is_new_quotation:
        quotation = Quotation(
            owner_id=owner_id,
            quotation_number=_generate_quotation_number(owner_id),
            customer_name="",
            status="draft",
        )
    else:
        quotation = db.session.scalar(
            db.select(Quotation)
            .options(selectinload(Quotation.items), selectinload(Quotation.customer))
            .where(
                Quotation.quotation_id == quotation_id,
                Quotation.owner_id == owner_id,
            )
        )
    if quotation is None:
        abort(404)
    if not is_new_quotation and quotation.status not in {"to_review", "draft"}:
        abort(404)
    if request.method == "GET":
        return _render_quotation_prepare(
            owner_id,
            quotation,
            is_new_quotation=is_new_quotation,
        )

    action = request.form.get("action", "")
    errors = []
    form_values = {
        "customer_id": request.form.get("customer_id", "").strip(),
        "customer_name": request.form.get("customer_name", "").strip(),
        "project_name": request.form.get("project_name", "").strip(),
        "contact_number": request.form.get("contact_number", "").strip(),
        "email_address": request.form.get("email_address", "").strip(),
        "fulfillment_method": request.form.get("fulfillment_method", "").strip(),
        "valid_until": request.form.get("valid_until", "").strip(),
        "delivery_address": request.form.get("delivery_address", "").strip(),
        "message_to_customer": request.form.get("message_to_customer", "").strip(),
        "delivery_fee": request.form.get("delivery_fee", "").strip(),
        "discount": request.form.get("discount", "").strip(),
    }
    item_ids = request.form.getlist("item_id[]")
    product_ids = request.form.getlist("product_id[]")
    quantities = request.form.getlist("quantity[]")
    units = request.form.getlist("unit[]")
    unit_prices = request.form.getlist("unit_price[]")
    item_values = [
        {
            "item_id": item_ids[index] if index < len(item_ids) else "",
            "product_id": product_ids[index] if index < len(product_ids) else "",
            "specification": "",
            "quantity": quantities[index] if index < len(quantities) else "",
            "unit": units[index] if index < len(units) else "",
            "unit_price": unit_prices[index] if index < len(unit_prices) else "",
        }
        for index in range(
            max(
                len(item_ids),
                len(product_ids),
                len(quantities),
                len(units),
                len(unit_prices),
            )
        )
    ]

    if action not in {"save_draft", "send"}:
        errors.append("Choose Save Draft or Send Quotation.")
    if not form_values["customer_name"] or len(form_values["customer_name"]) > 150:
        errors.append("Customer name is required and must be 150 characters or fewer.")
    if not form_values["project_name"] or len(form_values["project_name"]) > 150:
        errors.append("Project name is required and must be 150 characters or fewer.")
    if not form_values["contact_number"] or len(form_values["contact_number"]) > 50:
        errors.append("Contact number is required and must be 50 characters or fewer.")
    if len(form_values["email_address"]) > 150:
        errors.append("Email address must be 150 characters or fewer.")
    if form_values["email_address"]:
        parsed_email = parseaddr(form_values["email_address"])[1]
        if (
            not parsed_email
            or parsed_email.casefold() != form_values["email_address"].casefold()
            or "\r" in form_values["email_address"]
            or "\n" in form_values["email_address"]
        ):
            errors.append("Enter a valid email address.")
    if action == "send" and not form_values["email_address"]:
        errors.append("Email address is required to send the quotation.")
    if len(form_values["delivery_address"]) > 1000:
        errors.append("Delivery address must be 1,000 characters or fewer.")
    if len(form_values["message_to_customer"]) > 2000:
        errors.append("Message must be 2,000 characters or fewer.")
    if form_values["fulfillment_method"] not in {"delivery", "pickup"}:
        errors.append("Choose Delivery or Pickup.")
    if (
        form_values["fulfillment_method"] == "delivery"
        and not form_values["delivery_address"]
    ):
        errors.append("Delivery address is required for delivery.")

    valid_until = None
    try:
        valid_until = date.fromisoformat(form_values["valid_until"])
        if valid_until < _owner_local_time(datetime.now(timezone.utc)).date():
            errors.append("Quotation validity date cannot be in the past.")
    except ValueError:
        errors.append("Choose a valid quotation validity date.")

    customer_id = None
    if form_values["customer_id"]:
        try:
            customer_id = int(form_values["customer_id"])
        except ValueError:
            errors.append("Choose a valid customer.")
        else:
            valid_customer_id = db.session.scalar(
                db.select(User.id)
                .join(Quotation, Quotation.customer_id == User.id)
                .where(
                    User.id == customer_id,
                    User.role == UserRole.CUSTOMER.value,
                    Quotation.owner_id == owner_id,
                )
            )
            if valid_customer_id is None:
                errors.append("Choose a customer connected to one of your quotations.")

    delivery_fee = _quotation_money(
        form_values["delivery_fee"] or "0",
        "delivery fee",
        errors,
    )
    discount = _quotation_money(
        form_values["discount"] or "0",
        "discount",
        errors,
    )
    products = db.session.scalars(
        db.select(Product)
        .options(selectinload(Product.measurement_unit))
        .where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
    ).all()
    product_by_id = {product.product_id: product for product in products}
    existing_items = {
        item.quotation_item_id: item for item in quotation.items
    }
    parsed_items = []
    seen_item_ids = set()
    if len(product_ids) > 50:
        errors.append("A quotation can contain no more than 50 materials.")
    if len(
        {
            len(item_ids),
            len(product_ids),
            len(quantities),
            len(units),
            len(unit_prices),
        }
    ) > 1:
        errors.append("Quotation material rows are incomplete. Review each row and try again.")
    for index, product_value in enumerate(product_ids[:50]):
        item_id_value = item_ids[index] if index < len(item_ids) else ""
        quantity_value = quantities[index] if index < len(quantities) else ""
        unit_value = units[index].strip() if index < len(units) else ""
        unit_price_value = unit_prices[index] if index < len(unit_prices) else ""
        if not product_value.strip():
            if item_id_value.strip():
                errors.append("Choose an active product for each saved material.")
            continue
        try:
            product_id = int(product_value)
        except ValueError:
            errors.append("Choose an active product from your store.")
            continue
        product = product_by_id.get(product_id)
        if product is None:
            errors.append("Choose an active product from your store.")
            continue
        item_id = None
        if item_id_value.strip():
            try:
                item_id = int(item_id_value)
            except ValueError:
                errors.append("Quotation material reference is invalid.")
                continue
            if item_id not in existing_items or item_id in seen_item_ids:
                errors.append("Quotation material reference is invalid.")
                continue
            seen_item_ids.add(item_id)
        try:
            quantity = int(quantity_value)
            if quantity < 1 or quantity > 99999999:
                raise ValueError
        except ValueError:
            errors.append(
                "Each material quantity must be a whole number between 1 and 99,999,999."
            )
            continue
        unit_price = _quotation_money(
            unit_price_value,
            "unit price",
            errors,
        )
        if not unit_value or len(unit_value) > 50:
            errors.append("Choose a valid unit for each material.")
            continue
        if unit_price is None:
            continue
        line_total = (Decimal(quantity) * unit_price).quantize(Decimal("0.01"))
        if line_total > Decimal("9999999999.99"):
            errors.append("Material line total exceeds the supported quotation amount.")
            continue
        parsed_items.append(
            {
                "item_id": item_id,
                "product": product,
                "quantity": quantity,
                "unit": unit_value,
                "unit_price": unit_price,
                "line_total": line_total,
            }
        )

    if action == "send" and not parsed_items:
        errors.append("Add at least one valid material before sending the quotation.")
    subtotal = sum(
        (item["line_total"] for item in parsed_items),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"))
    if subtotal > Decimal("9999999999.99"):
        errors.append("Quotation subtotal exceeds the supported amount.")
    if delivery_fee is not None and discount is not None:
        if discount > subtotal + delivery_fee:
            errors.append("Discount cannot be greater than the subtotal and delivery fee.")
        quotation_total = max(
            Decimal("0.00"),
            subtotal + delivery_fee - discount,
        ).quantize(Decimal("0.01"))
        if quotation_total > Decimal("9999999999.99"):
            errors.append("Quotation total exceeds the supported amount.")
    else:
        quotation_total = Decimal("0.00")

    if errors:
        return _render_quotation_prepare(
            owner_id,
            quotation,
            form_values=form_values,
            item_values=item_values,
            errors=errors,
            status=400,
            is_new_quotation=is_new_quotation,
        )

    quotation.customer_id = customer_id
    quotation.customer_name = form_values["customer_name"]
    quotation.project_name = form_values["project_name"]
    quotation.contact_number = form_values["contact_number"]
    quotation.email_address = form_values["email_address"] or None
    quotation.fulfillment_method = form_values["fulfillment_method"]
    quotation.valid_until = valid_until
    quotation.delivery_address = form_values["delivery_address"] or None
    quotation.message_to_customer = form_values["message_to_customer"] or None
    quotation.subtotal = subtotal
    quotation.delivery_fee = delivery_fee
    quotation.discount = discount
    quotation.quotation_total = quotation_total
    quotation.prepared_by_id = current_user.id
    quotation.status = "draft"
    if is_new_quotation:
        db.session.add(quotation)

    for parsed_item in parsed_items:
        if parsed_item["item_id"] is not None:
            item = existing_items[parsed_item["item_id"]]
        else:
            item = QuotationItem(quotation=quotation)
            db.session.add(item)
        item.product = parsed_item["product"]
        item.product_name = parsed_item["product"].product_name
        item.specification = parsed_item["product"].specification
        item.quantity = parsed_item["quantity"]
        item.unit = parsed_item["unit"]
        item.unit_price = parsed_item["unit_price"]
        item.line_total = parsed_item["line_total"]
    kept_item_ids = {
        parsed_item["item_id"]
        for parsed_item in parsed_items
        if parsed_item["item_id"] is not None
    }
    for existing_item in existing_items.values():
        if existing_item.quotation_item_id not in kept_item_ids:
            db.session.delete(existing_item)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Quotation preparation failed | owner_id=%s quotation_id=%s",
            owner_id,
            quotation_id or quotation.quotation_number,
        )
        raise
    if action == "send":
        quote_items = [
            {
                "product_name": item["product"].product_name,
                "specification": item["product"].specification,
                "quantity": item["quantity"],
                "unit": item["unit"],
                "unit_price": item["unit_price"],
                "line_total": item["line_total"],
            }
            for item in parsed_items
        ]
        email_context = {
            "quotation": quotation,
            "store_name": current_user.store_name or "BuildCompare Store",
            "items": quote_items,
            "subtotal": subtotal,
            "delivery_fee": delivery_fee,
            "discount": discount,
            "quotation_total": quotation_total,
            "valid_until": valid_until,
        }
        text_body = render_template("emails/quotation.txt", **email_context)
        html_body = render_template("emails/quotation.html", **email_context)
        safe_quotation_number = (
            quotation.quotation_number.replace("\r", " ").replace("\n", " ").strip()
        )
        email_sent = owner_routes.send_platform_email(
            form_values["email_address"],
            f"Your BuildCompare quotation {safe_quotation_number}",
            text_body,
            html_body,
        )
        if not email_sent:
            flash(
                "Quotation saved as a draft, but the email could not be sent. Check the email service settings and try again.",
                "warning",
            )
            return redirect(
                url_for(
                    "owner.quotation_prepare",
                    quotation_id=quotation.quotation_id,
                )
            )
        quotation.status = "sent"
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Quotation email sent but status update failed | owner_id=%s quotation_id=%s",
                owner_id,
                quotation_id,
            )
            flash(
                "The email was sent, but the quotation status could not be updated. Please review it.",
                "warning",
            )
            return redirect(url_for("owner.quotations"))
    flash(
        "Quotation emailed to the customer and marked as sent."
        if action == "send"
        else "Quotation saved as a draft.",
        "success",
    )
    return redirect(url_for("owner.quotations"))


@owner_bp.get("/quotations/<int:quotation_id>/view")
@login_required
def quotation_view(quotation_id):
    owner_id = _require_approved_store_staff("quotations")
    quotation = db.session.scalar(
        db.select(Quotation)
        .options(
            selectinload(Quotation.items).selectinload(QuotationItem.product),
            selectinload(Quotation.prepared_by),
        )
        .where(
            Quotation.quotation_id == quotation_id,
            Quotation.owner_id == owner_id,
        )
    )
    if quotation is None:
        abort(404)

    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    store_address = (
        ", ".join(
            part.strip()
            for part in (
                store.street_address,
                store.barangay,
                store.city_municipality,
                store.province,
                store.postal_code,
            )
            if part and part.strip()
        )
        if store
        else ""
    )
    issued_at = _owner_local_time(quotation.created_at)
    status_labels = {
        "to_review": "To review",
        "draft": "Draft",
        "sent": "Sent",
        "accepted": "Accepted",
        "preparing": "Preparing",
        "declined": "Declined",
        "expired": "Expired",
    }

    return render_template(
        "staff/quotation_view.html",
        current_year=_owner_local_time(datetime.now(timezone.utc)).year,
        pending_quotations_count=db.session.scalar(
            db.select(func.count(Quotation.quotation_id)).where(
                Quotation.owner_id == owner_id,
                Quotation.status == "to_review",
            )
        )
        or 0,
        quotation=quotation,
        items=quotation.items,
        store_name=(
            store.store_name
            if store
            else current_user.store_name or "Store name not set"
        ),
        store_business_type=(
            store.business_type
            if store
            else "Hardware & Construction Supply"
        ),
        store_address=(
            store_address
            or current_user.store_location
            or "Store address not set"
        ),
        store_phone=(
            store.phone_number if store else current_user.phone or "—"
        ),
        store_email=(
            store.email_address if store else current_user.email or "—"
        ),
        issued_at_label=issued_at.strftime("%d %b %Y") if issued_at else "—",
        valid_until_label=(
            quotation.valid_until.strftime("%d %b %Y")
            if quotation.valid_until
            else "—"
        ),
        prepared_by_name=(
            quotation.prepared_by.full_name if quotation.prepared_by else "—"
        ),
        status_label=status_labels.get(quotation.status, "Unknown"),
    )
