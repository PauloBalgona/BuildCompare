"""Add legal name and description to owner store details.

Revision ID: df14a9c2e631
Revises: b7e5d9a1c4f2
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "df14a9c2e631"
down_revision = "b7e5d9a1c4f2"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("store_details", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("registered_business_name", sa.String(length=150), nullable=True)
        )
        batch_op.add_column(sa.Column("business_description", sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table("store_details", schema=None) as batch_op:
        batch_op.drop_column("business_description")
        batch_op.drop_column("registered_business_name")
