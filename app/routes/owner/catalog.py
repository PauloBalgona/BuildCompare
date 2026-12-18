from app.routes.owner import (
    MANAGED_CATALOG_TYPES,
    Category,
    Classification,
    Decimal,
    IntegrityError,
    InvalidOperation,
    MeasurementUnit,
    Product,
    Quotation,
    SQLAlchemyError,
    _cleanup_category_image,
    _require_approved_owner,
    _save_category_image,
    _validate_category_image,
    abort,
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
)
from app.services import product_image_storage


def _managed_catalog_type(catalog_type):
    try:
        return MANAGED_CATALOG_TYPES[catalog_type]
    except KeyError:
        abort(404)


def _managed_catalog_values(catalog_type, item=None):
    if catalog_type == "category":
        return {
            "name": item.category_name if item else "",
            "description": item.description or "" if item else "",
            "image_url": item.image_url if item else None,
            "status": item.status if item else "active",
        }
    if catalog_type == "unit":
        return {
            "name": item.unit_name if item else "",
            "abbreviation": item.abbreviation if item else "",
            "measurement_type": item.measurement_type if item else "",
            "conversion_value": str(item.conversion_value) if item else "1.0000",
            "status": item.status if item else "active",
        }
    return {
        "name": item.classification_name if item else "",
        "description": item.description or "" if item else "",
        "status": item.status if item else "active",
    }


def _validate_catalog_category_ids(form, owner_id, item=None, catalog_type=None):
    raw_category_ids = form.getlist("category_ids")
    category_ids = []
    errors = []
    for raw_category_id in raw_category_ids:
        try:
            category_id = int(raw_category_id)
        except ValueError:
            errors.append("Choose valid categories.")
            continue
        if category_id <= 0:
            errors.append("Choose valid categories.")
            continue
        if category_id not in category_ids:
            category_ids.append(category_id)
    if not category_ids:
        errors.append("Select one or more categories.")
    elif len(category_ids) != len(raw_category_ids):
        errors.append("Choose valid categories.")
    else:
        owned_category_count = db.session.scalar(
            db.select(func.count(Category.category_id)).where(
                Category.owner_id == owner_id,
                Category.category_id.in_(category_ids),
            )
        ) or 0
        if owned_category_count != len(category_ids):
            errors.append("Choose categories that belong to your store.")

    if item is not None and not errors and catalog_type in {"unit", "classification"}:
        current_category_ids = {
            category.category_id
            for category in item.categories
            if category.owner_id == owner_id
        }
        removed_category_ids = current_category_ids.difference(category_ids)
        if removed_category_ids:
            product_catalog_id = (
                Product.measurement_unit_id
                if catalog_type == "unit"
                else Product.classification_id
            )
            item_id = (
                item.unit_id
                if catalog_type == "unit"
                else item.classification_id
            )
            product_in_removed_category = db.session.scalar(
                db.select(Product.product_id)
                .where(
                    Product.owner_id == owner_id,
                    Product.category_id.in_(removed_category_ids),
                    product_catalog_id == item_id,
                )
                .limit(1)
            )
            if product_in_removed_category is not None:
                catalog_label = (
                    "measurement unit" if catalog_type == "unit" else "classification"
                )
                errors.append(
                    f"Cannot remove categories where products still use this {catalog_label}."
                )

    return category_ids, errors


