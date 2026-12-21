from flask import current_app, has_app_context
from flask_login import current_user
from flask_socketio import join_room
from sqlalchemy import event, inspect

from app.extensions import db, socketio
from app.models.catalog import PriceHistory
from app.models.category import Category
from app.models.customer_cart import CustomerCart
from app.models.orders import Order
from app.models.product import Product
from app.models.store import StoreDetails
from app.models.user import AccountStatus, User, UserRole

STAFF_NAMESPACE = "/staff"
OWNER_NAMESPACE = "/owner"
ADMIN_NAMESPACE = "/admin"
CUSTOMER_NAMESPACE = "/customer"


def _owner_id_for_change(instance):
    if isinstance(instance, CustomerCart):
        return None
    owner_id = getattr(instance, "owner_id", None)
    if owner_id is None and getattr(instance, "role", None) == UserRole.OWNER.value:
        owner_id = getattr(instance, "id", None)
    return owner_id


def _collect_changed_owners(session, flush_context, instances):
    changed_owners = session.info.setdefault("realtime_changed_owners", set())
    changed_customers = session.info.setdefault(
        "realtime_changed_customers",
        set(),
    )
    admin_data_changed = session.info.get("realtime_admin_data_changed", False)
    marketplace_data_changed = session.info.get(
        "realtime_marketplace_data_changed",
        False,
    )
    order_status_updates = session.info.setdefault(
        "realtime_order_status_updates",
        [],
    )
    paid_order_updates = session.info.setdefault("realtime_paid_order_updates", [])
    tracked_objects = list(session.new) + list(session.dirty) + list(session.deleted)
    for instance in tracked_objects:
        if (
            instance not in session.new
            and instance not in session.deleted
            and not session.is_modified(instance, include_collections=True)
        ):
            continue
        if isinstance(instance, User):
            admin_data_changed = True
            if instance.role == UserRole.OWNER.value:
                marketplace_data_changed = True
            elif instance.role == UserRole.CUSTOMER.value:
                changed_customers.add(instance.id)
        if isinstance(instance, (Category, PriceHistory, Product, StoreDetails)):
            marketplace_data_changed = True
        if hasattr(instance, "customer_id"):
            customer_id = getattr(instance, "customer_id", None)
            if customer_id is not None:
                changed_customers.add(customer_id)
            customer_history = inspect(instance).attrs.customer_id.history
            changed_customers.update(
                previous_id
                for previous_id in customer_history.deleted
                if previous_id is not None
            )
        if isinstance(instance, Order):
            if instance in session.new:
                status_history = [None, instance.order_status]
            else:
                status_history = inspect(instance).attrs.order_status.history
                status_history = (
                    status_history.deleted + status_history.added
                    if status_history.has_changes()
                    else []
                )
            if len(status_history) == 2:
                from_status, to_status = status_history
                if instance.customer_id is not None and from_status != to_status:
                    order_status_updates.append(
                        {
                            "customer_id": instance.customer_id,
                            "order_id": instance.order_id,
                            "status": to_status,
                            "status_label": to_status.replace("_", " ").title(),
                        }
                    )
                if to_status == "paid":
                    paid_order_updates.append(
                        {
                            "order_id": instance.order_id,
                            "owner_id": instance.owner_id,
                            "customer_name": instance.customer_name,
                        }
                    )
        owner_id = _owner_id_for_change(instance)
        if owner_id is not None:
            changed_owners.add(owner_id)
    if admin_data_changed:
        session.info["realtime_admin_data_changed"] = True
    if changed_owners:
        session.info["realtime_admin_data_changed"] = True
    if marketplace_data_changed:
        session.info["realtime_marketplace_data_changed"] = True


def _publish_workspace_changes(session):
    changed_owners = session.info.pop("realtime_changed_owners", set())
    changed_customers = session.info.pop("realtime_changed_customers", set())
    admin_data_changed = session.info.pop("realtime_admin_data_changed", False)
    marketplace_data_changed = session.info.pop(
        "realtime_marketplace_data_changed",
        False,
    )
    order_status_updates = session.info.pop("realtime_order_status_updates", [])
    paid_order_updates = session.info.pop("realtime_paid_order_updates", [])
    if (
        not changed_owners
        and not changed_customers
        and not admin_data_changed
        and not marketplace_data_changed
    ) or not has_app_context():
        return

    for owner_id in changed_owners:
        for namespace in (STAFF_NAMESPACE, OWNER_NAMESPACE):
            try:
                socketio.emit(
                    "workspace_changed",
                    {"refresh": True},
                    namespace=namespace,
                    to=f"store:{owner_id}",
                )
            except Exception:
                current_app.logger.exception(
                    "Workspace notification failed | owner_id=%s namespace=%s",
                    owner_id,
                    namespace,
                )

    if admin_data_changed:
        try:
            socketio.emit(
                "admin_data_changed",
                {"refresh": True},
                namespace=ADMIN_NAMESPACE,
                to="administrators",
            )
        except Exception:
            current_app.logger.exception("Admin data notification failed")

    if marketplace_data_changed:
        try:
            socketio.emit(
                "marketplace_changed",
                {"refresh": True},
                namespace=CUSTOMER_NAMESPACE,
                to="customers",
            )
        except Exception:
            current_app.logger.exception("Customer marketplace notification failed")

    for customer_id in changed_customers:
        try:
            socketio.emit(
                "customer_data_changed",
                {"refresh": True},
                namespace=CUSTOMER_NAMESPACE,
                to=f"customer:{customer_id}",
            )
        except Exception:
            current_app.logger.exception(
                "Customer data notification failed | customer_id=%s",
                customer_id,
            )
    for update in order_status_updates:
        status_labels = {
            "to_process": "To process",
            "paid": "Paid",
            "processing": "Processing",
            "preparing": "Preparing",
            "ready_for_delivery": "Ready for delivery",
            "out_for_delivery": "Out for delivery",
            "delivered": "Delivered",
            "completed": "Completed",
            "cancelled": "Cancelled",
            "refunded": "Refunded",
        }
        try:
            socketio.emit(
                "customer_order_status_changed",
                {
                    "order_id": update["order_id"],
                    "status": update["status"],
                    "status_label": status_labels.get(
                        update["status"],
                        "Updated",
                    ),
                },
                namespace=CUSTOMER_NAMESPACE,
                to=f"customer:{update['customer_id']}",
            )
        except Exception:
            current_app.logger.exception(
                "Customer order status notification failed | order_id=%s",
                update["order_id"],
            )
    for update in paid_order_updates:
        payload = {
            "order_id": update["order_id"],
            "customer_name": update["customer_name"],
            "status": "paid",
            "refresh": True,
        }
        for namespace, room in (
            (ADMIN_NAMESPACE, "administrators"),
            (OWNER_NAMESPACE, f"store:{update['owner_id']}"),
            (STAFF_NAMESPACE, f"store:{update['owner_id']}"),
        ):
            try:
                socketio.emit(
                    "paid_order_created",
                    payload,
                    namespace=namespace,
                    to=room,
                )
            except Exception:
                current_app.logger.exception(
                    "Paid order notification failed | order_id=%s namespace=%s",
                    update["order_id"],
                    namespace,
                )


