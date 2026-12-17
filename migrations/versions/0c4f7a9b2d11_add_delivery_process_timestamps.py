"""Add delivery process timestamps."""

import sqlalchemy as sa
from alembic import op

revision = "0c4f7a9b2d11"
down_revision = "8f1c2d4e6a70"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.add_column(sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    with op.batch_alter_table("deliveries", schema=None) as batch_op:
        batch_op.drop_column("delivered_at")
        batch_op.drop_column("started_at")
        batch_op.drop_column("accepted_at")
