from datetime import datetime

from app.extensions import db
from app.models.user import User


def get_admin_user_live_state() -> tuple[int, datetime | None]:
    latest_user_id = db.select(db.func.max(User.id)).scalar_subquery()
    latest_updated_at = db.select(db.func.max(User.updated_at)).scalar_subquery()
    user_id, updated_at = db.session.execute(
        db.select(latest_user_id, latest_updated_at)
    ).one()
    return user_id or 0, updated_at
