"""Add optional store map coordinates."""

import sqlalchemy as sa
from alembic import op

revision = "3b1a9c5e7d20"
down_revision = "c248e0f7a912"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("store_details", schema=None) as batch_op:
        batch_op.add_column(sa.Column("latitude", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("longitude", sa.Float(), nullable=True))


def downgrade():
    with op.batch_alter_table("store_details", schema=None) as batch_op:
        batch_op.drop_column("longitude")
        batch_op.drop_column("latitude")
