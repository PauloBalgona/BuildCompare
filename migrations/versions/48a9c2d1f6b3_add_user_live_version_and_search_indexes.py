"""Add user update tracking and PostgreSQL search indexes.

Revision ID: 48a9c2d1f6b3
Revises: 0de17ef2a861
Create Date: 2026-12-01 23:30:23.000000
"""
import sqlalchemy as sa
from alembic import op

revision = "48a9c2d1f6b3"
down_revision = "0de17ef2a861"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=True,
            server_default=sa.func.now(),
        ),
    )
    op.execute("UPDATE users SET updated_at = COALESCE(updated_at, created_at)")
    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "updated_at",
            existing_type=sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        )
    op.create_index("ix_users_updated_at", "users", ["updated_at"], unique=False)

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX ix_users_email_trgm "
        "ON users USING gin (email gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_first_name_trgm "
        "ON users USING gin (first_name gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_last_name_trgm "
        "ON users USING gin (last_name gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_store_name_trgm "
        "ON users USING gin ("
        "(coalesce(nullif(trim(store_name), ''), "
        "first_name || ' ' || last_name || ' Hardware')) gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_store_location_trgm "
        "ON users USING gin ("
        "(coalesce(nullif(trim(store_location), ''), 'Philippines')) gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_email_prefix "
        "ON users (lower(email) text_pattern_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_first_name_prefix "
        "ON users (lower(first_name) text_pattern_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_last_name_prefix "
        "ON users (lower(last_name) text_pattern_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_store_name_prefix "
        "ON users (lower(coalesce(nullif(trim(store_name), ''), "
        "first_name || ' ' || last_name || ' Hardware')) text_pattern_ops)"
    )
    op.execute(
        "CREATE INDEX ix_users_store_location_prefix "
        "ON users (lower(coalesce(nullif(trim(store_location), ''), "
        "'Philippines')) text_pattern_ops)"
    )


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        for index_name in (
            "ix_users_store_location_prefix",
            "ix_users_store_name_prefix",
            "ix_users_last_name_prefix",
            "ix_users_first_name_prefix",
            "ix_users_email_prefix",
            "ix_users_store_location_trgm",
            "ix_users_store_name_trgm",
            "ix_users_last_name_trgm",
            "ix_users_first_name_trgm",
            "ix_users_email_trgm",
        ):
            op.execute(f"DROP INDEX IF EXISTS {index_name}")

    op.drop_index("ix_users_updated_at", table_name="users")
    op.drop_column("users", "updated_at")
