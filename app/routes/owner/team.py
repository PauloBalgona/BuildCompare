from decimal import Decimal, InvalidOperation

from app.models.order_cases import CODCollection
from app.routes import owner as owner_routes
from app.routes.owner import (
    DELIVERY_PAGE_SIZE,
    DELIVERY_PERMISSION_KEYS,
    REPORT_TIMEZONE,
    STAFF_PERMISSION_KEYS,
    TEAM_PERMISSION_DESCRIPTIONS,
    TEAM_PERMISSION_LABELS,
    UTC,
    AccountStatus,
    Category,
    Delivery,
    Driver,
    IntegrityError,
    Order,
    Payment,
    PriceHistory,
    Product,
    Quotation,
    SQLAlchemyError,
    StockMovement,
    StoreDetails,
    User,
    UserRole,
    WalkInSale,
    WalkInSaleItem,
    _owner_layout_context,
    _refresh_delivery_driver,
    _require_approved_owner,
    _require_approved_store_staff,
    abort,
    and_,
    case,
    ceil,
    current_app,
    current_user,
    datetime,
    datetime_time,
    db,
    default_team_permissions,
    flash,
    func,
    generate_team_invite_token,
    joinedload,
    json,
    jsonify,
    login_required,
    or_,
    owner_bp,
    parseaddr,
    publish_delivery_status,
    redirect,
    render_template,
    request,
    session,
    team_permissions_for,
    timedelta,
    timezone,
    url_for,
    uuid4,
    validate_strong_password,
)
from app.services.order_evidence import (
    OrderEvidenceError,
    delete_private_order_image,
    save_private_order_image,
)
from app.services.order_workflow import (
    notify_customer_order_status,
    record_order_activity,
    transition_order_status,
)


@owner_bp.route("/account-settings", methods=["GET", "POST"])
@login_required
def account_settings():
    owner_id = _require_approved_owner()
    form_values = {
        "first_name": current_user.first_name,
        "last_name": current_user.last_name,
        "phone": current_user.phone or "",
    }
    errors = []
    error_action = ""

    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "profile":
            error_action = action
            form_values = {
                "first_name": request.form.get("first_name", "").strip(),
                "last_name": request.form.get("last_name", "").strip(),
                "phone": request.form.get("phone", "").strip(),
            }
            if not form_values["first_name"] or len(form_values["first_name"]) > 100:
                errors.append("First name is required and must be 100 characters or fewer.")
            if not form_values["last_name"] or len(form_values["last_name"]) > 100:
                errors.append("Last name is required and must be 100 characters or fewer.")
            if len(form_values["phone"]) > 30:
                errors.append("Phone number must be 30 characters or fewer.")

            if not errors:
                current_user.first_name = form_values["first_name"]
                current_user.last_name = form_values["last_name"]
                current_user.phone = form_values["phone"] or None
                try:
                    db.session.commit()
                except SQLAlchemyError:
                    db.session.rollback()
                    current_app.logger.exception(
                        "Owner account profile update failed | user_id=%s",
                        owner_id,
                    )
                    raise
                flash("Your account details were updated.", "success")
                return redirect(url_for("owner.account_settings"))
        elif action == "password":
            error_action = action
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")
            if not all((current_password, new_password, confirm_password)):
                errors.append("Complete all password fields to change your password.")
            elif not current_user.check_password(current_password):
                errors.append("Your current password is incorrect.")
            else:
                password_error = validate_strong_password(new_password)
                if password_error:
                    errors.append(password_error)
                elif new_password != confirm_password:
                    errors.append("New passwords do not match.")

            if not errors:
                current_user.set_password(new_password)
                current_user.auth_version += 1
                try:
                    db.session.commit()
                except SQLAlchemyError:
                    db.session.rollback()
                    current_app.logger.exception(
                        "Owner account password update failed | user_id=%s",
                        owner_id,
                    )
                    raise
                session["_auth_version"] = current_user.auth_version
                session["_user_id"] = current_user.get_id()
                flash("Your password was updated.", "success")
                return redirect(url_for("owner.account_settings", _anchor="password-security"))
        else:
            abort(400, description="Choose a valid account settings action.")

    return render_template(
        "owner/account_settings.html",
        **_owner_layout_context(owner_id),
        form_values=form_values,
        errors=errors,
        error_action=error_action,
    ), 400 if errors else 200


def _team_account_status(user):
    if user.role == UserRole.OWNER.value:
        return "Active"
    if user.account_status == AccountStatus.PENDING.value:
        return "Invited"
    return "Active" if user.is_active else "Inactive"


