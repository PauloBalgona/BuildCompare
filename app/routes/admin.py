from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr
import json
from math import ceil
import os
from pathlib import Path
import smtplib
import socket
import urllib.error
import urllib.request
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

from app.extensions import db
from app.models.user import AccountStatus, User, UserRole

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def _is_admin() -> bool:
    return (getattr(current_user, "role", None) or "").lower() == UserRole.ADMIN.value


def _safe_sort_dt(u: User) -> datetime:
    dt = getattr(u, "created_at", None)
    if dt is None:
        return datetime.min
    if getattr(dt, "tzinfo", None) is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _is_user_active(u: User) -> bool:
    status_val = (getattr(u, "account_status", None) or "").strip().lower()
    active_flag = getattr(u, "is_active", True)
    return bool(active_flag) and status_val == AccountStatus.APPROVED.value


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


def _resolve_smtp_ipv4(host: str, port: int) -> str:
    try:
        addr_info = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
        if addr_info:
            return addr_info[0][4][0]
    except socket.gaierror:
        pass
    return host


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

    connect_host = _resolve_smtp_ipv4(smtp_server, smtp_port)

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

    all_users = db.session.scalars(db.select(User)).all()

    total_users = len(all_users)
    customers_count = sum(
        1 for u in all_users if (u.role or "").lower() == UserRole.CUSTOMER.value
    )
    owners_count = sum(
        1 for u in all_users if (u.role or "").lower() == UserRole.OWNER.value
    )
    staff_count = sum(
        1 for u in all_users if (u.role or "").lower() == UserRole.STAFF.value
    )
    delivery_count = sum(
        1 for u in all_users if (u.role or "").lower() == UserRole.DELIVERY.value
    )
    store_users_count = owners_count + staff_count

    now = datetime.now(timezone.utc)
    curr_month_users = sum(
        1
        for u in all_users
        if u.created_at and u.created_at.year == now.year and u.created_at.month == now.month
    )
    prev_year = now.year if now.month > 1 else now.year - 1
    prev_month = now.month - 1 if now.month > 1 else 12
    prev_month_users = sum(
        1
        for u in all_users
        if u.created_at and u.created_at.year == prev_year and u.created_at.month == prev_month
    )
    user_growth_pct = (
        round(((curr_month_users - prev_month_users) / prev_month_users) * 100, 1)
        if prev_month_users > 0
        else None
    )

    current_tab = (request.args.get("tab") or "all").strip().lower()
    selected_role = (request.args.get("role") or current_tab or "all").strip().lower()
    selected_status = (request.args.get("status") or "all").strip().lower()
    selected_sort = (request.args.get("sort") or "newest").strip().lower()
    search_query = (request.args.get("q") or "").strip()

    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    per_page = 10

    filtered = list(all_users)

    effective_role = selected_role if selected_role != "all" else current_tab
    if effective_role and effective_role != "all":
        filtered = [
            u for u in filtered if (u.role or "").strip().lower() == effective_role
        ]

    if selected_status == "active":
        filtered = [u for u in filtered if _is_user_active(u)]
    elif selected_status == "inactive":
        filtered = [u for u in filtered if not _is_user_active(u)]

    if search_query:
        q_lower = search_query.lower()
        filtered = [
            u
            for u in filtered
            if q_lower in (u.email or "").lower()
            or q_lower in (u.full_name or "").lower()
        ]

    reverse_sort = selected_sort != "oldest"
    filtered.sort(key=_safe_sort_dt, reverse=reverse_sort)

    total_filtered = len(filtered)
    total_pages = max(1, ceil(total_filtered / per_page))
    if page > total_pages:
        page = total_pages

    start_offset = (page - 1) * per_page
    paged_users = filtered[start_offset : start_offset + per_page]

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

    owner_users = [
        u for u in db.session.scalars(db.select(User)).all() if _is_store_owner(u)
    ]

    records = [_build_store_record(u) for u in owner_users]
    records.sort(key=lambda r: r["id"], reverse=True)

    total_stores = len(records)
    pending_count = sum(1 for r in records if r["bucket"] == "pending")
    active_stores_count = sum(1 for r in records if r["bucket"] == "approved")
    inactive_rejected_count = sum(1 for r in records if r["bucket"] == "inactive_rejected")

    current_tab = (request.args.get("tab") or "pending").strip().lower()
    if current_tab not in ("pending", "approved", "inactive_rejected"):
        current_tab = "pending"

    selected_location = (request.args.get("location") or "all").strip()
    selected_date = (request.args.get("date") or "all").strip().lower()
    search_query = (request.args.get("q") or "").strip()

    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    per_page = 5

    locations = sorted({r["location"] for r in records if r["location"]})

    filtered = [r for r in records if r["bucket"] == current_tab]

    if selected_location and selected_location.lower() != "all":
        filtered = [
            r for r in filtered if r["location"].lower() == selected_location.lower()
        ]

    if search_query:
        q_lower = search_query.lower()
        filtered = [
            r
            for r in filtered
            if q_lower in r["store_name"].lower()
            or q_lower in r["owner_name"].lower()
            or q_lower in r["location"].lower()
        ]

    if selected_date in ("today", "last_7_days", "last_30_days"):
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        days_map = {"today": 1, "last_7_days": 7, "last_30_days": 30}
        max_days = days_map[selected_date]
        user_lookup = {u.id: u for u in owner_users}
        date_filtered = []
        for r in filtered:
            u_obj = user_lookup.get(r["id"])
            dt = _safe_sort_dt(u_obj) if u_obj else None
            if dt and dt != datetime.min and (now_naive - dt).days <= max_days:
                date_filtered.append(r)
        filtered = date_filtered

    total_filtered = len(filtered)
    total_pages = max(1, ceil(total_filtered / per_page))
    if page > total_pages:
        page = total_pages

    start_offset = (page - 1) * per_page
    paged_apps = filtered[start_offset : start_offset + per_page]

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
    email_sent = False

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
            email_sent = _send_rejection_email(
                owner_email=target_user.email,
                store_name=store_label,
                remarks=remarks,
            )
            flash_msg = (
                f"Rejected store application for {store_label} and sent review note to {target_user.email}."
                if email_sent
                else f"Rejected store application for {store_label} (note saved; email notification unavailable)."
            )
        flash_category = "warning"

    if hasattr(target_user, "review_remarks"):
        target_user.review_remarks = remarks or None
    if action == "reject" and remarks and hasattr(target_user, "verification_notes"):
        target_user.verification_notes = remarks

    db.session.commit()
    flash(flash_msg, flash_category)
    return jsonify({"ok": True, "decision": action, "email_sent": email_sent})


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

    all_users = db.session.scalars(db.select(User)).all()

    total_users = len(all_users)
    customer_count = sum(
        1 for u in all_users if (u.role or "").lower() == UserRole.CUSTOMER.value
    )
    owner_count = sum(
        1 for u in all_users if (u.role or "").lower() == UserRole.OWNER.value
    )
    admin_count = sum(
        1 for u in all_users if (u.role or "").lower() == UserRole.ADMIN.value
    )

    pending_owners = [
        u
        for u in all_users
        if (u.role or "").lower() == UserRole.OWNER.value
        and (u.account_status or "").lower() == AccountStatus.PENDING.value
    ]
    approved_owners = [
        u
        for u in all_users
        if (u.role or "").lower() == UserRole.OWNER.value
        and (u.account_status or "").lower() == AccountStatus.APPROVED.value
    ]

    recent_users = sorted(all_users, key=_safe_sort_dt, reverse=True)[:6]

    now = datetime.now(timezone.utc)
    chart_labels = []
    growth_counts = []
    owner_reg_counts = []

    for offset in range(5, -1, -1):
        year = now.year
        month = now.month - offset
        while month <= 0:
            month += 12
            year -= 1

        chart_labels.append(datetime(year, month, 1).strftime("%b"))

        m_users = 0
        m_owners = 0
        for u in all_users:
            dt = getattr(u, "created_at", None)
            if dt and dt.year == year and dt.month == month:
                m_users += 1
                if (u.role or "").lower() == UserRole.OWNER.value:
                    m_owners += 1

        growth_counts.append(m_users)
        owner_reg_counts.append(m_owners)

    stats = {
        "registered_users": total_users,
        "customers_count": customer_count,
        "owners_count": owner_count,
        "admins_count": admin_count,
        "hardware_stores": owner_count,
        "pending_applications": len(pending_owners),
        "active_stores": len(approved_owners),
        "approved_owners": len(approved_owners),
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