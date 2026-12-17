"""Add delivery route coordinates."""

import sqlalchemy as sa
from alembic import op

revision = "3a7e9c2d1f40"
down_revision = "0c4f7a9b2d11"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.add_column(sa.Column("delivery_latitude", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("delivery_longitude", sa.Float(), nullable=True))


def downgrade():
    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.drop_column("delivery_longitude")
        batch_op.drop_column("delivery_latitude")