def _render_team_access_page(
    owner_id,
    *,
    active_filter="all",
    search_term="",
    create_open=False,
    invite_values=None,
    errors=None,
    status=200,
):
    owner = db.session.get(User, owner_id)
    members = db.session.scalars(
        db.select(User)
        .where(
            User.owner_id == owner_id,
            User.role.in_((UserRole.STAFF.value, UserRole.DELIVERY.value)),
        )
        .order_by(User.first_name, User.last_name, User.id)
    ).all()
    accounts = [owner, *members]
    account_rows = [
        {
            "user": account,
            "status": _team_account_status(account),
            "is_owner": account.id == owner_id,
        }
        for account in accounts
    ]
    counts = {
        "all": len(account_rows),
        "staff": sum(row["user"].role == UserRole.STAFF.value for row in account_rows),
        "delivery": sum(
            row["user"].role == UserRole.DELIVERY.value for row in account_rows
        ),
        "invited": sum(row["status"] == "Invited" for row in account_rows),
        "active": sum(row["status"] == "Active" for row in account_rows),
    }
    if active_filter == "staff":
        account_rows = [
            row for row in account_rows if row["user"].role == UserRole.STAFF.value
        ]
    elif active_filter == "delivery":
        account_rows = [
            row for row in account_rows if row["user"].role == UserRole.DELIVERY.value
        ]
    elif active_filter == "invited":
        account_rows = [row for row in account_rows if row["status"] == "Invited"]

    if search_term:
        normalized_term = search_term.casefold()
        account_rows = [
            row
            for row in account_rows
            if normalized_term
            in " ".join(
                (
                    row["user"].full_name,
                    row["user"].email,
                    row["user"].role,
                )
            ).casefold()
        ]

    return (
        render_template(
            "owner/team_access.html",
            **_owner_layout_context(owner_id),
            accounts=account_rows,
            counts=counts,
            active_filter=active_filter,
            search_term=search_term,
            create_open=create_open,
            invite_values=invite_values
            or {"first_name": "", "last_name": "", "email": "", "phone": "", "role": "staff"},
            form_errors=errors or [],
        ),
        status,
    )


def _send_team_invitation(user, owner):
    token = generate_team_invite_token(
        current_app.config["SECRET_KEY"],
        user.id,
        owner.id,
        user.auth_version,
    )
    invite_link = url_for(
        "auth.accept_team_invitation",
        token=token,
        _external=True,
    )
    role_label = "staff" if user.role == UserRole.STAFF.value else "delivery driver"
    store_name = owner.store_name or owner.full_name
    text_body = (
        f"Hi {user.first_name},\n\n"
        f"{owner.full_name} invited you to join {store_name} on BuildCompare "
        f"as a {role_label}.\n\n"
        f"Set your password and activate your account using this link "
        f"(valid for 7 days):\n{invite_link}\n\n"
        "If you were not expecting this invitation, you can ignore this email."
    )
    html_body = render_template(
        "emails/team_invitation.html",
        user=user,
        owner=owner,
        store_name=store_name,
        role_label=role_label,
        invite_link=invite_link,
    )
    return owner_routes.send_platform_email(
        user.email,
        f"Invitation to join {store_name} on BuildCompare",
        text_body,
        html_body,
    )


@owner_bp.route("/team", methods=["GET", "POST"])
@login_required
def team_access():
    owner_id = _require_approved_owner()
    active_filter = request.args.get("filter", "all").strip().lower()
    if active_filter not in {"all", "staff", "delivery", "invited"}:
        abort(400)
    search_term = request.args.get("q", "").strip()[:100]

    if request.method == "POST":
        invite_values = {
            "first_name": request.form.get("first_name", "").strip(),
            "last_name": request.form.get("last_name", "").strip(),
            "email": request.form.get("email", "").strip().lower(),
            "phone": request.form.get("phone", "").strip(),
            "role": request.form.get("role", "").strip().lower(),
        }
        errors = []
        if not invite_values["first_name"] or len(invite_values["first_name"]) > 100:
            errors.append("First name is required and must be 100 characters or fewer.")
        if not invite_values["last_name"] or len(invite_values["last_name"]) > 100:
            errors.append("Last name is required and must be 100 characters or fewer.")
        parsed_email = parseaddr(invite_values["email"])[1]
        if (
            not invite_values["email"]
            or len(invite_values["email"]) > 255
            or parsed_email.casefold() != invite_values["email"].casefold()
            or "@" not in invite_values["email"]
        ):
            errors.append("Enter a valid email address.")
        if len(invite_values["phone"]) > 30:
            errors.append("Phone number must be 30 characters or fewer.")
        if invite_values["role"] not in {
            UserRole.STAFF.value,
            UserRole.DELIVERY.value,
        }:
            errors.append("Choose Staff or Delivery driver.")
        if not errors and db.session.scalar(
            db.select(User.id).where(User.email == invite_values["email"])
        ):
            errors.append("An account already exists with that email address.")

        if errors:
            return _render_team_access_page(
                owner_id,
                active_filter=active_filter,
                search_term=search_term,
                create_open=True,
                invite_values=invite_values,
                errors=errors,
                status=400,
            )

        member = User(
            first_name=invite_values["first_name"],
            last_name=invite_values["last_name"],
            email=invite_values["email"],
            phone=invite_values["phone"] or None,
            role=invite_values["role"],
            account_status=AccountStatus.PENDING.value,
            owner_id=owner_id,
            is_active=False,
            team_permissions=default_team_permissions(invite_values["role"]),
        )
        member.set_password(uuid4().hex)
        db.session.add(member)
        try:
            db.session.flush()
            if member.role == UserRole.DELIVERY.value:
                db.session.add(
                    Driver(
                        owner_id=owner_id,
                        user_id=member.id,
                        driver_name=member.full_name,
                        phone_number=member.phone,
                    )
                )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return _render_team_access_page(
                owner_id,
                active_filter=active_filter,
                search_term=search_term,
                create_open=True,
                invite_values=invite_values,
                errors=["An account already exists with that email address."],
                status=409,
            )
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Team invitation account creation failed | owner_id=%s",
                owner_id,
            )
            raise

        owner = db.session.get(User, owner_id)
        if _send_team_invitation(member, owner):
            flash(f"Invitation sent to {member.email}.", "success")
        else:
            flash(
                f"The account for {member.email} was created, but the invitation email could not be sent. Check email settings and resend the invite.",
                "warning",
            )
        return redirect(url_for("owner.team_access", filter=active_filter))

    return _render_team_access_page(
        owner_id,
        active_filter=active_filter,
        search_term=search_term,
        create_open=request.args.get("create") == "1",
    )


