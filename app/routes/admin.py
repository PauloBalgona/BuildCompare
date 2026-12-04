import json
import os
import smtplib
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import parseaddr
from math import ceil
from pathlib import Path
from urllib.parse import urlparse

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import and_, case, func, literal_column, not_, or_

from app.extensions import db
from app.models.user import AccountStatus, User, UserRole
from app.utils.smtp import resolve_smtp_ipv4
from app.utils.user_live import get_admin_user_live_state

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")
_email_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="admin-email")
MAX_ADMIN_SEARCH_LENGTH = 120
MAX_ADMIN_SEARCH_TERMS = 6


def _is_admin() -> bool:
    return (getattr(current_user, "role", None) or "").lower() == UserRole.ADMIN.value


def _is_user_active(u: User) -> bool:
    status_val = (getattr(u, "account_status", None) or "").strip().lower()
    active_flag = getattr(u, "is_active", True)
    return bool(active_flag) and status_val == AccountStatus.APPROVED.value


def _count_users(*conditions) -> int:
    statement = db.select(func.count(User.id))
    if conditions:
        statement = statement.where(*conditions)
    return db.session.scalar(statement) or 0


def _search_filter(search_query: str, columns):
    terms = [term for term in search_query.split() if term]
    if not terms:
        return None

    term_filters = []
    for term in terms:
        escaped_term = (
            term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        )
        if len(term) < 3:
            pattern = f"{escaped_term.lower()}%"
            matches = [
                func.lower(column).like(pattern, escape="\\")
                for column in columns
            ]
        else:
            pattern = f"%{escaped_term}%"
            matches = [
                column.ilike(pattern, escape="\\")
                for column in columns
            ]
        term_filters.append(or_(*matches))

    return and_(*term_filters)


def _validated_search_query(search_query: str) -> str:
    if (
        len(search_query) > MAX_ADMIN_SEARCH_LENGTH
        or len(search_query.split()) > MAX_ADMIN_SEARCH_TERMS
    ):
        flash("Search is limited to 120 characters and 6 words.", "warning")
        return ""
    return search_query


def _resolve_status_value(target_status: str) -> str:
    desired = (target_status or "").strip().lower()
    enum_values = {item.value.lower(): item.value for item in AccountStatus}

    if desired == "active":
        for candidate in ("active", "approved", "enabled"):
            if candidate in enum_values:
                return enum_values[candidate]
        return AccountStatus.APPROVED.value

    if desired in ("inactive", "disabled"):
        for candidate in ("inactive", "disabled", "rejected", "suspended"):
            if candidate in enum_values:
                return enum_values[candidate]
        return AccountStatus.REJECTED.value

    return enum_values.get(desired, target_status)


def _is_store_owner(u: User) -> bool:
    return (getattr(u, "role", None) or "").strip().lower() == UserRole.OWNER.value


def _get_permit_value(u: User) -> str:
    for attr in (
        "business_permit_url",
        "business_permit",
        "permit_file",
        "permit_image",
        "business_permit_path",
        "permit_path",
    ):
        val = getattr(u, attr, None)
        if val:
            return str(val).strip()
    return ""