def _validate_managed_catalog_form(catalog_type, owner_id, item=None):
    model, id_attribute, name_attribute, label = _managed_catalog_type(catalog_type)
    form = request.form
    values = {
        "name": form.get("name", "").strip(),
        "status": form.get("status", "active").strip().lower(),
    }
    errors = []
    max_name_length = 50 if catalog_type == "unit" else 150
    if not values["name"] or len(values["name"]) > max_name_length:
        errors.append(
            f"{label} name is required and must be {max_name_length} characters or fewer."
        )
    if values["status"] not in {"active", "inactive"}:
        errors.append("Choose a valid status.")

    if catalog_type == "unit":
        values["abbreviation"] = form.get("abbreviation", "").strip()
        values["measurement_type"] = form.get("measurement_type", "").strip()
        if not values["abbreviation"] or len(values["abbreviation"]) > 20:
            errors.append(
                "Abbreviation is required and must be 20 characters or fewer."
            )
        if not values["measurement_type"] or len(values["measurement_type"]) > 50:
            errors.append(
                "Measurement type is required and must be 50 characters or fewer."
            )
        try:
            conversion_value = Decimal(form.get("conversion_value", "").strip())
            if (
                not conversion_value.is_finite()
                or conversion_value <= 0
                or conversion_value > Decimal("999999.9999")
                or conversion_value.as_tuple().exponent < -4
            ):
                raise InvalidOperation
            values["conversion_value"] = conversion_value
        except (InvalidOperation, ValueError):
            errors.append(
                "Conversion value must be positive and have no more than 4 decimal places."
            )
        category_ids, category_errors = _validate_catalog_category_ids(
            form,
            owner_id,
            item=item,
            catalog_type=catalog_type,
        )
        values["category_ids"] = category_ids
        errors.extend(category_errors)
    else:
        values["description"] = form.get("description", "").strip()
        if len(values["description"]) > 2000:
            errors.append("Description must be 2,000 characters or fewer.")
        if catalog_type == "classification":
            category_ids, category_errors = _validate_catalog_category_ids(
                form,
                owner_id,
                item=item,
                catalog_type=catalog_type,
            )
            values["category_ids"] = category_ids
            errors.extend(category_errors)
        if catalog_type == "category":
            remove_image = form.get("remove_image", "0")
            if remove_image not in {"0", "1"}:
                errors.append("Choose a valid category image action.")
            image_upload, image_error = _validate_category_image()
            if image_error:
                errors.append(image_error)
            values["image_url"] = (
                item.image_url
                if item and remove_image == "0"
                else None
            )
            values["_image_upload"] = image_upload

    if values["name"]:
        name_column = getattr(model, name_attribute)
        id_column = getattr(model, id_attribute)
        duplicate_query = db.select(id_column).where(
            func.lower(name_column) == values["name"].lower()
        )
        if catalog_type == "category":
            duplicate_query = duplicate_query.where(Category.owner_id == owner_id)
        if item is not None:
            item_id = getattr(item, id_attribute)
            duplicate_query = duplicate_query.where(id_column != item_id)
        if db.session.scalar(duplicate_query) is not None:
            errors.append(f"A {label.lower()} with this name already exists.")

    return values, errors


def _managed_catalog_item_or_404(catalog_type, item_id, owner_id):
    model, id_attribute, _, _ = _managed_catalog_type(catalog_type)
    id_column = getattr(model, id_attribute)
    query = db.select(model).where(id_column == item_id)
    if catalog_type == "category":
        query = query.where(Category.owner_id == owner_id)
    item = db.session.scalar(query)
    if item is None:
        abort(404)
    return item


def _catalog_modal_from_query(owner_id):
    for catalog_type in MANAGED_CATALOG_TYPES:
        if request.args.get(f"add_{catalog_type}") == "1":
            return catalog_type, None
        item_id = request.args.get(f"edit_{catalog_type}", type=int)
        if item_id is not None:
            return (
                catalog_type,
                _managed_catalog_item_or_404(catalog_type, item_id, owner_id),
            )
    return None, None


def _save_managed_catalog_item(catalog_type, owner_id, item, values):
    if item is None:
        model, _, _, _ = _managed_catalog_type(catalog_type)
        item = model(owner_id=owner_id) if catalog_type == "category" else model()

    selected_category_ids = (
        values.pop("category_ids", [])
        if catalog_type in {"unit", "classification"}
        else None
    )
    field_map = {
        "category": {
            "name": "category_name",
            "description": "description",
            "image_url": "image_url",
            "status": "status",
        },
        "unit": {
            "name": "unit_name",
            "abbreviation": "abbreviation",
            "measurement_type": "measurement_type",
            "conversion_value": "conversion_value",
            "status": "status",
        },
        "classification": {
            "name": "classification_name",
            "description": "description",
            "status": "status",
        },
    }
    for form_field, model_field in field_map[catalog_type].items():
        setattr(item, model_field, values[form_field])
    if catalog_type in {"unit", "classification"}:
        other_owner_categories = [
            category for category in item.categories
            if category.owner_id != owner_id
        ]
        selected_categories = db.session.scalars(
            db.select(Category).where(
                Category.owner_id == owner_id,
                Category.category_id.in_(selected_category_ids),
            )
        ).all()
        item.categories = other_owner_categories + selected_categories
    db.session.add(item)
    db.session.commit()


@owner_bp.get("/categories")
@login_required
def categories():
    owner_id = _require_approved_owner()
    category_search = request.args.get("q", "").strip()[:100]
    modal_catalog_type, modal_item = _catalog_modal_from_query(owner_id)
    return _render_categories_page(
        owner_id,
        category_search=category_search,
        modal_catalog_type=modal_catalog_type,
        modal_item=modal_item,
    )