@owner_bp.route("/team/<int:member_id>", methods=["GET", "POST"])
@login_required
def team_member_manage(member_id):
    owner_id = _require_approved_owner()
    member = db.session.scalar(
        db.select(User).where(
            User.id == member_id,
            User.owner_id == owner_id,
            User.role.in_((UserRole.STAFF.value, UserRole.DELIVERY.value)),
        )
    )
    if member is None:
        abort(404)

    if request.method == "POST":
        action = request.form.get("action", "")
        if action == "change_role":
            role = request.form.get("role", "").strip().lower()
            if role not in {UserRole.STAFF.value, UserRole.DELIVERY.value}:
                flash("Choose Staff or Delivery driver.", "danger")
                return redirect(url_for("owner.team_member_manage", member_id=member.id))
            if role == UserRole.STAFF.value and member.role == UserRole.DELIVERY.value:
                driver = db.session.scalar(
                    db.select(Driver).where(Driver.user_id == member.id)
                )
                if driver and db.session.scalar(
                    db.select(Delivery.delivery_id).where(
                        Delivery.driver_id == driver.driver_id,
                        Delivery.status.in_(("scheduled", "out_for_delivery")),
                    ).limit(1)
                ):
                    flash(
                        "Reassign or complete this driver's active deliveries before changing their role.",
                        "warning",
                    )
                    return redirect(
                        url_for("owner.team_member_manage", member_id=member.id)
                    )
                if driver:
                    driver.availability_status = "offline"
            member.role = role
            member.team_permissions = default_team_permissions(role)
            member.auth_version += 1
            if role == UserRole.DELIVERY.value:
                driver = db.session.scalar(
                    db.select(Driver).where(Driver.user_id == member.id)
                )
                if driver is None:
                    db.session.add(
                        Driver(
                            owner_id=owner_id,
                            user_id=member.id,
                            driver_name=member.full_name,
                            phone_number=member.phone,
                        )
                    )
                elif driver.availability_status == "offline":
                    driver.availability_status = "available"
        elif action == "save_permissions":
            permission_keys = tuple(default_team_permissions(member.role))
            selected_permissions = set(request.form.getlist("permission"))
            if selected_permissions - set(permission_keys):
                abort(400)
            updated_permissions = {
                permission: permission in selected_permissions
                for permission in permission_keys
            }
            if team_permissions_for(member) != updated_permissions:
                member.auth_version += 1
            member.team_permissions = updated_permissions
        elif action in {"deactivate", "activate"}:
            if member.account_status != AccountStatus.APPROVED.value:
                flash("Pending invitations must be accepted before access can be changed.", "warning")
                return redirect(url_for("owner.team_member_manage", member_id=member.id))
            if action == "deactivate" and member.role == UserRole.DELIVERY.value:
                driver = db.session.scalar(
                    db.select(Driver).where(Driver.user_id == member.id)
                )
                if driver and db.session.scalar(
                    db.select(Delivery.delivery_id).where(
                        Delivery.driver_id == driver.driver_id,
                        Delivery.status.in_(("scheduled", "out_for_delivery")),
                    ).limit(1)
                ):
                    flash(
                        "Reassign or complete this driver's active deliveries before deactivating the account.",
                        "warning",
                    )
                    return redirect(
                        url_for("owner.team_member_manage", member_id=member.id)
                    )
                if driver:
                    driver.availability_status = "offline"
            member.is_active = action == "activate"
            if action == "deactivate":
                member.auth_version += 1
            if action == "activate" and member.role == UserRole.DELIVERY.value:
                driver = db.session.scalar(
                    db.select(Driver).where(Driver.user_id == member.id)
                )
                if driver and driver.availability_status == "offline":
                    driver.availability_status = "available"
        else:
            abort(400)

        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Team member update failed | owner_id=%s member_id=%s action=%s",
                owner_id,
                member.id,
                action,
            )
            raise
        flash("Team member access updated.", "success")
        return redirect(url_for("owner.team_access"))

    permission_keys = (
        STAFF_PERMISSION_KEYS
        if member.role == UserRole.STAFF.value
        else DELIVERY_PERMISSION_KEYS
    )
    member_permissions = team_permissions_for(member)
    permission_rows = [
        {
            "key": permission,
            "label": TEAM_PERMISSION_LABELS[permission],
            "description": TEAM_PERMISSION_DESCRIPTIONS[permission],
            "enabled": permission in default_team_permissions(member.role),
            "checked": member_permissions.get(permission, False),
        }
        for permission in permission_keys
    ]
    return render_template(
        "owner/team_member_manage.html",
        **_owner_layout_context(owner_id),
        member=member,
        status_label=_team_account_status(member),
        permission_rows=permission_rows,
    )


