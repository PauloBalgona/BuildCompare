from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import func, or_

from app.extensions import db
from app.models.category import Category
from app.models.commerce import (
    Delivery,
    Order,
    Payment,
    Quotation,
    WalkInSale,
)
from app.models.product import Product
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole

owner_bp = Blueprint("owner", __name__, url_prefix="/owner")


@owner_bp.after_request
def prevent_owner_page_caching(response):
    if response.mimetype == "text/html":
        response.headers["Cache-Control"] = (
            "no-store, no-cache, must-revalidate, max-age=0"
        )
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


def _sum_sales(owner_id, start, end):
    walk_in_total = db.session.scalar(
        db.select(func.coalesce(func.sum(WalkInSale.total_amount), 0)).where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start,
            WalkInSale.created_at < end,
        )
    )
    online_total = db.session.scalar(
        db.select(func.coalesce(func.sum(Payment.amount), 0)).where(
            Payment.owner_id == owner_id,
            Payment.order_id.is_not(None),
            Payment.status == "paid",
            func.coalesce(Payment.paid_at, Payment.created_at) >= start,
            func.coalesce(Payment.paid_at, Payment.created_at) < end,
        )
    )
    return walk_in_total + online_total


def _sales_by_day(owner_id, start, end):
    walk_in_rows = db.session.execute(
        db.select(
            func.date(WalkInSale.created_at),
            func.sum(WalkInSale.total_amount),
        )
        .where(
            WalkInSale.owner_id == owner_id,
            WalkInSale.status == "completed",
            WalkInSale.created_at >= start,
            WalkInSale.created_at < end,
        )
        .group_by(func.date(WalkInSale.created_at))
    ).all()
    online_sale_at = func.coalesce(Payment.paid_at, Payment.created_at)
    online_rows = db.session.execute(
        db.select(func.date(online_sale_at), func.sum(Payment.amount))
        .where(
            Payment.owner_id == owner_id,
            Payment.order_id.is_not(None),
            Payment.status == "paid",
            online_sale_at >= start,
            online_sale_at < end,
        )
        .group_by(func.date(online_sale_at))
    ).all()

    totals = {}
    for day, amount in walk_in_rows + online_rows:
        day_key = day.isoformat() if hasattr(day, "isoformat") else str(day)
        totals[day_key] = totals.get(day_key, 0) + amount
    return totals


@owner_bp.get("/dashboard")
@login_required
def dashboard():
    if (
        current_user.role != UserRole.OWNER.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
    ):
        abort(403)

    owner_id = current_user.id
    now = datetime.now(timezone.utc)
    start_of_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_tomorrow = start_of_today + timedelta(days=1)
    start_of_week = start_of_today - timedelta(days=6)

    sales_today = _sum_sales(owner_id, start_of_today, start_of_tomorrow)
    open_orders_count = db.session.scalar(
        db.select(func.count(Order.order_id)).where(
            Order.owner_id == owner_id,
            Order.order_status.in_(Order.OPEN_STATUSES),
        )
    )
    pending_quotations_count = db.session.scalar(
        db.select(func.count(Quotation.quotation_id)).where(
            Quotation.owner_id == owner_id,
            Quotation.status == "to_review",
        )
    )
    low_stock_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
            Product.stock_quantity <= Product.low_stock_threshold,
        )
    )
    unassigned_deliveries_count = db.session.scalar(
        db.select(func.count(Delivery.delivery_id)).where(
            Delivery.owner_id == owner_id,
            Delivery.driver_id.is_(None),
            Delivery.status == "scheduled",
        )
    )
    product_count = db.session.scalar(
        db.select(func.count(Product.product_id)).where(
            Product.owner_id == owner_id,
            Product.product_status == "active",
        )
    )
    category_count = db.session.scalar(
        db.select(func.count(Category.category_id)).where(
            Category.owner_id == owner_id,
            Category.status == "active",
        )
    )
    team_member_count = db.session.scalar(
        db.select(func.count(User.id)).where(
            User.owner_id == owner_id,
            User.role == UserRole.STAFF.value,
            User.is_active.is_(True),
            User.account_status == AccountStatus.APPROVED.value,
        )
    )

    sales_by_date = _sales_by_day(owner_id, start_of_week, start_of_tomorrow)
    chart_days = []
    for day_offset in range(7):
        chart_date = start_of_week.date() + timedelta(days=day_offset)
        chart_days.append(
            {
                "label": chart_date.strftime("%a"),
                "date": chart_date.strftime("%b %d"),
                "amount": sales_by_date.get(chart_date.isoformat(), 0),
            }
        )
    chart_max = max((day["amount"] for day in chart_days), default=0) or 0
    for chart_day in chart_days:
        chart_day["height"] = (
            round(float(chart_day["amount"]) / float(chart_max) * 100)
            if chart_max
            else 0
        )

    search_term = request.args.get("q", "").strip()[:100]
    orders_query = db.select(Order).where(Order.owner_id == owner_id)
    if search_term:
        orders_query = orders_query.where(
            or_(
                Order.order_id.ilike(f"%{search_term}%"),
                Order.customer_name.ilike(f"%{search_term}%"),
            )
        )
    recent_orders = db.session.scalars(
        orders_query.order_by(Order.created_at.desc(), Order.order_id.desc()).limit(5)
    ).all()
    store = db.session.scalar(
        db.select(StoreDetails).where(StoreDetails.owner_id == owner_id)
    )

    return render_template(
        "owner/dashboard.html",
        current_year=now.year,
        store=store,
        sales_today=sales_today or 0,
        chart_max=chart_max,
        chart_days=chart_days,
        open_orders_count=open_orders_count or 0,
        pending_quotations_count=pending_quotations_count or 0,
        low_stock_count=low_stock_count or 0,
        unassigned_deliveries_count=unassigned_deliveries_count or 0,
        product_count=product_count or 0,
        category_count=category_count or 0,
        team_member_count=team_member_count or 0,
        recent_orders=recent_orders,
        search_term=search_term,
    )