def _render_categories_page(
    owner_id,
    category_search="",
    modal_catalog_type=None,
    modal_item=None,
    form_values=None,
    errors=None,
    status=200,
):
    if modal_catalog_type is None:
        modal_catalog_type, modal_item = _catalog_modal_from_query(owner_id)

    category_query = db.select(Category).where(Category.owner_id == owner_id)
    if category_search:
        escaped_search = (
            category_search.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        category_query = category_query.where(
            Category.category_name.ilike(f"%{escaped_search}%", escape="\\")
        )
    categories = db.session.scalars(
        category_query.order_by(Category.category_name)
    ).all()
    active_category_count = db.session.scalar(
        db.select(func.count(Category.category_id)).where(
            Category.owner_id == owner_id,
            Category.status == "active",
        )
    ) or 0
    category_listing_counts = dict(
        db.session.execute(
            db.select(Product.category_id, func.count(Product.product_id))
            .where(
                Product.owner_id == owner_id,
                Product.product_status == "active",
                Product.category_id.is_not(None),
            )
            .group_by(Product.category_id)
        ).all()
    )
    measurement_units = db.session.scalars(
        db.select(MeasurementUnit)
        .options(selectinload(MeasurementUnit.categories))
        .order_by(MeasurementUnit.status, MeasurementUnit.unit_name)
    ).all()
    classifications = db.session.scalars(
        db.select(Classification).order_by(
            Classification.status,
            Classification.classification_name,
        )
    ).all()
    classification_listing_counts = dict(
        db.session.execute(
            db.select(Product.classification_id, func.count(Product.product_id))
            .where(
                Product.owner_id == owner_id,
                Product.product_status == "active",
                Product.classification_id.is_not(None),
            )
            .group_by(Product.classification_id)
        ).all()
    )
    category_return_url = url_for(
        "owner.categories",
        q=category_search or None,
    )
    catalog_category_options = db.session.scalars(
        db.select(Category)
        .where(Category.owner_id == owner_id)
        .order_by(Category.category_name)
    ).all()
    measurement_unit_category_names = {
        unit.unit_id: [
            category.category_name
            for category in unit.categories
            if category.owner_id == owner_id
        ]
        for unit in measurement_units
    }
    catalog_dialogs = {}
    for catalog_type in MANAGED_CATALOG_TYPES:
        item = modal_item if modal_catalog_type == catalog_type else None
        item_id = (
            getattr(item, MANAGED_CATALOG_TYPES[catalog_type][1])
            if item is not None
            else None
        )
        if item_id is None:
            form_action = url_for(
                "owner.catalog_item_create",
                catalog_type=catalog_type,
                q=category_search or None,
            )
        else:
            form_action = url_for(
                "owner.catalog_item_edit",
                catalog_type=catalog_type,
                item_id=item_id,
                q=category_search or None,
            )
        listing_count = 0
        if catalog_type == "category" and item is not None:
            listing_count = db.session.scalar(
                db.select(func.count(Product.product_id)).where(
                    Product.owner_id == owner_id,
                    Product.category_id == item.category_id,
                    Product.product_status == "active",
                )
            ) or 0
        if catalog_type in {"unit", "classification"}:
            if modal_catalog_type == catalog_type and form_values is not None:
                selected_category_ids = form_values.getlist("category_ids")
            else:
                selected_category_ids = [
                    str(category.category_id)
                    for category in item.categories
                    if category.owner_id == owner_id
                ] if item is not None else []
            selected_category_names = [
                category.category_name
                for category in catalog_category_options
                if str(category.category_id) in selected_category_ids
            ]
        else:
            selected_category_ids = []
            selected_category_names = []
        catalog_dialogs[catalog_type] = {
            "item": item,
            "values": (
                form_values
                if modal_catalog_type == catalog_type and form_values is not None
                else _managed_catalog_values(catalog_type, item)
            ),
            "errors": errors or [] if modal_catalog_type == catalog_type else [],
            "action": form_action,
            "auto_open": modal_catalog_type == catalog_type,
            "listing_count": listing_count,
            "selected_category_ids": selected_category_ids,
            "selected_category_names": selected_category_names,
        }
    return (
        render_template(
            "owner/categories.html",
            current_year=datetime.now(timezone.utc).year,
            pending_quotations_count=db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            ) or 0,
            categories=categories,
            category_search=category_search,
            active_category_count=active_category_count,
            category_listing_counts=category_listing_counts,
            measurement_units=measurement_units,
            measurement_unit_category_names=measurement_unit_category_names,
            classifications=classifications,
            classification_listing_counts=classification_listing_counts,
            catalog_category_options=catalog_category_options,
            category_dialog=catalog_dialogs["category"],
            unit_dialog=catalog_dialogs["unit"],
            classification_dialog=catalog_dialogs["classification"],
            category_return_url=category_return_url,
            search_term="",
        ),
        status,
    )


