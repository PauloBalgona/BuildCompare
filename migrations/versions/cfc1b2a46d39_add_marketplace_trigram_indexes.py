"""Add trigram indexes for marketplace substring search.

Revision ID: cfc1b2a46d39
Revises: 3a7e9c2d1f40
Create Date: 2026-07-14 00:00:00.000000
"""
from alembic import op


revision = "cfc1b2a46d39"
down_revision = "3a7e9c2d1f40"
branch_labels = None
depends_on = None


TRIGRAM_INDEXES = (
    ("ix_products_name_trgm", "products", "product_name"),
    ("ix_products_brand_trgm", "products", "brand"),
    ("ix_products_specification_trgm", "products", "specification"),
    ("ix_categories_name_trgm", "categories", "category_name"),
    ("ix_store_details_name_trgm", "store_details", "store_name"),
    ("ix_store_details_city_trgm", "store_details", "city_municipality"),
    ("ix_users_store_name_raw_trgm", "users", "store_name"),
)


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    for index_name, table_name, column_name in TRIGRAM_INDEXES:
        op.execute(
            f"CREATE INDEX {index_name} ON {table_name} "
            f"USING gin ({column_name} gin_trgm_ops)"
        )


def downgrade():
    if op.get_bind().dialect.name != "postgresql":
        return

    for index_name, _, _ in reversed(TRIGRAM_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {index_name}")
