"""Add an optional store image to store details."""

import sqlalchemy as sa
from alembic import op

revision = "6f3a8b2d1c90"
down_revision = "4a1f2c8e6d90"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("store_details", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("store_image_url", sa.String(length=500), nullable=True)
        )


def downgrade():
    with op.batch_alter_table("store_details", schema=None) as batch_op:
        batch_op.drop_column("store_image_url")
