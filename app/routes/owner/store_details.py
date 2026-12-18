from app.routes.owner import (
    IntegrityError,
    SQLAlchemyError,
    StoreDetails,
    _cleanup_store_image,
    _owner_layout_context,
    _require_approved_owner,
    _save_store_image,
    _validate_store_image,
    current_app,
    current_user,
    datetime_time,
    db,
    flash,
    isfinite,
    login_required,
    owner_bp,
    parseaddr,
    redirect,
    render_template,
    request,
    url_for,
)


def _store_details_form_values(store=None):
    if store is None:
        return {
            "store_name": current_user.store_name or "",
            "registered_business_name": "",
            "business_description": "",
            "business_type": "Hardware & Construction Supply",
            "tin_registration_no": "",
            "street_address": "",
            "barangay": "",
            "city_municipality": "",
            "province": "",
            "postal_code": "",
            "latitude": "",
            "longitude": "",
            "phone_number": current_user.phone or "",
            "email_address": current_user.email or "",
            "operating_days": "",
            "opening_time": "",
            "closing_time": "",
            "is_open": "open",
            "store_image_url": "",
            "remove_store_image": "0",
        }
    return {
        "store_name": store.store_name,
        "registered_business_name": store.registered_business_name or "",
        "business_description": store.business_description or "",
        "business_type": store.business_type,
        "tin_registration_no": store.tin_registration_no or "",
        "street_address": store.street_address,
        "barangay": store.barangay or "",
        "city_municipality": store.city_municipality,
        "province": store.province,
        "postal_code": store.postal_code or "",
        "latitude": str(store.latitude) if store.latitude is not None else "",
        "longitude": str(store.longitude) if store.longitude is not None else "",
        "phone_number": store.phone_number,
        "email_address": store.email_address,
        "operating_days": store.operating_days or "",
        "opening_time": store.opening_time.strftime("%H:%M") if store.opening_time else "",
        "closing_time": store.closing_time.strftime("%H:%M") if store.closing_time else "",
        "is_open": "open" if store.is_open else "closed",
        "store_image_url": store.store_image_url or "",
        "remove_store_image": "0",
    }


def _validate_store_details_form():
    form_values = {
        "store_name": request.form.get("store_name", "").strip(),
        "registered_business_name": request.form.get(
            "registered_business_name", ""
        ).strip(),
        "business_description": request.form.get("business_description", "").strip(),
        "business_type": request.form.get("business_type", "").strip(),
        "tin_registration_no": request.form.get("tin_registration_no", "").strip(),
        "street_address": request.form.get("street_address", "").strip(),
        "barangay": request.form.get("barangay", "").strip(),
        "city_municipality": request.form.get("city_municipality", "").strip(),
        "province": request.form.get("province", "").strip(),
        "postal_code": request.form.get("postal_code", "").strip(),
        "latitude": request.form.get("latitude", "").strip(),
        "longitude": request.form.get("longitude", "").strip(),
        "phone_number": request.form.get("phone_number", "").strip(),
        "email_address": request.form.get("email_address", "").strip(),
        "operating_days": request.form.get("operating_days", "").strip(),
        "opening_time": request.form.get("opening_time", "").strip(),
        "closing_time": request.form.get("closing_time", "").strip(),
        "is_open": request.form.get("is_open", "").strip(),
    }
    errors = []
    required_fields = (
        ("store_name", "Store name", 150),
        ("business_type", "Business type", 100),
        ("street_address", "Street address", 255),
        ("city_municipality", "City or municipality", 100),
        ("province", "Province", 100),
        ("phone_number", "Store phone", 50),
        ("email_address", "Business email", 150),
    )
    optional_fields = (
        ("registered_business_name", "Registered business name", 150),
        ("business_description", "Business description", 2000),
        ("tin_registration_no", "Business registration number", 50),
        ("barangay", "Barangay", 100),
        ("postal_code", "Postal code", 20),
        ("operating_days", "Operating days", 100),
    )
    for field, label, max_length in required_fields:
        value = form_values[field]
        if not value:
            errors.append(f"{label} is required.")
        elif len(value) > max_length:
            errors.append(f"{label} must be {max_length} characters or fewer.")
    for field, label, max_length in optional_fields:
        if len(form_values[field]) > max_length:
            errors.append(f"{label} must be {max_length} characters or fewer.")

    parsed_email = parseaddr(form_values["email_address"])[1]
    if form_values["email_address"] and (
        parsed_email.casefold() != form_values["email_address"].casefold()
        or "\r" in form_values["email_address"]
        or "\n" in form_values["email_address"]
    ):
        errors.append("Enter a valid business email address.")

    if bool(form_values["opening_time"]) != bool(form_values["closing_time"]):
        errors.append("Enter both opening and closing times, or leave both blank.")
    opening_time = None
    closing_time = None
    if form_values["opening_time"] and form_values["closing_time"]:
        try:
            opening_time = datetime_time.fromisoformat(form_values["opening_time"])
            closing_time = datetime_time.fromisoformat(form_values["closing_time"])
        except ValueError:
            errors.append("Enter valid opening and closing times.")
        else:
            if closing_time <= opening_time:
                errors.append("Closing time must be later than opening time.")
    if form_values["is_open"] not in {"open", "closed"}:
        errors.append("Choose whether the store is currently open or closed.")

    latitude = longitude = None
    has_latitude = bool(form_values["latitude"])
    has_longitude = bool(form_values["longitude"])
    if has_latitude != has_longitude:
        errors.append("Enter both map coordinates, or leave both blank.")
    elif has_latitude:
        try:
            latitude = float(form_values["latitude"])
            longitude = float(form_values["longitude"])
        except ValueError:
            errors.append("Enter valid numeric map coordinates.")
        else:
            if (
                not isfinite(latitude)
                or not isfinite(longitude)
                or not -90 <= latitude <= 90
                or not -180 <= longitude <= 180
            ):
                errors.append("Map coordinates must be within valid latitude and longitude ranges.")
                latitude = longitude = None

    form_values["opening_time_value"] = opening_time
    form_values["closing_time_value"] = closing_time
    form_values["latitude_value"] = latitude
    form_values["longitude_value"] = longitude
    return form_values, errors


