"""Add indexes for admin user and owner queries.

Revision ID: 0de17ef2a861
Revises: 77c1a26cf31a
Create Date: 2026-12-01 22:41:38.000000
"""
from alembic import op


revision = "0de17ef2a861"
down_revision = "77c1a26cf31a"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "ix_users_created_at_id",
        "users",
        ["created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_users_role_status_created_at",
        "users",
        ["role", "account_status", "created_at"],
        unique=False,
    )


def downgrade():
    op.drop_index("ix_users_role_status_created_at", table_name="users")
    op.drop_index("ix_users_created_at_id", table_name="users")
