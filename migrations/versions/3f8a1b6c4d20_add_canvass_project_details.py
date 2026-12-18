"""Add project details to customer comparison lists.

Revision ID: 3f8a1b6c4d20
Revises: 2d9a6f1c8b40
Create Date: 2026-12-18 00:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "3f8a1b6c4d20"
down_revision = "2d9a6f1c8b40"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "customer_comparison_lists",
        sa.Column("project_location", sa.String(length=150), nullable=True),
    )
    op.add_column(
        "customer_comparison_lists",
        sa.Column("project_description", sa.Text(), nullable=True),
    )
    op.add_column(
        "customer_comparison_lists",
        sa.Column("target_date", sa.Date(), nullable=True),
    )


def downgrade():
    op.drop_column("customer_comparison_lists", "target_date")
    op.drop_column("customer_comparison_lists", "project_description")
    op.drop_column("customer_comparison_lists", "project_location")
