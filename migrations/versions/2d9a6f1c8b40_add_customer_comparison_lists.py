"""Add persistent customer comparison lists and items.

Revision ID: 2d9a6f1c8b40
Revises: cfc1b2a46d39
Create Date: 2026-12-18 00:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "2d9a6f1c8b40"
down_revision = "cfc1b2a46d39"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "customer_comparison_lists",
        sa.Column("list_id", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("project_name", sa.String(length=150), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "length(trim(project_name)) > 0",
            name="ck_customer_comparison_list_project_name_nonempty",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("list_id"),
    )
    op.create_index(
        "ix_customer_comparison_lists_customer_id",
        "customer_comparison_lists",
        ["customer_id"],
    )
    op.create_index(
        "ix_customer_comparison_lists_customer_updated",
        "customer_comparison_lists",
        ["customer_id", "updated_at"],
    )
    op.create_table(
        "customer_comparison_items",
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("list_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=True),
        sa.Column("product_name", sa.String(length=150), nullable=False),
        sa.Column("brand", sa.String(length=100), nullable=True),
        sa.Column("specification", sa.String(length=150), nullable=False),
        sa.Column("unit", sa.String(length=50), nullable=False),
        sa.Column("category_name", sa.String(length=150), nullable=True),
        sa.Column("image_url", sa.String(length=500), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "quantity > 0",
            name="ck_customer_comparison_item_quantity_positive",
        ),
        sa.ForeignKeyConstraint(
            ["list_id"],
            ["customer_comparison_lists.list_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.product_id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("item_id"),
        sa.UniqueConstraint(
            "list_id",
            "product_id",
            name="uq_customer_comparison_item_product",
        ),
    )
    op.create_index(
        "ix_customer_comparison_items_list_id",
        "customer_comparison_items",
        ["list_id"],
    )
    op.create_index(
        "ix_customer_comparison_items_product_id",
        "customer_comparison_items",
        ["product_id"],
    )


def downgrade():
    op.drop_index(
        "ix_customer_comparison_items_product_id",
        table_name="customer_comparison_items",
    )
    op.drop_index(
        "ix_customer_comparison_items_list_id",
        table_name="customer_comparison_items",
    )
    op.drop_table("customer_comparison_items")
    op.drop_index(
        "ix_customer_comparison_lists_customer_updated",
        table_name="customer_comparison_lists",
    )
    op.drop_index(
        "ix_customer_comparison_lists_customer_id",
        table_name="customer_comparison_lists",
    )
    op.drop_table("customer_comparison_lists")
