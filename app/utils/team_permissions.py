TEAM_PERMISSION_LABELS = {
    "products": "Products",
    "inventory": "Inventory",
    "quotations": "Quotations",
    "orders": "Orders",
    "walk_in_sales": "Walk-in sales",
    "payments": "Payment records",
    "delivery_coordinations": "Delivery coordination",
    "refunds": "Order refunds",
    "assigned_deliveries": "Assigned deliveries",
    "delivery_status": "Delivery status",
    "cod_collection": "COD collection",
}

TEAM_PERMISSION_DESCRIPTIONS = {
    "products": "View and maintain the store product catalog.",
    "inventory": "Review stock levels and record inventory updates.",
    "quotations": "Review and prepare customer quotations.",
    "orders": "Review and process customer orders.",
    "walk_in_sales": "Create and review in-store sales.",
    "payments": "View payment records and record verified order payments.",
    "delivery_coordinations": "Schedule deliveries, assign drivers, and update delivery progress.",
    "refunds": "Request refunds for cancelled orders when authorized.",
    "assigned_deliveries": "View deliveries assigned to this driver.",
    "delivery_status": "Allow this driver to update delivery status.",
    "cod_collection": "Allow this driver to collect and record COD payments.",
}

STAFF_PERMISSION_KEYS = (
    "products",
    "inventory",
    "quotations",
    "orders",
    "walk_in_sales",
    "payments",
    "delivery_coordinations",
    "refunds",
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
        return {
            **{key: True for key in STAFF_PERMISSION_KEYS[:5]},
            "payments": False,
            "delivery_coordinations": False,
            "refunds": False,
        }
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
