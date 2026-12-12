from flask import url_for

from app.models.user import UserRole


_ROLE_DASHBOARD_ENDPOINTS = {
    UserRole.ADMIN.value: "admin.dashboard",
    UserRole.OWNER.value: "owner.dashboard",
    UserRole.STAFF.value: "owner.team_workspace",
    UserRole.DELIVERY.value: "owner.team_workspace",
    UserRole.CUSTOMER.value: "main.customer_dashboard",
}


def role_dashboard_url(role: str) -> str:
    role_value = (role or "").strip().lower()
    endpoint = _ROLE_DASHBOARD_ENDPOINTS.get(role_value)
    if endpoint is None:
        raise ValueError(f"No dashboard is configured for role {role_value!r}.")
    return url_for(endpoint)