@owner_bp.post("/team/<int:member_id>/resend")
@login_required
def team_member_resend_invite(member_id):
    owner_id = _require_approved_owner()
    member = db.session.scalar(
        db.select(User).where(
            User.id == member_id,
            User.owner_id == owner_id,
            User.role.in_((UserRole.STAFF.value, UserRole.DELIVERY.value)),
            User.account_status == AccountStatus.PENDING.value,
            User.is_active.is_(False),
        )
    )
    if member is None:
        abort(404)

    member.auth_version += 1
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception(
            "Team invitation rotation failed | owner_id=%s member_id=%s",
            owner_id,
            member_id,
        )
        raise

    owner = db.session.get(User, owner_id)
    if _send_team_invitation(member, owner):
        flash(f"Invitation resent to {member.email}.", "success")
    else:
        flash(
            f"The invitation for {member.email} could not be sent. Check email settings and try again.",
            "warning",
        )
    return redirect(url_for("owner.team_access", filter="invited"))


def _staff_live_version(owner_id, member):
    if member.role == UserRole.OWNER.value:
        permissions = {
            "products": True,
            "inventory": True,
            "quotations": True,
            "orders": True,
            "walk_in_sales": True,
            "payments": True,
            "delivery_coordinations": True,
        }
    else:
        permissions = team_permissions_for(member)
    expressions = [
        db.select(User.updated_at).where(User.id == member.id).scalar_subquery(),
        db.select(User.role).where(User.id == member.id).scalar_subquery(),
        db.select(User.account_status).where(User.id == member.id).scalar_subquery(),
        db.select(User.is_active).where(User.id == member.id).scalar_subquery(),
    ]
    add_store_state = db.select(
        func.max(StoreDetails.updated_at)
    ).where(StoreDetails.owner_id == owner_id).scalar_subquery()
    expressions.append(add_store_state)

    def add_owner_model_state(
        model,
        primary_key,
        timestamp_column=None,
        extra_filter=None,
    ):
        state_columns = [
            func.count(primary_key),
            func.max(primary_key),
        ]
        if timestamp_column is not None:
            state_columns.append(func.max(timestamp_column))
        filters = [model.owner_id == owner_id]
        if extra_filter is not None:
            filters.append(extra_filter)
        aggregate = db.select(*state_columns).where(*filters).subquery()
        expressions.extend(
            db.select(aggregate.c[column_index]).scalar_subquery()
            for column_index in range(len(state_columns))
        )

    if permissions.get("products") or permissions.get("inventory"):
        add_owner_model_state(Product, Product.product_id, Product.updated_at)
    if member.role == UserRole.OWNER.value:
        add_owner_model_state(
            User,
            User.id,
            User.updated_at,
            and_(
                User.owner_id == owner_id,
                User.role.in_((UserRole.STAFF.value, UserRole.DELIVERY.value)),
            ),
        )
        add_owner_model_state(Category, Category.category_id, Category.updated_at)
        price_history_state = (
            db.select(
                func.count(PriceHistory.price_history_id),
                func.max(PriceHistory.price_history_id),
                func.max(PriceHistory.changed_at),
            )
            .join(Product, Product.product_id == PriceHistory.product_id)
            .where(Product.owner_id == owner_id)
            .subquery()
        )
        expressions.extend(
            db.select(price_history_state.c[column_index]).scalar_subquery()
            for column_index in range(3)
        )
    if permissions.get("orders"):
        add_owner_model_state(Order, Order.order_id, Order.updated_at)
    elif permissions.get("delivery_coordinations"):
        add_owner_model_state(
            Order,
            Order.order_id,
            Order.updated_at,
            Order.order_id.in_(
                db.select(Delivery.order_id).where(Delivery.owner_id == owner_id)
            ),
        )
    elif member.role == UserRole.DELIVERY.value and permissions.get("assigned_deliveries"):
        driver_id = db.session.scalar(
            db.select(Driver.driver_id).where(
                Driver.owner_id == owner_id,
                Driver.user_id == member.id,
            )
        )
        if driver_id is not None:
            add_owner_model_state(
                Order,
                Order.order_id,
                Order.updated_at,
                Order.order_id.in_(
                    db.select(Delivery.order_id).where(
                        Delivery.owner_id == owner_id,
                        Delivery.driver_id == driver_id,
                    )
                ),
            )

    if permissions.get("quotations"):
        add_owner_model_state(
            Quotation,
            Quotation.quotation_id,
            Quotation.updated_at,
        )
    if permissions.get("payments"):
        add_owner_model_state(Payment, Payment.payment_id, Payment.created_at)
    if permissions.get("delivery_coordinations"):
        add_owner_model_state(Delivery, Delivery.delivery_id, Delivery.updated_at)
        active_driver_filter = or_(
            Driver.user_id.is_(None),
            and_(
                User.role == UserRole.DELIVERY.value,
                User.account_status == AccountStatus.APPROVED.value,
                User.is_active.is_(True),
            ),
        )
        expressions.extend(
            db.select(func.count(Driver.driver_id))
            .outerjoin(User, Driver.user_id == User.id)
            .where(
                Driver.owner_id == owner_id,
                active_driver_filter,
                Driver.availability_status == status,
            )
            .scalar_subquery()
            for status in ("available", "on_delivery", "offline")
        )
    elif member.role == UserRole.DELIVERY.value and permissions.get("assigned_deliveries"):
        driver_id = db.session.scalar(
            db.select(Driver.driver_id).where(
                Driver.owner_id == owner_id,
                Driver.user_id == member.id,
            )
        )
        if driver_id is not None:
            add_owner_model_state(
                Delivery,
                Delivery.delivery_id,
                Delivery.updated_at,
                Delivery.driver_id == driver_id,
            )

    if permissions.get("inventory"):
        movement_state = (
            db.select(
                func.count(StockMovement.movement_id),
                func.max(StockMovement.movement_id),
                func.max(StockMovement.created_at),
            )
            .join(Product, Product.product_id == StockMovement.product_id)
            .where(Product.owner_id == owner_id)
            .subquery()
        )
        expressions.extend(
            db.select(movement_state.c[column_index]).scalar_subquery()
            for column_index in range(3)
        )

    if permissions.get("walk_in_sales"):
        add_owner_model_state(
            WalkInSale,
            WalkInSale.sale_id,
            WalkInSale.created_at,
        )
        expressions.extend(
            db.select(func.sum(column))
            .where(WalkInSale.owner_id == owner_id)
            .scalar_subquery()
            for column in (
                WalkInSale.total_amount,
                WalkInSale.amount_received,
                WalkInSale.change_due,
            )
        )
        sale_item_state = (
            db.select(
                func.count(WalkInSaleItem.sale_item_id),
                func.max(WalkInSaleItem.sale_item_id),
                func.sum(WalkInSaleItem.quantity),
                func.sum(WalkInSaleItem.line_total),
            )
            .join(WalkInSale, WalkInSale.sale_id == WalkInSaleItem.sale_id)
            .where(WalkInSale.owner_id == owner_id)
            .subquery()
        )
        expressions.extend(
            db.select(sale_item_state.c[column_index]).scalar_subquery()
            for column_index in range(4)
        )
        expressions.extend(
            db.select(
                func.sum(case((WalkInSale.status == status, 1), else_=0))
            )
            .where(WalkInSale.owner_id == owner_id)
            .scalar_subquery()
            for status in ("unsaved", "completed", "cancelled")
        )

    values = db.session.execute(db.select(*expressions)).one()
    serialized_values = [
        (
            value.isoformat()
            if hasattr(value, "isoformat")
            else str(value)
            if isinstance(value, Decimal)
            else value
        )
        for value in values
    ]
    return json.dumps(
        {
            "member": {
                "permissions": permissions,
                "name": member.full_name,
                "phone": member.phone,
                "updated_at": (
                    member.updated_at.isoformat() if member.updated_at else None
                ),
                "role": member.role,
                "account_status": member.account_status,
                "is_active": member.is_active,
            },
            "owner_data": serialized_values,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


@owner_bp.get("/team/live-state")
@login_required
def team_live_state():
    if current_user.role not in {UserRole.STAFF.value, UserRole.DELIVERY.value}:
        abort(403)
    owner_id = _require_approved_store_staff()
    return jsonify(version=_staff_live_version(owner_id, current_user))


@owner_bp.get("/live-state")
@login_required
def owner_live_state():
    owner_id = _require_approved_owner()
    return jsonify(version=_staff_live_version(owner_id, current_user))


@owner_bp.get("/team/workspace")
@login_required
def team_workspace():
    if current_user.role == UserRole.STAFF.value:
        owner_id = _require_approved_store_staff()
        permissions = team_permissions_for(current_user)
        search_term = request.args.get("q", "").strip()[:100]
        today = datetime.now(REPORT_TIMEZONE).date()
        today_start = datetime.combine(
            today,
            datetime_time.min,
            tzinfo=REPORT_TIMEZONE,
        ).astimezone(timezone.utc)
        tomorrow_start = today_start + timedelta(days=1)

        open_orders = []
        open_order_count = 0
        if permissions.get("orders"):
            assigned_order_filter = Order.assigned_staff_id == current_user.id
            order_query = db.select(Order).where(
                Order.owner_id == owner_id,
                assigned_order_filter,
                Order.order_status.in_(Order.OPEN_STATUSES),
            )
            if search_term:
                escaped_search = (
                    search_term.replace("\\", "\\\\")
                    .replace("%", "\\%")
                    .replace("_", "\\_")
                )
                search_pattern = f"%{escaped_search}%"
                order_query = order_query.where(
                    or_(
                        Order.order_id.ilike(search_pattern, escape="\\"),
                        Order.customer_name.ilike(search_pattern, escape="\\"),
                    )
                )
            open_order_count = db.session.scalar(
                db.select(func.count(Order.order_id)).where(
                    Order.owner_id == owner_id,
                    assigned_order_filter,
                    Order.order_status.in_(Order.OPEN_STATUSES),
                )
            ) or 0
            open_orders = db.session.scalars(
                order_query.order_by(
                    Order.created_at.desc(),
                    Order.order_id.desc(),
                ).limit(5)
            ).all()

        low_stock_products = []
        low_stock_count = 0
        if permissions.get("inventory"):
            low_stock_filter = (
                Product.owner_id == owner_id,
                Product.product_status == "active",
                Product.stock_quantity <= Product.low_stock_threshold,
            )
            low_stock_count = db.session.scalar(
                db.select(func.count(Product.product_id)).where(*low_stock_filter)
            ) or 0
            low_stock_products = db.session.scalars(
                db.select(Product)
                .options(joinedload(Product.measurement_unit))
                .where(*low_stock_filter)
                .order_by(
                    Product.stock_quantity.asc(),
                    Product.product_name.asc(),
                )
                .limit(5)
            ).all()

        pending_quotations_count = (
            db.session.scalar(
                db.select(func.count(Quotation.quotation_id)).where(
                    Quotation.owner_id == owner_id,
                    Quotation.status == "to_review",
                )
            )
            or 0
            if permissions.get("quotations")
            else 0
        )
        walk_in_sales_today = (
            db.session.scalar(
                db.select(func.count(WalkInSale.sale_id)).where(
                    WalkInSale.owner_id == owner_id,
                    WalkInSale.status == "completed",
                    WalkInSale.created_at >= today_start,
                    WalkInSale.created_at < tomorrow_start,
                )
            )
            or 0
            if permissions.get("walk_in_sales")
            else 0
        )
        payment_records_today = (
            db.session.scalar(
                db.select(func.count(Payment.payment_id)).where(
                    Payment.owner_id == owner_id,
                    Payment.created_at >= today_start,
                    Payment.created_at < tomorrow_start,
                )
            )
            or 0
            if permissions.get("payments")
            else 0
        )
        active_delivery_count = (
            db.session.scalar(
                db.select(func.count(Delivery.delivery_id)).where(
                    Delivery.owner_id == owner_id,
                    Delivery.status.in_(("scheduled", "out_for_delivery")),
                )
            )
            or 0
            if permissions.get("delivery_coordinations")
            else 0
        )
        store = db.session.scalar(
            db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
        )
        layout_context = {
            "current_year": datetime.now(UTC).year,
            "store": store,
            "staff_live_version": _staff_live_version(owner_id, current_user),
        }
        return render_template(
            "staff/team_workspace.html",
            **layout_context,
            role="staff",
            permissions=permissions,
            deliveries=[],
            search_term=search_term,
            dashboard_date=datetime.now(REPORT_TIMEZONE).strftime("%A, %d %B %Y"),
            dashboard_date_iso=datetime.now(REPORT_TIMEZONE).date().isoformat(),
            open_order_count=open_order_count,
            open_orders=open_orders,
            low_stock_count=low_stock_count,
            low_stock_products=low_stock_products,
            pending_quotations_count=pending_quotations_count,
            walk_in_sales_today=walk_in_sales_today,
            payment_records_today=payment_records_today,
            active_delivery_count=active_delivery_count,
        )
    if (
        current_user.role != UserRole.DELIVERY.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or current_user.owner_id is None
    ):
        abort(403)

    owner = db.session.scalar(
        db.select(User).where(
            User.id == current_user.owner_id,
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        )
    )
    driver = db.session.scalar(
        db.select(Driver).where(
            Driver.user_id == current_user.id,
            Driver.owner_id == current_user.owner_id,
        )
    )
    if owner is None or driver is None:
        abort(403)
    permissions = team_permissions_for(current_user)
    deliveries = []
    total_count = 0
    requested_page = max(1, request.args.get("page", 1, type=int) or 1)
    total_pages = 1
    page = 1
    if permissions.get("assigned_deliveries", False):
        delivery_filters = (
            Delivery.owner_id == owner.id,
            Delivery.driver_id == driver.driver_id,
            Delivery.status.in_(("scheduled", "out_for_delivery")),
        )
        total_count = db.session.scalar(
            db.select(func.count(Delivery.delivery_id)).where(*delivery_filters)
        ) or 0
        total_pages = max(1, ceil(total_count / DELIVERY_PAGE_SIZE))
        page = min(requested_page, total_pages)
        deliveries = db.session.scalars(
            db.select(Delivery)
            .options(joinedload(Delivery.order))
            .where(*delivery_filters)
            .order_by(Delivery.delivery_date, Delivery.delivery_id)
            .limit(DELIVERY_PAGE_SIZE)
            .offset((page - 1) * DELIVERY_PAGE_SIZE)
        ).all()
    return render_template(
        "delivery/team_workspace.html",
        **_owner_layout_context(owner.id),
        role="delivery",
        permissions=permissions,
        deliveries=deliveries,
        total_count=total_count,
        page=page,
        total_pages=total_pages,
        page_numbers=range(
            max(1, page - 2),
            min(total_pages, page + 2) + 1,
        ),
    )


@owner_bp.route("/team/account", methods=["GET", "POST"])
@login_required
def team_account():
    if (
        current_user.role not in {UserRole.STAFF.value, UserRole.DELIVERY.value}
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or current_user.owner_id is None
    ):
        abort(403)
    owner = db.session.scalar(
        db.select(User).where(
            User.id == current_user.owner_id,
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        )
    )
    if owner is None:
        abort(403)

    errors = []
    form_values = {
        "first_name": current_user.first_name,
        "last_name": current_user.last_name,
        "phone": current_user.phone or "",
    }
    password_updated = False
    if request.method == "POST":
        form_values = {
            "first_name": request.form.get("first_name", "").strip(),
            "last_name": request.form.get("last_name", "").strip(),
            "phone": request.form.get("phone", "").strip(),
        }
        if not form_values["first_name"] or len(form_values["first_name"]) > 100:
            errors.append("First name is required and must be 100 characters or fewer.")
        if not form_values["last_name"] or len(form_values["last_name"]) > 100:
            errors.append("Last name is required and must be 100 characters or fewer.")
        if len(form_values["phone"]) > 30:
            errors.append("Phone number must be 30 characters or fewer.")
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        password_fields = (current_password, new_password, confirm_password)
        password_updated = any(password_fields)
        if password_updated:
            if not all(password_fields):
                errors.append("Complete all password fields to change your password.")
            elif not current_user.check_password(current_password):
                errors.append("Your current password is incorrect.")
            else:
                password_error = validate_strong_password(new_password)
                if password_error:
                    errors.append(password_error)
                elif new_password != confirm_password:
                    errors.append("New passwords do not match.")
        if errors:
            return render_template(
                "staff/account.html",
                **_owner_layout_context(owner.id),
                owner=owner,
                form_values=form_values,
                errors=errors,
                permission_labels=TEAM_PERMISSION_LABELS,
                permission_descriptions=TEAM_PERMISSION_DESCRIPTIONS,
            ), 400

        current_user.first_name = form_values["first_name"]
        current_user.last_name = form_values["last_name"]
        current_user.phone = form_values["phone"] or None
        if password_updated:
            current_user.set_password(new_password)
            current_user.auth_version += 1
        if current_user.role == UserRole.DELIVERY.value:
            driver = db.session.scalar(
                db.select(Driver).where(
                    Driver.user_id == current_user.id,
                    Driver.owner_id == owner.id,
                )
            )
            if driver:
                driver.driver_name = current_user.full_name
                driver.phone_number = current_user.phone
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception(
                "Team account profile update failed | user_id=%s",
                current_user.id,
            )
            raise
        if password_updated:
            session["_auth_version"] = current_user.auth_version
            session["_user_id"] = current_user.get_id()
        flash(
            "Your account and password were updated."
            if password_updated
            else "Your account details were updated.",
            "success",
        )
        return redirect(url_for("owner.team_account"))

    return render_template(
        "staff/account.html",
        **_owner_layout_context(owner.id),
        owner=owner,
        form_values=form_values,
        errors=errors,
        permission_labels=TEAM_PERMISSION_LABELS,
        permission_descriptions=TEAM_PERMISSION_DESCRIPTIONS,
    )


def _capture_delivery_handoff(delivery):
    if not delivery.items:
        raise ValueError("This delivery has no product quantities to confirm.")
    receiver_name = request.form.get("receiver_name", "").strip()
    if not receiver_name or len(receiver_name) > 150:
        raise ValueError("Enter the name of the person who received the order.")

    delivered_quantities = []
    for item in delivery.items:
        raw_quantity = request.form.get(
            f"delivered_quantity_{item.delivery_item_id}",
            "",
        ).strip()
        if not raw_quantity.isdecimal():
            raise ValueError("Enter delivered quantities for every product.")
        quantity = int(raw_quantity)
        if quantity > item.quantity:
            raise ValueError("Delivered quantities cannot exceed the ordered quantities.")
        delivered_quantities.append((item, quantity))
    if not any(quantity for _, quantity in delivered_quantities):
        raise ValueError("Record at least one delivered product quantity.")

    proof_upload = request.files.get("proof_of_delivery")
    if proof_upload is None or not proof_upload.filename:
        raise ValueError("Upload a delivery photo before confirming handoff.")
    proof_key, _, _ = save_private_order_image(proof_upload)
    return receiver_name, delivered_quantities, proof_key


@owner_bp.post("/team/workspace/deliveries/<int:delivery_id>")
@login_required
def team_delivery_update(delivery_id):
    if (
        current_user.role != UserRole.DELIVERY.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or current_user.owner_id is None
    ):
        abort(403)
    owner = db.session.scalar(
        db.select(User).where(
            User.id == current_user.owner_id,
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.APPROVED.value,
            User.is_active.is_(True),
        )
    )
    if owner is None:
        abort(403)
    permissions = team_permissions_for(current_user)
    if not permissions.get("assigned_deliveries", False):
        abort(403)
    driver = db.session.scalar(
        db.select(Driver).where(
            Driver.user_id == current_user.id,
            Driver.owner_id == current_user.owner_id,
        )
    )
    if driver is None:
        abort(403)
    delivery = db.session.scalar(
        db.select(Delivery)
        .options(joinedload(Delivery.order))
        .where(
            Delivery.delivery_id == delivery_id,
            Delivery.owner_id == current_user.owner_id,
            Delivery.driver_id == driver.driver_id,
        )
    )
    if delivery is None:
        abort(404)

    action = request.form.get("action", "")
    proof_storage_key = None
    if not permissions.get("delivery_status", False):
        abort(403)
    if action == "complete_cod" and not permissions.get("cod_collection", False):
        abort(403)
    if action == "accept" and delivery.status == "scheduled":
        delivery.accepted_at = delivery.accepted_at or datetime.now(timezone.utc)
    elif action == "start" and delivery.status == "scheduled":
        if delivery.accepted_at is None:
            flash("Confirm receipt of the products before starting this route.", "warning")
            return redirect(url_for("delivery.assigned_deliveries"))
        if (
            delivery.order.payment_method == "paymongo"
            and delivery.order.payment_status != "paid"
        ):
            flash(
                "The customer must complete PayMongo payment before this route can start.",
                "warning",
            )
            return redirect(url_for("delivery.assigned_deliveries"))
        if delivery.order.order_status != "ready_for_delivery":
            flash(
                "The store must mark this order ready for delivery before it can leave.",
                "warning",
            )
            return redirect(url_for("delivery.assigned_deliveries"))
        delivery.status = "out_for_delivery"
        transition_order_status(
            delivery.order,
            "out_for_delivery",
            actor_id=current_user.id,
        )
        delivery.started_at = datetime.now(timezone.utc)
    elif action == "complete" and delivery.status == "out_for_delivery":
        if delivery.order.order_status != "out_for_delivery":
            abort(400)
        if (
            delivery.order.payment_method in {"cod", "paymongo"}
            and delivery.order.payment_status != "paid"
        ):
            flash(
                "Confirm payment before completing this delivery.",
                "warning",
            )
            return redirect(url_for("delivery.assigned_deliveries"))
        try:
            receiver_name, delivered_quantities, proof_storage_key = (
                _capture_delivery_handoff(delivery)
            )
        except (OrderEvidenceError, ValueError) as exc:
            flash(str(exc), "warning")
            return redirect(url_for("delivery.active_route"))
        delivery.receiver_name = receiver_name
        delivery.proof_of_delivery_key = proof_storage_key
        delivery.proof_uploaded_at = datetime.now(timezone.utc)
        for item, quantity in delivered_quantities:
            item.delivered_quantity = quantity
        delivery.status = "delivered"
        transition_order_status(
            delivery.order,
            "delivered",
            actor_id=current_user.id,
        )
        delivery.delivered_at = datetime.now(timezone.utc)
    elif (
        action == "complete_cod"
        and permissions.get("cod_collection", False)
        and delivery.status == "out_for_delivery"
        and delivery.order.payment_method == "cod"
        and delivery.order.payment_status in {"awaiting_payment", "partial", "failed"}
    ):
        amount_paid = db.session.scalar(
            db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
                Payment.owner_id == current_user.owner_id,
                Payment.order_id == delivery.order.order_id,
                Payment.status.in_(("paid", "partial")),
            )
        ) or Decimal("0.00")
        remaining_amount = delivery.order.amount - amount_paid
        if remaining_amount <= 0:
            abort(400)
        try:
            collected_amount = Decimal(
                request.form.get("actual_cash_received", "").strip()
            )
        except (InvalidOperation, ValueError):
            flash("Enter the cash amount collected from the customer.", "warning")
            return redirect(url_for("delivery.active_route"))
        if (
            not collected_amount.is_finite()
            or collected_amount < 0
            or collected_amount != collected_amount.quantize(Decimal("0.01"))
        ):
            flash("Enter a valid cash amount collected from the customer.", "warning")
            return redirect(url_for("delivery.active_route"))
        collection_reference = request.form.get("collection_reference", "").strip()
        if len(collection_reference) > 150:
            flash("Collection reference must be 150 characters or fewer.", "warning")
            return redirect(url_for("delivery.active_route"))
        existing_collection = db.session.scalar(
            db.select(CODCollection.collection_id).where(
                CODCollection.delivery_id == delivery.delivery_id,
            )
        )
        if existing_collection is not None:
            abort(400)
        try:
            receiver_name, delivered_quantities, proof_storage_key = (
                _capture_delivery_handoff(delivery)
            )
        except (OrderEvidenceError, ValueError) as exc:
            flash(str(exc), "warning")
            return redirect(url_for("delivery.active_route"))
        if delivery.order.order_status != "out_for_delivery":
            delete_private_order_image(proof_storage_key)
            abort(400)
        recorded_at = datetime.now(timezone.utc)
        db.session.add(
            CODCollection(
                owner_id=current_user.owner_id,
                order_id=delivery.order.order_id,
                delivery_id=delivery.delivery_id,
                expected_amount=remaining_amount,
                collected_amount=collected_amount,
                collection_reference=collection_reference or None,
                collected_by_id=current_user.id,
                collected_at=recorded_at,
                status=(
                    "pending_remittance"
                    if collected_amount == remaining_amount
                    else "disputed"
                ),
                discrepancy_note=(
                    None
                    if collected_amount == remaining_amount
                    else "Driver-reported collection differs from the expected amount."
                ),
            )
        )
        record_order_activity(
            delivery.order,
            "note",
            actor_id=current_user.id,
            note=(
                f"Driver reported COD collection of ₱{collected_amount:,.2f}; "
                f"expected ₱{remaining_amount:,.2f}."
            ),
        )
        delivery.receiver_name = receiver_name
        delivery.proof_of_delivery_key = proof_storage_key
        delivery.proof_uploaded_at = recorded_at
        for item, quantity in delivered_quantities:
            item.delivered_quantity = quantity
        delivery.status = "delivered"
        transition_order_status(
            delivery.order,
            "delivered",
            actor_id=current_user.id,
        )
        delivery.delivered_at = datetime.now(timezone.utc)
    else:
        abort(400)

    _refresh_delivery_driver(current_user.owner_id, driver.driver_id)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        if proof_storage_key:
            delete_private_order_image(proof_storage_key)
        current_app.logger.exception(
            "Delivery team update failed | driver_user_id=%s delivery_id=%s action=%s",
            current_user.id,
            delivery_id,
            action,
        )
        raise
    publish_delivery_status(
        customer_id=delivery.order.customer_id,
        delivery_id=delivery.delivery_id,
        status=delivery.status,
        accepted=delivery.accepted_at is not None,
        updated_at=datetime.now(timezone.utc),
    )
    if action in {"start", "complete", "complete_cod"}:
        notify_customer_order_status(delivery.order)
    flash(
        "Delivery accepted. You can now start the route."
        if action == "accept"
        else "Delivery marked as out for delivery."
        if action == "start"
        else "COD collection recorded; the owner must verify remittance before payment is marked paid."
        if action == "complete_cod"
        else "Delivery marked as delivered.",
        "success",
    )
    if current_user.role == UserRole.DELIVERY.value:
        if action == "accept":
            return redirect(url_for("delivery.assigned_deliveries"))
        if action == "start":
            return redirect(url_for("delivery.active_route"))
        if action in {"complete", "complete_cod"}:
            return redirect(url_for("delivery.history"))
        return redirect(url_for("delivery.dashboard"))
    return redirect(url_for("owner.team_workspace"))
