TEAM_PERMISSION_LABELS = {
    "products": "Products",
    "inventory": "Inventory",
    "quotations": "Quotations",
    "orders": "Orders",
    "walk_in_sales": "Walk-in sales",
    "assigned_deliveries": "Assigned deliveries",
    "delivery_status": "Delivery status",
    "cod_collection": "COD collection",
}

STAFF_PERMISSION_KEYS = (
    "products",
    "inventory",
    "quotations",
    "orders",
    "walk_in_sales",
)

DELIVERY_PERMISSION_KEYS = (
    "assigned_deliveries",
    "delivery_status",
    "cod_collection",
    "orders",
    "walk_in_sales",
)


def default_team_permissions(role):
    if role == "delivery":
        return {
            "assigned_deliveries": True,
            "delivery_status": True,
            "cod_collection": True,
            "orders": False,
            "walk_in_sales": False,
        }
    if role == "staff":
        return {key: True for key in STAFF_PERMISSION_KEYS}
    return {}


def team_permissions_for(user):
    defaults = default_team_permissions(user.role)
    stored = user.team_permissions
    if not isinstance(stored, dict):
        stored = {}
    return {
        key: stored.get(key, default)
        if isinstance(stored.get(key, default), bool)
        else default
        for key, default in defaults.items()
    }


def has_team_permission(user, permission):
    return team_permissions_for(user).get(permission, False)