@owner_bp.route("/catalog/<string:catalog_type>/new", methods=["GET", "POST"])
@login_required
def catalog_item_create(catalog_type):
    owner_id = _require_approved_owner()
    _managed_catalog_type(catalog_type)
    if request.method == "POST":
        values, errors = _validate_managed_catalog_form(catalog_type, owner_id)
        if errors:
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                form_values=request.form,
                errors=errors,
                status=400,
            )
        image_upload = values.pop("_image_upload", None)
        try:
            image_url = (
                _save_category_image(image_upload)
                if catalog_type == "category" and image_upload
                else None
            )
        except product_image_storage.ProductImageStorageError:
            current_app.logger.exception(
                "Category image upload failed | owner_id=%s",
                owner_id,
            )
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                form_values=request.form,
                errors=[
                    "Category image could not be uploaded. Check Supabase Storage configuration and try again."
                ],
                status=503,
            )
        if catalog_type == "category":
            values["image_url"] = image_url
        try:
            _save_managed_catalog_item(catalog_type, owner_id, None, values)
        except IntegrityError:
            db.session.rollback()
            _cleanup_category_image(image_url, owner_id)
            current_app.logger.warning(
                "Duplicate catalog item rejected | owner_id=%s catalog_type=%s",
                owner_id,
                catalog_type,
            )
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                form_values=request.form,
                errors=[
                    f"A {_managed_catalog_type(catalog_type)[3].lower()} "
                    "with this name already exists."
                ],
                status=400,
            )
        except SQLAlchemyError:
            db.session.rollback()
            _cleanup_category_image(image_url, owner_id)
            current_app.logger.exception(
                "Catalog item creation failed | owner_id=%s catalog_type=%s",
                owner_id,
                catalog_type,
            )
            raise
        flash(f"{_managed_catalog_type(catalog_type)[3]} added.", "success")
        return redirect(url_for("owner.categories"))
    return redirect(
        url_for(
            "owner.categories",
            **{f"add_{catalog_type}": 1},
            q=request.args.get("q") or None,
        )
    )


@owner_bp.route(
    "/catalog/<string:catalog_type>/<int:item_id>/edit",
    methods=["GET", "POST"],
)
@login_required
def catalog_item_edit(catalog_type, item_id):
    owner_id = _require_approved_owner()
    _managed_catalog_type(catalog_type)
    item = _managed_catalog_item_or_404(catalog_type, item_id, owner_id)
    if request.method == "POST":
        values, errors = _validate_managed_catalog_form(
            catalog_type,
            owner_id,
            item,
        )
        if errors:
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                modal_item=item,
                form_values=request.form,
                errors=errors,
                status=400,
            )
        image_upload = values.pop("_image_upload", None)
        previous_image_url = item.image_url if catalog_type == "category" else None
        try:
            image_url = (
                _save_category_image(image_upload)
                if catalog_type == "category" and image_upload
                else values.get("image_url")
            )
        except product_image_storage.ProductImageStorageError:
            current_app.logger.exception(
                "Category image upload failed | owner_id=%s category_id=%s",
                owner_id,
                item_id,
            )
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                modal_item=item,
                form_values=request.form,
                errors=[
                    "Category image could not be uploaded. Check Supabase Storage configuration and try again."
                ],
                status=503,
            )
        if catalog_type == "category":
            values["image_url"] = image_url
        try:
            _save_managed_catalog_item(catalog_type, owner_id, item, values)
        except IntegrityError:
            db.session.rollback()
            if image_upload:
                _cleanup_category_image(image_url, owner_id, item_id)
            current_app.logger.warning(
                "Duplicate catalog item rejected | owner_id=%s catalog_type=%s item_id=%s",
                owner_id,
                catalog_type,
                item_id,
            )
            return _render_categories_page(
                owner_id,
                category_search=request.args.get("q", "").strip()[:100],
                modal_catalog_type=catalog_type,
                modal_item=item,
                form_values=request.form,
                errors=[
                    f"A {_managed_catalog_type(catalog_type)[3].lower()} "
                    "with this name already exists."
                ],
                status=400,
            )
        except SQLAlchemyError:
            db.session.rollback()
            if image_upload:
                _cleanup_category_image(image_url, owner_id, item_id)
            current_app.logger.exception(
                "Catalog item update failed | owner_id=%s catalog_type=%s item_id=%s",
                owner_id,
                catalog_type,
                item_id,
            )
            raise
        if (
            catalog_type == "category"
            and previous_image_url
            and previous_image_url != image_url
        ):
            _cleanup_category_image(previous_image_url, owner_id, item_id)
        flash(f"{_managed_catalog_type(catalog_type)[3]} updated.", "success")
        return redirect(url_for("owner.categories"))
    return redirect(
        url_for(
            "owner.categories",
            **{f"edit_{catalog_type}": item_id},
            q=request.args.get("q") or None,
        )
    )