def _send_platform_email(
    recipient_email: str,
    subject: str,
    text_body: str,
    html_body: str,
) -> bool:
    brevo_api_key = os.environ.get("BREVO_API_KEY", "").strip()
    brevo_timeout = current_app.config.get("BREVO_TIMEOUT_SECONDS", 8)
    smtp_timeout = current_app.config.get("SMTP_TIMEOUT_SECONDS", 10)

    raw_sender = (
        os.environ.get("MAIL_DEFAULT_SENDER")
        or os.environ.get("MAIL_USERNAME")
        or ""
    ).strip()
    sender_name, sender_email = parseaddr(raw_sender)
    sender_name = sender_name or "BuildCompare"
    sender_email = sender_email or raw_sender

    if brevo_api_key and sender_email:
        payload = json.dumps(
            {
                "sender": {"name": sender_name, "email": sender_email},
                "to": [{"email": recipient_email}],
                "subject": subject,
                "htmlContent": html_body,
                "textContent": text_body,
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            "https://api.brevo.com/v3/smtp/email",
            data=payload,
            headers={
                "accept": "application/json",
                "api-key": brevo_api_key,
                "content-type": "application/json",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=brevo_timeout) as response:
                if 200 <= response.status < 300:
                    return True
                current_app.logger.error(
                    "Brevo API unexpected status %s for %s",
                    response.status,
                    recipient_email,
                )
                return False
        except urllib.error.HTTPError as exc:
            error_detail = exc.read().decode("utf-8", errors="ignore")
            current_app.logger.error(
                "Brevo API HTTP error (%s) for %s: %s",
                exc.code,
                recipient_email,
                error_detail,
            )
            return False
        except Exception as exc:
            current_app.logger.error(
                "Brevo API request failed for %s: %s",
                recipient_email,
                exc,
            )
            return False

    smtp_server = os.environ.get("MAIL_SERVER", "smtp.gmail.com").strip()
    smtp_port = int(os.environ.get("MAIL_PORT", "587"))
    use_tls = os.environ.get("MAIL_USE_TLS", "true").lower() in ("1", "true", "yes", "on")
    use_ssl = os.environ.get("MAIL_USE_SSL", "false").lower() in ("1", "true", "yes", "on")
    username = os.environ.get("MAIL_USERNAME", "").strip()
    password = os.environ.get("MAIL_PASSWORD", "").strip()

    if not username or not password:
        current_app.logger.warning(
            "Email credentials not configured. Rejection notice not sent to %s.",
            recipient_email,
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = raw_sender or username
    msg["To"] = recipient_email
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    connect_host = resolve_smtp_ipv4(smtp_server, smtp_port)

    try:
        if smtp_port == 465 or use_ssl:
            with smtplib.SMTP_SSL(connect_host, smtp_port, timeout=smtp_timeout) as server:
                server.ehlo()
                server.login(username, password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(connect_host, smtp_port, timeout=smtp_timeout) as server:
                server.ehlo()
                if use_tls:
                    server.starttls()
                    server.ehlo()
                server.login(username, password)
                server.send_message(msg)
        return True
    except Exception as exc:
        current_app.logger.error("SMTP send failed for %s: %s", recipient_email, exc)
        return False


def _send_rejection_email(owner_email: str, store_name: str, remarks: str) -> bool:
    if not owner_email:
        return False

    subject = f"BuildCompare — Store Application Rejected ({store_name})"
    text_body = (
        f"Hi,\n\n"
        f"Your store application for {store_name} on BuildCompare was rejected.\n\n"
        f"Review Remarks from Admin:\n{remarks}\n\n"
        f"Please review the note above and update your details or documents before reapplying.\n\n"
        f"— BuildCompare"
    )
    html_body = f"""
    <div style="font-family: Arial, sans-serif; line-height: 1.6; color: #111827; max-width: 520px;">
      <h2 style="margin-bottom: 8px;">Store Application Update</h2>
      <p style="color: #4b5563; margin-top: 0;">
        Your store application for <strong>{store_name}</strong> on BuildCompare was not approved.
      </p>
      <div style="background: #f9fafb; border-left: 4px solid #dc2626; padding: 12px 14px; margin: 16px 0;">
        <div style="font-size: 12px; font-weight: 600; color: #6b7280; text-transform: uppercase;">
          Review Remarks
        </div>
        <div style="margin-top: 4px; color: #111827;">{remarks}</div>
      </div>
      <p style="font-size: 13px; color: #6b7280;">
        Please review the note above and update your information or documents before submitting again.
      </p>
      <p style="font-size: 12px; color: #9ca3af;">— BuildCompare</p>
    </div>
    """
    return _send_platform_email(
        recipient_email=owner_email,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
    )


def _send_rejection_email_in_background(
    app,
    owner_email: str,
    store_name: str,
    remarks: str,
) -> None:
    with app.app_context():
        try:
            if not _send_rejection_email(owner_email, store_name, remarks):
                current_app.logger.error(
                    "Background rejection email failed for %s",
                    owner_email,
                )
        except Exception:
            current_app.logger.exception(
                "Background rejection email crashed for %s",
                owner_email,
            )


def _queue_rejection_email(owner_email: str, store_name: str, remarks: str) -> bool:
    app = current_app._get_current_object()
    try:
        _email_executor.submit(
            _send_rejection_email_in_background,
            app,
            owner_email,
            store_name,
            remarks,
        )
    except RuntimeError:
        current_app.logger.exception(
            "Unable to queue rejection email for %s",
            owner_email,
        )
        return False
    return True


def _store_status_bucket(u: User) -> str:
    status_val = (getattr(u, "account_status", None) or "").strip().lower()
    active_flag = bool(getattr(u, "is_active", True))

    if status_val == AccountStatus.PENDING.value:
        return "pending"
    if active_flag and status_val in (AccountStatus.APPROVED.value, "active"):
        return "approved"
    return "inactive_rejected"


def _first_non_empty_attr(obj, attrs: tuple[str, ...], default: str = "") -> str:
    for attr in attrs:
        val = getattr(obj, attr, None)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return default


def _format_optional_date(val) -> str:
    if not val:
        return ""
    if hasattr(val, "strftime"):
        return val.strftime("%d %b %Y")
    return str(val).strip()


def _build_store_record(u: User) -> dict:
    bucket = _store_status_bucket(u)
    store_name = (
        getattr(u, "store_name", None) or ""
    ).strip() or f"{u.full_name or u.email} Hardware"
    location = (getattr(u, "store_location", None) or "").strip() or "Philippines"
    created_dt = getattr(u, "created_at", None)
    applied_display = created_dt.strftime("%d %b %Y") if created_dt else "—"

    approved_dt = getattr(u, "verified_at", None) or getattr(u, "approved_at", None)
    date_approved_display = (
        approved_dt.strftime("%d %b %Y")
        if approved_dt
        else (applied_display if bucket == "approved" else "—")
    )

    last_act = getattr(u, "last_login", None) or getattr(u, "updated_at", None)
    last_activity_display = (
        last_act.strftime("%d %b %Y · %I:%M %p") if last_act else "—"
    )

    badge_status = (
        "pending"
        if bucket == "pending"
        else ("approved" if bucket == "approved" else "rejected")
    )
    status_label = (
        "Pending"
        if bucket == "pending"
        else ("Approved" if bucket == "approved" else "Inactive")
    )

    permit_val = _get_permit_value(u)
    has_permit = bool(permit_val)
    permit_meta = (
        "PDF"
        if permit_val.lower().endswith(".pdf")
        else ("Image" if has_permit else "Not uploaded")
    )

    permit_code = _first_non_empty_attr(
        u,
        ("business_permit_no", "permit_number", "business_permit_number", "permit_code"),
        default=Path(permit_val).stem if permit_val else "",
    )
    permit_expiry = _format_optional_date(
        getattr(u, "business_permit_expiry", None)
        or getattr(u, "permit_expiry", None)
        or getattr(u, "permit_expires_at", None)
    )

    dti_val = _first_non_empty_attr(
        u, ("dti_certificate_url", "dti_registration", "dti_file", "dti_url")
    )
    has_dti = bool(dti_val)
    dti_code = _first_non_empty_attr(u, ("dti_number", "dti_no", "dti_code"))
    dti_expiry = _format_optional_date(
        getattr(u, "dti_expiry", None) or getattr(u, "dti_expires_at", None)
    )

    bir_val = _first_non_empty_attr(
        u, ("bir_certificate_url", "bir_certificate", "bir_file", "bir_url")
    )
    has_bir = bool(bir_val)
    bir_code = _first_non_empty_attr(u, ("bir_number", "bir_no", "bir_tin", "bir_code"))
    bir_expiry = _format_optional_date(
        getattr(u, "bir_expiry", None) or getattr(u, "bir_expires_at", None)
    )

    remarks_val = _first_non_empty_attr(
        u, ("review_remarks", "verification_notes", "admin_remarks", "remarks")
    )
    rejection_reason_val = _first_non_empty_attr(
        u, ("rejection_reason", "review_remarks", "verification_notes")
    )

    return {
        "id": u.id,
        "application_code": f"STR-{u.id:05d}",
        "store_name": store_name,
        "store_category": _first_non_empty_attr(
            u, ("store_category", "category"), default="Hardware Store"
        ),
        "location": location,
        "owner_name": u.full_name or u.email,
        "contact_phone": _first_non_empty_attr(u, ("phone", "contact_number"), default="—"),
        "contact_email": u.email,
        "business_address": _first_non_empty_attr(
            u, ("business_address", "address"), default=location
        ),
        "operating_hours": _first_non_empty_attr(u, ("operating_hours",), default="—"),
        "date_approved_display": date_approved_display,
        "approved_by": _first_non_empty_attr(u, ("approved_by",), default="—"),
        "products_listed": getattr(u, "products_count", None) or 0,
        "orders_received": getattr(u, "orders_count", None) or 0,
        "last_activity_display": last_activity_display,
        "applied_display": applied_display,
        "status": status_label,
        "badge_status": badge_status,
        "bucket": bucket,
        "remarks": remarks_val,
        "rejection_reason": rejection_reason_val,
        "permit_url": url_for("admin.store_document", user_id=u.id, doc_type="permit"),
        "permit_available": has_permit,
        "permit_meta": permit_meta,
        "permit_code": permit_code,
        "permit_expiry": permit_expiry,
        "dti_url": dti_val,
        "dti_available": has_dti,
        "dti_meta": "Uploaded" if has_dti else "Not uploaded",
        "dti_code": dti_code,
        "dti_expiry": dti_expiry,
        "bir_url": bir_val,
        "bir_available": has_bir,
        "bir_meta": "Uploaded" if has_bir else "Not uploaded",
        "bir_code": bir_code,
        "bir_expiry": bir_expiry,
        "approve_url": url_for(
            "admin.decide_store_application", user_id=u.id, decision="approve"
        ),
        "reject_url": url_for(
            "admin.decide_store_application", user_id=u.id, decision="reject"
        ),
    }


@admin_bp.route("/users")
@login_required
def usermanagement():
    if not _is_admin():
        return "Forbidden", 403

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    current_month_start = datetime(now.year, now.month, 1)
    previous_month_start = (
        datetime(now.year - 1, 12, 1)
        if now.month == 1
        else datetime(now.year, now.month - 1, 1)
    )
    next_month_start = (
        datetime(now.year + 1, 1, 1)
        if now.month == 12
        else datetime(now.year, now.month + 1, 1)
    )
    user_stats = db.session.execute(
        db.select(
            func.count(User.id).label("total_users"),
            func.sum(case((User.role == UserRole.CUSTOMER.value, 1), else_=0)).label(
                "customers_count"
            ),
            func.sum(case((User.role == UserRole.OWNER.value, 1), else_=0)).label(
                "owners_count"
            ),
            func.sum(case((User.role == UserRole.STAFF.value, 1), else_=0)).label(
                "staff_count"
            ),
            func.sum(case((User.role == UserRole.DELIVERY.value, 1), else_=0)).label(
                "delivery_count"
            ),
            func.sum(
                case(
                    (
                        and_(
                            User.created_at >= current_month_start,
                            User.created_at < next_month_start,
                        ),
                        1,
                    ),
                    else_=0,
                )
            ).label("current_month_users"),
            func.sum(
                case(
                    (
                        and_(
                            User.created_at >= previous_month_start,
                            User.created_at < current_month_start,
                        ),
                        1,
                    ),
                    else_=0,
                )
            ).label("previous_month_users"),
        )
    ).one()

    total_users = user_stats.total_users
    customers_count = user_stats.customers_count or 0
    owners_count = user_stats.owners_count or 0
    staff_count = user_stats.staff_count or 0
    delivery_count = user_stats.delivery_count or 0
    store_users_count = owners_count + staff_count
    curr_month_users = user_stats.current_month_users or 0
    prev_month_users = user_stats.previous_month_users or 0
    user_growth_pct = (
        round(((curr_month_users - prev_month_users) / prev_month_users) * 100, 1)
        if prev_month_users > 0
        else None
    )

    current_tab = (request.args.get("tab") or "all").strip().lower()
    selected_role = (request.args.get("role") or current_tab or "all").strip().lower()
    selected_status = (request.args.get("status") or "all").strip().lower()
    selected_sort = (request.args.get("sort") or "newest").strip().lower()
    search_query = _validated_search_query((request.args.get("q") or "").strip())

    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    per_page = 10

    filters = []

    effective_role = selected_role if selected_role != "all" else current_tab
    if effective_role and effective_role != "all":
        filters.append(User.role == effective_role)

    if selected_status == "active":
        filters.extend(
            [
                User.is_active.is_(True),
                User.account_status == AccountStatus.APPROVED.value,
            ]
        )
    elif selected_status == "inactive":
        filters.append(
            or_(
                User.is_active.is_(False),
                User.account_status != AccountStatus.APPROVED.value,
            )
        )

    if search_query:
        filters.append(
            _search_filter(search_query, (User.email, User.first_name, User.last_name))
        )

    count_statement = db.select(func.count(User.id))
    user_statement = db.select(User)
    if filters:
        count_statement = count_statement.where(*filters)
        user_statement = user_statement.where(*filters)

    total_filtered = db.session.scalar(count_statement) or 0
    total_pages = max(1, ceil(total_filtered / per_page))
    if page > total_pages:
        page = total_pages

    start_offset = (page - 1) * per_page
    sort_column = User.created_at.asc() if selected_sort == "oldest" else User.created_at.desc()
    paged_users = db.session.scalars(
        user_statement.order_by(sort_column, User.id.desc())
        .limit(per_page)
        .offset(start_offset)
    ).all()

    user_rows = []
    for u in paged_users:
        active = _is_user_active(u)
        user_rows.append(
            {
                "id": u.id,
                "first_name": u.first_name,
                "last_name": u.last_name,
                "full_name": u.full_name,
                "email": u.email,
                "role": u.role,
                "contact_number": u.phone or "—",
                "created_at": u.created_at,
                "account_status": "Active" if active else "Inactive",
                "role_update_url": url_for("admin.update_user_role", user_id=u.id),
                "status_toggle_url": url_for("admin.toggle_user_status", user_id=u.id),
                "view_url": url_for("admin.user_detail", user_id=u.id),
                "edit_url": url_for("admin.edit_user", user_id=u.id),
            }
        )

    stats = {
        "total_users": total_users,
        "customers_count": customers_count,
        "store_users_count": store_users_count,
        "delivery_count": delivery_count,
        "user_growth_pct": user_growth_pct,
    }

    pagination = {
        "page": page,
        "pages": total_pages,
        "per_page": per_page,
        "total": total_filtered,
    }
    return render_template(
        "admin/usermanagement.html",
        stats=stats,
        users=user_rows,
        pagination=pagination,
        current_tab=current_tab,
        selected_role=selected_role,
        selected_status=selected_status,
        selected_sort=selected_sort,
        search_query=search_query,
    )


@admin_bp.route("/users/latest-id")
@login_required
def latest_user_id():
    if not _is_admin():
        return jsonify({"error": "Forbidden"}), 403

    latest_user_id, latest_updated_at = get_admin_user_live_state()
    return jsonify(
        {
            "latest_user_id": latest_user_id or 0,
            "updated_at": latest_updated_at.isoformat() if latest_updated_at else None,
        }
    )


@admin_bp.route("/users/<int:user_id>")
@login_required
def user_detail(user_id: int):
    if not _is_admin():
        return "Forbidden", 403

    target_user = db.session.get(User, user_id)
    if not target_user:
        return "User not found", 404

    return render_template(
        "admin/usermanagement_detail.html",
        user=target_user,
        edit_url=url_for("admin.edit_user", user_id=target_user.id),
        total_orders=0,
        total_quotations=0,
    )


@admin_bp.route("/users/<int:user_id>/edit", methods=["GET", "POST"])
@login_required
def edit_user(user_id: int):
    if not _is_admin():
        return "Forbidden", 403

    target_user = db.session.get(User, user_id)
    if not target_user:
        return "User not found", 404

    is_target_admin = (target_user.role or "").strip().lower() == UserRole.ADMIN.value

    if request.method == "POST":
        first_name = (request.form.get("first_name") or "").strip()
        last_name = (request.form.get("last_name") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        phone = (request.form.get("phone") or "").strip()
        new_role = (request.form.get("role") or "").strip().lower()
        target_status = (request.form.get("status") or "").strip().lower()
        store_name = (request.form.get("store_name") or "").strip()
        store_location = (request.form.get("store_location") or "").strip()

        if not first_name or not last_name or not email:
            flash("First name, last name, and email are required.", "danger")
            return render_template("admin/usermanagement_edit.html", user=target_user), 400

        existing_email = db.session.scalar(
            db.select(User).where(User.email == email, User.id != target_user.id)
        )
        if existing_email:
            flash("Email address is already in use by another account.", "danger")
            return render_template("admin/usermanagement_edit.html", user=target_user), 409

        target_user.first_name = first_name
        target_user.last_name = last_name
        target_user.email = email
        target_user.phone = phone or None

        if not is_target_admin:
            allowed_roles = {
                UserRole.CUSTOMER.value,
                UserRole.OWNER.value,
                UserRole.STAFF.value,
                UserRole.DELIVERY.value,
            }
            if new_role and new_role not in allowed_roles:
                flash("Invalid role selection.", "danger")
                return render_template("admin/usermanagement_edit.html", user=target_user), 400
            if new_role:
                target_user.role = new_role

        if target_status == "active":
            target_user.is_active = True
            target_user.account_status = _resolve_status_value("active")
        elif target_status == "inactive":
            target_user.is_active = False
            target_user.account_status = _resolve_status_value("inactive")

        if hasattr(target_user, "store_name"):
            target_user.store_name = store_name or None
        if hasattr(target_user, "store_location"):
            target_user.store_location = store_location or None

        db.session.commit()
        flash("User information updated successfully.", "success")
        return redirect(url_for("admin.user_detail", user_id=target_user.id))

    return render_template("admin/usermanagement_edit.html", user=target_user)


@admin_bp.route("/users/<int:user_id>/role", methods=["POST"])
@login_required
def update_user_role(user_id: int):
    if not _is_admin():
        return jsonify({"error": "Forbidden"}), 403

    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404

    if (user.role or "").lower() == UserRole.ADMIN.value:
        return jsonify({"error": "Admin role cannot be changed here"}), 400

    payload = request.get_json(silent=True) or {}
    new_role = (payload.get("role") or "").strip().lower()
    allowed_roles = {
        UserRole.CUSTOMER.value,
        UserRole.OWNER.value,
        UserRole.STAFF.value,
        UserRole.DELIVERY.value,
    }
    if new_role not in allowed_roles:
        return jsonify({"error": "Invalid role"}), 400

    user.role = new_role
    db.session.commit()
    return jsonify({"ok": True, "role": user.role})


@admin_bp.route("/users/<int:user_id>/status", methods=["POST"])
@login_required
def toggle_user_status(user_id: int):
    if not _is_admin():
        return jsonify({"error": "Forbidden"}), 403

    user = db.session.get(User, user_id)
    if not user:
        return jsonify({"error": "User not found"}), 404

    payload = request.get_json(silent=True) or {}
    target_status = (payload.get("status") or "").strip().lower()

    if target_status == "active":
        user.is_active = True
        user.account_status = _resolve_status_value("active")
    elif target_status == "inactive":
        user.is_active = False
        user.account_status = _resolve_status_value("inactive")
    else:
        return jsonify({"error": "Invalid status"}), 400

    db.session.commit()
    return jsonify(
        {
            "ok": True,
            "is_active": user.is_active,
            "account_status": user.account_status,
        }
    )


@admin_bp.route("/stores")
@login_required
def store_management():
    if not _is_admin():
        return "Forbidden", 403

    current_tab = (request.args.get("tab") or "pending").strip().lower()
    if current_tab not in ("pending", "approved", "inactive_rejected"):
        current_tab = "pending"

    selected_location = (request.args.get("location") or "all").strip()
    selected_date = (request.args.get("date") or "all").strip().lower()
    search_query = _validated_search_query((request.args.get("q") or "").strip())

    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    per_page = 5

    owner_filter = User.role == UserRole.OWNER.value
    pending_filter = User.account_status == AccountStatus.PENDING.value
    approved_filter = and_(
        User.is_active.is_(True),
        User.account_status.in_((AccountStatus.APPROVED.value, "active")),
    )
    store_name_value = func.coalesce(
        func.nullif(func.trim(User.store_name), literal_column("''")),
        User.first_name
        + literal_column("' '")
        + User.last_name
        + literal_column("' Hardware'"),
    )
    location_value = func.coalesce(
        func.nullif(func.trim(User.store_location), literal_column("''")),
        literal_column("'Philippines'"),
    )
    locations = db.session.scalars(
        db.select(location_value)
        .where(owner_filter)
        .distinct()
        .order_by(location_value)
    ).all()

    store_stats = db.session.execute(
        db.select(
            func.count(User.id).label("total_stores"),
            func.coalesce(
                func.sum(case((pending_filter, 1), else_=0)),
                0,
            ).label("pending_count"),
            func.coalesce(
                func.sum(case((approved_filter, 1), else_=0)),
                0,
            ).label("active_stores_count"),
        ).where(owner_filter)
    ).one()
    total_stores = store_stats.total_stores
    pending_count = store_stats.pending_count
    active_stores_count = store_stats.active_stores_count
    inactive_rejected_count = total_stores - pending_count - active_stores_count
    filters = [owner_filter]
    if current_tab == "pending":
        filters.append(pending_filter)
    elif current_tab == "approved":
        filters.append(approved_filter)
    else:
        filters.append(not_(or_(pending_filter, approved_filter)))

    if selected_location and selected_location.lower() != "all":
        filters.append(func.lower(location_value) == selected_location.lower())

    if search_query:
        filters.append(
            _search_filter(
                search_query,
                (
                    store_name_value,
                    User.first_name,
                    User.last_name,
                    User.email,
                    location_value,
                ),
            )
        )

    if selected_date in ("today", "last_7_days", "last_30_days"):
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        days_map = {"today": 1, "last_7_days": 7, "last_30_days": 30}
        filters.append(User.created_at >= now_naive - timedelta(days=days_map[selected_date]))

    total_filtered = _count_users(*filters)
    total_pages = max(1, ceil(total_filtered / per_page))
    if page > total_pages:
        page = total_pages

    start_offset = (page - 1) * per_page
    page_users = db.session.scalars(
        db.select(User)
        .where(*filters)
        .order_by(User.created_at.desc(), User.id.desc())
        .limit(per_page)
        .offset(start_offset)
    ).all()
    paged_apps = [_build_store_record(user) for user in page_users]

    selected_id_raw = request.args.get("selected")
    selected_app = None
    if selected_id_raw:
        try:
            sel_id = int(selected_id_raw)
            selected_app = next((r for r in paged_apps if r["id"] == sel_id), None)
        except ValueError:
            selected_app = None
    if not selected_app and paged_apps:
        selected_app = paged_apps[0]

    stats = {
        "total_stores": total_stores,
        "pending_count": pending_count,
        "active_stores_count": active_stores_count,
        "approved_count": active_stores_count,
        "inactive_rejected_count": inactive_rejected_count,
    }

    pagination = {
        "page": page,
        "pages": total_pages,
        "per_page": per_page,
        "total": total_filtered,
    }

    return render_template(
        "admin/storemanagement.html",
        stats=stats,
        applications=paged_apps,
        selected_application=selected_app,
        locations=locations,
        pagination=pagination,
        current_tab=current_tab,
        selected_location=selected_location,
        selected_date=selected_date,
        search_query=search_query,
    )


@admin_bp.route("/stores/<int:user_id>/<string:decision>", methods=["POST"])
@login_required
def decide_store_application(user_id: int, decision: str):
    if not _is_admin():
        return jsonify({"error": "Forbidden"}), 403

    action = (decision or "").strip().lower()
    if action not in ("approve", "reject"):
        return jsonify({"error": "Invalid decision action"}), 400

    target_user = db.session.get(User, user_id)
    if not target_user or not _is_store_owner(target_user):
        return jsonify({"error": "Store application not found"}), 404

    payload = request.get_json(silent=True) or {}
    remarks = (payload.get("remarks") or "").strip()
    is_disable = bool(payload.get("disable"))

    if len(remarks) > 500:
        return jsonify({"error": "Remarks must be 500 characters or fewer"}), 400

    if action == "reject" and not remarks and not is_disable:
        return jsonify(
            {"error": "Review remarks are required when rejecting an application"}
        ), 400

    store_label = (getattr(target_user, "store_name", None) or "").strip() or target_user.email
    owner_email = target_user.email

    if action == "approve":
        target_user.is_active = True
        target_user.account_status = _resolve_status_value("active")
        if hasattr(target_user, "verified_at"):
            target_user.verified_at = datetime.now(timezone.utc)
        flash_msg = f"Approved store application for {store_label}."
        flash_category = "success"
    else:
        target_user.is_active = False
        target_user.account_status = _resolve_status_value("inactive")
        if is_disable:
            flash_msg = f"Disabled store account for {store_label}."
        else:
            flash_msg = f"Rejected store application for {store_label}; notification queued."
        flash_category = "warning"

    if hasattr(target_user, "review_remarks"):
        target_user.review_remarks = remarks or None
    if action == "reject" and remarks and hasattr(target_user, "verification_notes"):
        target_user.verification_notes = remarks

    db.session.commit()
    email_queued = False
    if action == "reject" and not is_disable:
        email_queued = _queue_rejection_email(
            owner_email=owner_email,
            store_name=store_label,
            remarks=remarks,
        )
        if not email_queued:
            flash_msg = (
                f"Rejected store application for {store_label}; "
                "email notification could not be queued."
            )

    flash(flash_msg, flash_category)
    return jsonify(
        {
            "ok": True,
            "decision": action,
            "email_queued": email_queued,
        }
    )


@admin_bp.route("/stores/<int:user_id>/documents/<string:doc_type>")
@login_required
def store_document(user_id: int, doc_type: str):
    if not _is_admin():
        return "Forbidden", 403

    if doc_type not in ("permit", "dti", "bir"):
        return "Document not found", 404

    target_user = db.session.get(User, user_id)
    if not target_user or not _is_store_owner(target_user):
        return "Store application not found", 404

    if doc_type != "permit":
        return "Document not uploaded yet", 404

    permit_val = _get_permit_value(target_user)
    if not permit_val:
        return "Business permit not found", 404

    parsed = urlparse(permit_val)
    if parsed.scheme in ("http", "https") or permit_val.startswith("/"):
        return redirect(permit_val)

    safe_name = Path(permit_val).name
    for folder in (
        Path(current_app.root_path) / "static" / "uploads" / "permits",
        Path(current_app.root_path) / "static" / "uploads",
        Path(current_app.instance_path) / "uploads" / "permits",
        Path(current_app.instance_path) / "uploads",
    ):
        if (folder / safe_name).is_file():
            return send_from_directory(folder, safe_name)

    return "Stored file missing on disk", 404


@admin_bp.route("/stores/<int:user_id>/review")
@login_required
def review_store_application(user_id: int):
    if not _is_admin():
        return "Forbidden", 403

    target_user = db.session.get(User, user_id)
    if not target_user or not _is_store_owner(target_user):
        return "Store application not found", 404

    record = _build_store_record(target_user)
    return render_template(
        "admin/store_review.html",
        application=record,
        readonly_mode=False,
    )


@admin_bp.route("/stores/<int:user_id>/view")
@login_required
def view_store_details(user_id: int):
    if not _is_admin():
        return "Forbidden", 403

    target_user = db.session.get(User, user_id)
    if not target_user or not _is_store_owner(target_user):
        return "Store not found", 404

    record = _build_store_record(target_user)
    if record.get("bucket") == "inactive_rejected":
        return render_template(
            "admin/store_rejectedview.html",
            application=record,
        )

    return render_template(
        "admin/store_review.html",
        application=record,
        readonly_mode=True,
    )


@admin_bp.route("/dashboard")
@login_required
def dashboard():
    if (current_user.role or "").lower() != UserRole.ADMIN.value:
        return "Forbidden", 403

    user_stats = db.session.execute(
        db.select(
            func.count(User.id).label("total_users"),
            func.sum(case((User.role == UserRole.CUSTOMER.value, 1), else_=0)).label(
                "customer_count"
            ),
            func.sum(case((User.role == UserRole.OWNER.value, 1), else_=0)).label(
                "owner_count"
            ),
            func.sum(case((User.role == UserRole.ADMIN.value, 1), else_=0)).label(
                "admin_count"
            ),
            func.sum(
                case(
                    (
                        and_(
                            User.role == UserRole.OWNER.value,
                            User.account_status == AccountStatus.PENDING.value,
                        ),
                        1,
                    ),
                    else_=0,
                )
            ).label("pending_owners"),
            func.sum(
                case(
                    (
                        and_(
                            User.role == UserRole.OWNER.value,
                            User.account_status == AccountStatus.APPROVED.value,
                        ),
                        1,
                    ),
                    else_=0,
                )
            ).label("approved_owners"),
        )
    ).one()

    total_users = user_stats.total_users
    customer_count = user_stats.customer_count or 0
    owner_count = user_stats.owner_count or 0
    admin_count = user_stats.admin_count or 0
    pending_count = user_stats.pending_owners or 0
    approved_count = user_stats.approved_owners or 0

    pending_owners = db.session.scalars(
        db.select(User)
        .where(
            User.role == UserRole.OWNER.value,
            User.account_status == AccountStatus.PENDING.value,
        )
        .order_by(User.created_at.desc(), User.id.desc())
        .limit(5)
    ).all()
    recent_users = db.session.scalars(
        db.select(User)
        .order_by(User.created_at.desc(), User.id.desc())
        .limit(6)
    ).all()

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    chart_labels = []
    month_periods = []
    for offset in range(5, -1, -1):
        year = now.year
        month = now.month - offset
        while month <= 0:
            month += 12
            year -= 1

        month_start = datetime(year, month, 1)
        next_month_start = (
            datetime(year + 1, 1, 1)
            if month == 12
            else datetime(year, month + 1, 1)
        )
        chart_labels.append(month_start.strftime("%b"))
        month_periods.append((month_start, next_month_start))

    trend_columns = []
    for index, (month_start, next_month_start) in enumerate(month_periods):
        in_month = and_(
            User.created_at >= month_start,
            User.created_at < next_month_start,
        )
        trend_columns.extend(
            [
                func.coalesce(
                    func.sum(case((in_month, 1), else_=0)),
                    0,
                ).label(f"user_count_{index}"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                and_(in_month, User.role == UserRole.OWNER.value),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label(f"owner_count_{index}"),
            ]
        )
    trend_stats = db.session.execute(
        db.select(*trend_columns).where(
            User.created_at >= month_periods[0][0],
            User.created_at < month_periods[-1][1],
        )
    ).one()
    growth_counts = [
        getattr(trend_stats, f"user_count_{index}") for index in range(6)
    ]
    owner_reg_counts = [
        getattr(trend_stats, f"owner_count_{index}") for index in range(6)
    ]

    stats = {
        "registered_users": total_users,
        "customers_count": customer_count,
        "owners_count": owner_count,
        "admins_count": admin_count,
        "hardware_stores": owner_count,
        "pending_applications": pending_count,
        "active_stores": approved_count,
        "approved_owners": approved_count,
        "total_orders": 0,
        "quotations": 0,
        "reported_issues": 0,
        "issues_needing_attention": 0,
        "account_updates": total_users,
        "store_actions": owner_count,
    }

    return render_template(
        "admin/dashboard.html",
        stats=stats,
        recent_users=recent_users,
        pending_owners=pending_owners[:5],
        chart_labels=chart_labels,
        growth_counts=growth_counts,
        owner_reg_counts=owner_reg_counts,
    )