def _discard_workspace_changes(session):
    session.info.pop("realtime_changed_owners", None)
    session.info.pop("realtime_changed_customers", None)
    session.info.pop("realtime_admin_data_changed", None)
    session.info.pop("realtime_marketplace_data_changed", None)
    session.info.pop("realtime_order_status_updates", None)
    session.info.pop("realtime_paid_order_updates", None)


def publish_delivery_location(
    *,
    owner_id,
    customer_id,
    delivery_id,
    latitude,
    longitude,
    accuracy,
    status,
    updated_at,
):
    payload = {
        "owner_id": owner_id,
        "delivery_id": delivery_id,
        "latitude": latitude,
        "longitude": longitude,
        "accuracy": accuracy,
        "status": status,
        "updated_at": updated_at.isoformat(),
    }
    for namespace in (STAFF_NAMESPACE, OWNER_NAMESPACE):
        socketio.emit(
            "delivery_location",
            payload,
            namespace=namespace,
            to=f"store:{owner_id}",
        )
    if customer_id is not None:
        socketio.emit(
            "delivery_location",
            payload,
            namespace=CUSTOMER_NAMESPACE,
            to=f"customer:{customer_id}",
        )


def publish_delivery_status(
    *,
    customer_id,
    delivery_id,
    status,
    accepted,
    updated_at,
):
    if customer_id is None:
        return
    socketio.emit(
        "delivery_status",
        {
            "delivery_id": delivery_id,
            "status": status,
            "accepted": accepted,
            "updated_at": updated_at.isoformat(),
        },
        namespace=CUSTOMER_NAMESPACE,
        to=f"customer:{customer_id}",
    )


@socketio.on("connect", namespace=STAFF_NAMESPACE)
def connect_staff_workspace(auth=None):
    if (
        not current_user.is_authenticated
        or current_user.role != UserRole.STAFF.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
        or not current_user.owner_id
    ):
        return False

    owner = db.session.get(User, current_user.owner_id)
    if (
        owner is None
        or owner.role != UserRole.OWNER.value
        or owner.account_status != AccountStatus.APPROVED.value
        or not owner.is_active
    ):
        return False

    join_room(f"store:{owner.id}", namespace=STAFF_NAMESPACE)


@socketio.on("connect", namespace=OWNER_NAMESPACE)
def connect_owner_workspace(auth=None):
    if (
        not current_user.is_authenticated
        or current_user.role != UserRole.OWNER.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
    ):
        return False

    join_room(f"store:{current_user.id}", namespace=OWNER_NAMESPACE)


@socketio.on("connect", namespace=ADMIN_NAMESPACE)
def connect_admin_workspace(auth=None):
    if (
        not current_user.is_authenticated
        or current_user.role != UserRole.ADMIN.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
    ):
        return False

    join_room("administrators", namespace=ADMIN_NAMESPACE)


@socketio.on("connect", namespace=CUSTOMER_NAMESPACE)
def connect_customer_tracking(auth=None):
    if (
        not current_user.is_authenticated
        or current_user.role != UserRole.CUSTOMER.value
        or current_user.account_status != AccountStatus.APPROVED.value
        or not current_user.is_active
    ):
        return False

    join_room(f"customer:{current_user.id}", namespace=CUSTOMER_NAMESPACE)
    join_room("customers", namespace=CUSTOMER_NAMESPACE)


def init_realtime(app):
    message_queue = app.config.get("SOCKETIO_MESSAGE_QUEUE")
    socketio.init_app(
        app,
        async_mode="threading",
        message_queue=message_queue,
    )

    session_factory = db.session.session_factory
    listeners = (
        ("before_flush", _collect_changed_owners),
        ("after_commit", _publish_workspace_changes),
        ("after_rollback", _discard_workspace_changes),
    )
    for event_name, listener in listeners:
        if not event.contains(session_factory, event_name, listener):
            event.listen(session_factory, event_name, listener)
