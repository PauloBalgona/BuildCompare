"""defer PayMongo orders until payment is confirmed

Revision ID: d72a5c1e9b34
Revises: ab83e21d4f09
Create Date: 2026-12-20 01:35:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "d72a5c1e9b34"
down_revision = "ab83e21d4f09"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("payments") as batch_op:
        batch_op.add_column(sa.Column("customer_cart_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("checkout_snapshot", sa.JSON(), nullable=True))
        batch_op.create_foreign_key(
            "fk_payments_customer_cart_id_customer_carts",
            "customer_carts",
            ["customer_cart_id"],
            ["cart_id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            "ix_payments_customer_cart_id",
            ["customer_cart_id"],
            unique=False,
        )


def downgrade():
    with op.batch_alter_table("payments") as batch_op:
        batch_op.drop_index("ix_payments_customer_cart_id")
        batch_op.drop_constraint(
            "fk_payments_customer_cart_id_customer_carts",
            type_="foreignkey",
        )
        batch_op.drop_column("checkout_snapshot")
        batch_op.drop_column("customer_cart_id")
