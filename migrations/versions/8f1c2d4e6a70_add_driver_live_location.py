"""Add live driver location fields."""

import sqlalchemy as sa
from alembic import op

revision = "8f1c2d4e6a70"
down_revision = "6f3a8b2d1c90"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("drivers", schema=None) as batch_op:
        batch_op.add_column(sa.Column("current_latitude", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("current_longitude", sa.Float(), nullable=True))
        batch_op.add_column(
            sa.Column("location_updated_at", sa.DateTime(timezone=True), nullable=True)
        )


def downgrade():
    with op.batch_alter_table("drivers", schema=None) as batch_op:
        batch_op.drop_column("location_updated_at")
        batch_op.drop_column("current_longitude")
        batch_op.drop_column("current_latitude")