def _render_store_details_edit(owner_id, form_values, errors=None, status=200):
    return render_template(
        "owner/store_details_edit.html",
        **_owner_layout_context(owner_id),
        form_values=form_values,
        errors=errors or [],
    ), status


@owner_bp.get("/store-details")
@login_required
def store_details():
    owner_id = _require_approved_owner()
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    return render_template(
        "owner/store_details.html",
        **_owner_layout_context(owner_id),
        store_details=store,
    )


@owner_bp.route("/store-details/edit", methods=["GET", "POST"])
@login_required
def store_details_edit():
    owner_id = _require_approved_owner()
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )
    if request.method == "GET":
        return _render_store_details_edit(
            owner_id,
            _store_details_form_values(store),
        )

    form_values, errors = _validate_store_details_form()
    form_values["store_image_url"] = store.store_image_url if store else ""
    form_values["remove_store_image"] = request.form.get(
        "remove_store_image",
        "0",
    )
    if form_values["remove_store_image"] not in {"0", "1"}:
        errors.append("Choose a valid store image action.")

    image_upload, image_error = _validate_store_image()
    if image_error:
        errors.append(image_error)
    if image_upload and form_values["remove_store_image"] == "1":
        errors.append("Upload a new store image or remove the current image, not both.")

    if errors:
        return _render_store_details_edit(
            owner_id,
            form_values,
            errors=errors,
            status=400,
        )

    if store is None:
        store = StoreDetails(owner_id=owner_id)
    previous_store_image_url = store.store_image_url
    uploaded_store_image_url = None
    if image_upload:
        try:
            uploaded_store_image_url = _save_store_image(image_upload)
        except OSError:
            current_app.logger.exception(
                "Store image upload failed | owner_id=%s",
                owner_id,
            )
            return _render_store_details_edit(
                owner_id,
                form_values,
                errors=["Store image could not be uploaded. Please try again."],
                status=500,
            )

    nullable_fields = {
        "registered_business_name",
        "business_description",
        "tin_registration_no",
        "barangay",
        "postal_code",
        "operating_days",
    }
    for field in (
        "store_name",
        "registered_business_name",
        "business_description",
        "business_type",
        "tin_registration_no",
        "street_address",
        "barangay",
        "city_municipality",
        "province",
        "postal_code",
        "phone_number",
        "email_address",
        "operating_days",
    ):
        value = form_values[field]
        if field in nullable_fields and not value:
            value = None
        setattr(store, field, value)
    store.opening_time = form_values["opening_time_value"]
    store.closing_time = form_values["closing_time_value"]
    store.latitude = form_values["latitude_value"]
    store.longitude = form_values["longitude_value"]
    if uploaded_store_image_url:
        store.store_image_url = uploaded_store_image_url
    elif form_values["remove_store_image"] == "1":
        store.store_image_url = None
    store.is_open = form_values["is_open"] == "open"
    current_user.store_name = store.store_name
    current_user.store_location = f"{store.city_municipality}, {store.province}"
    db.session.add(store)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        _cleanup_store_image(uploaded_store_image_url, owner_id)
        current_app.logger.exception(
            "Store details save failed due to a database constraint | owner_id=%s",
            owner_id,
        )
        return _render_store_details_edit(
            owner_id,
            form_values,
            errors=["Store details could not be saved. Please review the information and try again."],
            status=400,
        )
    except SQLAlchemyError:
        db.session.rollback()
        _cleanup_store_image(uploaded_store_image_url, owner_id)
        current_app.logger.exception(
            "Store details save failed due to a database error | owner_id=%s",
            owner_id,
        )
        raise

    if (
        previous_store_image_url
        and (uploaded_store_image_url or form_values["remove_store_image"] == "1")
    ):
        _cleanup_store_image(previous_store_image_url, owner_id)

    if uploaded_store_image_url:
        flash("Store details and cover photo saved.", "success")
    elif form_values["remove_store_image"] == "1":
        flash("Store details saved and cover photo removed.", "success")
    elif store.store_image_url:
        flash("Store details saved.", "success")
    else:
        flash(
            "Store details saved, but no cover photo was selected.",
            "warning",
        )

    return redirect(url_for("owner.store_details"))
