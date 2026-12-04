"""Add indexes for owner catalog filtering and prefix search.

Revision ID: 8d4a2c91f703
Revises: 5a30f41d8cbe
Create Date: 2026-12-04 15:48:00.000000
"""
from alembic import op


revision = "8d4a2c91f703"
down_revision = "5a30f41d8cbe"
branch_labels = None
depends_on = None


SEARCH_FIELDS = ("sku", "product_name", "brand", "specification")


def upgrade():
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        for field in SEARCH_FIELDS:
            op.execute(
                f"CREATE INDEX ix_products_owner_search_{field} "
                f"ON products (owner_id, {field} COLLATE NOCASE)"
            )
    elif dialect == "postgresql":
        for field in SEARCH_FIELDS:
            op.execute(
                f"CREATE INDEX ix_products_owner_search_{field} "
                f"ON products (owner_id, lower({field}) text_pattern_ops)"
            )
    else:
        for field in SEARCH_FIELDS:
            op.create_index(
                f"ix_products_owner_search_{field}",
                "products",
                ["owner_id", field],
            )

    op.create_index(
        "ix_products_owner_status_updated",
        "products",
        ["owner_id", "product_status", "updated_at", "product_id"],
    )


def downgrade():
    op.drop_index("ix_products_owner_status_updated", table_name="products")
    for field in reversed(SEARCH_FIELDS):
        op.drop_index(
            f"ix_products_owner_search_{field}",
            table_name="products",
        )
