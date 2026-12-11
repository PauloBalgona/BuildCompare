from flask import current_app, has_app_context
from flask_login import current_user
from flask_socketio import join_room
from sqlalchemy import event

from app.extensions import db, socketio
from app.models.user import AccountStatus, User, UserRole

STAFF_NAMESPACE = "/staff"


def _owner_id_for_change(instance):
    owner_id = getattr(instance, "owner_id", None)
    if owner_id is None and getattr(instance, "role", None) == UserRole.OWNER.value:
        owner_id = getattr(instance, "id", None)
    return owner_id


def _collect_changed_owners(session, flush_context, instances):
    changed_owners = session.info.setdefault("realtime_changed_owners", set())
    tracked_objects = list(session.new) + list(session.dirty) + list(session.deleted)
    for instance in tracked_objects:
        if (
            instance not in session.new
            and instance not in session.deleted
            and not session.is_modified(instance, include_collections=True)
        ):
            continue
        owner_id = _owner_id_for_change(instance)
        if owner_id is not None:
            changed_owners.add(owner_id)


def _publish_workspace_changes(session):
    changed_owners = session.info.pop("realtime_changed_owners", set())
    if not changed_owners or not has_app_context():
        return

    for owner_id in changed_owners:
        try:
            socketio.emit(
                "workspace_changed",
                {"refresh": True},
                namespace=STAFF_NAMESPACE,
                to=f"store:{owner_id}",
            )
        except Exception:
            current_app.logger.exception(
                "Staff workspace notification failed | owner_id=%s",
                owner_id,
            )


def _discard_workspace_changes(session):
    session.info.pop("realtime_changed_owners", None)


@socketio.on("connect", namespace=STAFF_NAMESPACE)
def connect_staff_workspace(auth=None):
    if (
        not current_user.is_authenticated
        or current_user.role not in {UserRole.STAFF.value, UserRole.DELIVERY.value}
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
