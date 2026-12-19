"""Add customer request notes to quotations.

Revision ID: b6d2f3a8c901
Revises: a4c7e9b2d631
Create Date: 2026-12-19 19:20:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "b6d2f3a8c901"
down_revision = "a4c7e9b2d631"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "quotations",
        sa.Column("customer_message", sa.Text(), nullable=True),
    )


def downgrade():
    op.drop_column("quotations", "customer_message")
