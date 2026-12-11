"""Add configurable team member permissions.

Revision ID: c248e0f7a912
Revises: a92c3f4b7d10
Create Date: 2026-12-11 02:50:00.000000
"""

import sqlalchemy as sa
from alembic import op


revision = "c248e0f7a912"
down_revision = ("a92c3f4b7d10", "df14a9c2e631")
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "users",
        sa.Column(
            "team_permissions",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )
    users = sa.table(
        "users",
        sa.column("role", sa.String(length=32)),
        sa.column("team_permissions", sa.JSON()),
    )
    connection = op.get_bind()
    connection.execute(
        users.update()
        .where(users.c.role == "staff")
        .values(
            team_permissions={
                "products": True,
                "inventory": True,
                "quotations": True,
                "orders": True,
                "walk_in_sales": True,
            }
        )
    )
    connection.execute(
        users.update()
        .where(users.c.role == "delivery")
        .values(
            team_permissions={
                "assigned_deliveries": True,
                "delivery_status": True,
                "cod_collection": True,
                "orders": False,
                "walk_in_sales": False,
            }
        )
    )


def downgrade():
    op.drop_column("users", "team_permissions")
