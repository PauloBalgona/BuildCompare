from flask import Blueprint, redirect, render_template
from flask_login import current_user, login_required

from app.models.user import UserRole
from app.utils.role_redirects import role_dashboard_url

main_bp = Blueprint("main", __name__)


def _render_marketplace(*, customer_dashboard=False):
    categories = []
    popular_materials = []
    featured_stores = []

    return render_template(
        "pages/landing.html",
        categories=categories,
        popular_materials=popular_materials,
        featured_stores=featured_stores,
        customer_dashboard=customer_dashboard,
    )


@main_bp.get("/")
def landing():
    if current_user.is_authenticated:
        return redirect(role_dashboard_url(current_user.role))
    return _render_marketplace()


@main_bp.get("/customer/dashboard")
@login_required
def customer_dashboard():
    if current_user.role != UserRole.CUSTOMER.value:
        return redirect(role_dashboard_url(current_user.role))
    return _render_marketplace(customer_dashboard=True)