"""Persist customer checkout choices before order placement.

Revision ID: e3b4c9f1a520
Revises: b6d2f3a8c901
Create Date: 2026-12-19 00:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "e3b4c9f1a520"
down_revision = "b6d2f3a8c901"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("orders") as batch_op:
        batch_op.add_column(
            sa.Column("customer_contact_number", sa.String(50), nullable=True)
        )

    with op.batch_alter_table("customer_carts") as batch_op:
        batch_op.add_column(sa.Column("fulfillment_method", sa.String(20)))
        batch_op.add_column(sa.Column("recipient_name", sa.String(150)))
        batch_op.add_column(sa.Column("contact_number", sa.String(50)))
        batch_op.add_column(sa.Column("delivery_address", sa.Text()))
        batch_op.add_column(
            sa.Column("delivery_city_municipality", sa.String(100))
        )
        batch_op.add_column(
            sa.Column("delivery_instructions", sa.String(500))
        )
        batch_op.add_column(sa.Column("delivery_date", sa.Date()))
        batch_op.add_column(sa.Column("time_slot", sa.String(50)))
        batch_op.add_column(
            sa.Column(
                "delivery_fee",
                sa.Numeric(12, 2),
                server_default="0.00",
                nullable=False,
            )
        )
        batch_op.create_check_constraint(
            "ck_customer_cart_fulfillment_method",
            "fulfillment_method IS NULL OR fulfillment_method IN "
            "('delivery', 'pickup')",
        )
        batch_op.create_check_constraint(
            "ck_customer_cart_delivery_fee_nonnegative",
            "delivery_fee >= 0",
        )

    with op.batch_alter_table("deliveries") as batch_op:
        batch_op.add_column(
            sa.Column("delivery_instructions", sa.String(500), nullable=True)
        )


def downgrade():
    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_column("customer_contact_number")

    with op.batch_alter_table("deliveries") as batch_op:
        batch_op.drop_column("delivery_instructions")

    with op.batch_alter_table("customer_carts") as batch_op:
        batch_op.drop_constraint(
            "ck_customer_cart_delivery_fee_nonnegative",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_customer_cart_fulfillment_method",
            type_="check",
        )
        batch_op.drop_column("delivery_fee")
        batch_op.drop_column("time_slot")
        batch_op.drop_column("delivery_date")
        batch_op.drop_column("delivery_instructions")
        batch_op.drop_column("delivery_city_municipality")
        batch_op.drop_column("delivery_address")
        batch_op.drop_column("contact_number")
        batch_op.drop_column("recipient_name")
        batch_op.drop_column("fulfillment_method")
