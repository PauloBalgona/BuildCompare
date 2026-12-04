"""Add auth version for reset-token and session invalidation.

Revision ID: 62f4d0a1c9b8
Revises: 48a9c2d1f6b3
Create Date: 2026-12-04 03:20:00.000000
"""
import sqlalchemy as sa
from alembic import op

revision = "62f4d0a1c9b8"
down_revision = "48a9c2d1f6b3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column(
            "auth_version",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade():
    with op.batch_alter_table("users") as batch_op:
        batch_op.drop_column("auth_version")
