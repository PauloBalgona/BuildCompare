"""Add persistent customer carts and customer quotation cancellation.

Revision ID: a4c7e9b2d631
Revises: 3f8a1b6c4d20
Create Date: 2026-12-18 00:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "a4c7e9b2d631"
down_revision = "3f8a1b6c4d20"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("quotations") as batch_op:
        batch_op.drop_constraint("ck_quotation_status", type_="check")
        batch_op.create_check_constraint(
            "ck_quotation_status",
            "status IN ('to_review', 'draft', 'sent', 'accepted', "
            "'preparing', 'declined', 'expired', 'cancelled')",
        )

    op.create_table(
        "customer_carts",
        sa.Column("cart_id", sa.Integer(), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="active",
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'submitted', 'abandoned')",
            name="ck_customer_cart_status",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("cart_id"),
    )
    op.create_index(
        "ix_customer_carts_customer_id",
        "customer_carts",
        ["customer_id"],
    )
    op.create_index(
        "ix_customer_carts_owner_id",
        "customer_carts",
        ["owner_id"],
    )
    op.create_index(
        "ix_customer_carts_status",
        "customer_carts",
        ["status"],
    )
    op.create_index(
        "uq_customer_carts_active_store",
        "customer_carts",
        ["customer_id", "owner_id"],
        unique=True,
        sqlite_where=sa.text("status = 'active'"),
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "customer_cart_items",
        sa.Column("cart_item_id", sa.Integer(), nullable=False),
        sa.Column("cart_id", sa.Integer(), nullable=False),
        sa.Column("source_quotation_item_id", sa.Integer(), nullable=True),
        sa.Column("product_id", sa.Integer(), nullable=True),
        sa.Column("product_name", sa.String(length=150), nullable=False),
        sa.Column("specification", sa.String(length=150), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit", sa.String(length=50), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.CheckConstraint(
            "quantity > 0",
            name="ck_customer_cart_item_quantity_positive",
        ),
        sa.CheckConstraint(
            "unit_price >= 0",
            name="ck_customer_cart_item_price_nonnegative",
        ),
        sa.CheckConstraint(
            "line_total >= 0",
            name="ck_customer_cart_item_total_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["cart_id"],
            ["customer_carts.cart_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.product_id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_quotation_item_id"],
            ["quotation_items.quotation_item_id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("cart_item_id"),
        sa.UniqueConstraint(
            "source_quotation_item_id",
            name="uq_customer_cart_item_source_quotation_item",
        ),
    )
    op.create_index(
        "ix_customer_cart_items_cart_id",
        "customer_cart_items",
        ["cart_id"],
    )
    op.create_index(
        "ix_customer_cart_items_product_id",
        "customer_cart_items",
        ["product_id"],
    )
    op.create_index(
        "ix_customer_cart_items_source_quotation_item_id",
        "customer_cart_items",
        ["source_quotation_item_id"],
    )


def downgrade():
    op.drop_index(
        "ix_customer_cart_items_source_quotation_item_id",
        table_name="customer_cart_items",
    )
    op.drop_index(
        "ix_customer_cart_items_product_id",
        table_name="customer_cart_items",
    )
    op.drop_index(
        "ix_customer_cart_items_cart_id",
        table_name="customer_cart_items",
    )
    op.drop_table("customer_cart_items")
    op.drop_index(
        "uq_customer_carts_active_store",
        table_name="customer_carts",
    )
    op.drop_index("ix_customer_carts_status", table_name="customer_carts")
    op.drop_index("ix_customer_carts_owner_id", table_name="customer_carts")
    op.drop_index("ix_customer_carts_customer_id", table_name="customer_carts")
    op.drop_table("customer_carts")

    op.execute(
        "UPDATE quotations SET status = 'declined' WHERE status = 'cancelled'"
    )
    with op.batch_alter_table("quotations") as batch_op:
        batch_op.drop_constraint("ck_quotation_status", type_="check")
        batch_op.create_check_constraint(
            "ck_quotation_status",
            "status IN ('to_review', 'draft', 'sent', 'accepted', "
            "'preparing', 'declined', 'expired')",
        )
