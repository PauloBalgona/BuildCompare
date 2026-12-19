"""Track PayMongo Checkout Sessions and payments.

Revision ID: f4c2b9a741d6
Revises: e3b4c9f1a520
Create Date: 2026-12-19 22:00:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "f4c2b9a741d6"
down_revision = "e3b4c9f1a520"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_constraint("ck_order_payment_method", type_="check")
        batch_op.create_check_constraint(
            "ck_order_payment_method",
            "payment_method IN "
            "('cod', 'cash', 'gcash', 'maya', 'card', 'bank_transfer', 'paymongo')",
        )

    with op.batch_alter_table("payments") as batch_op:
        batch_op.add_column(sa.Column("checkout_session_id", sa.String(100)))
        batch_op.add_column(sa.Column("checkout_url", sa.Text()))
        batch_op.add_column(sa.Column("provider_payment_id", sa.String(100)))
        batch_op.add_column(sa.Column("provider_livemode", sa.Boolean()))
        batch_op.create_unique_constraint(
            "uq_payments_checkout_session_id",
            ["checkout_session_id"],
        )
        batch_op.create_unique_constraint(
            "uq_payments_provider_payment_id",
            ["provider_payment_id"],
        )


def downgrade():
    with op.batch_alter_table("payments") as batch_op:
        batch_op.drop_constraint(
            "uq_payments_provider_payment_id",
            type_="unique",
        )
        batch_op.drop_constraint(
            "uq_payments_checkout_session_id",
            type_="unique",
        )
        batch_op.drop_column("provider_livemode")
        batch_op.drop_column("provider_payment_id")
        batch_op.drop_column("checkout_url")
        batch_op.drop_column("checkout_session_id")

    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_constraint("ck_order_payment_method", type_="check")
        batch_op.create_check_constraint(
            "ck_order_payment_method",
            "payment_method IN "
            "('cod', 'cash', 'gcash', 'maya', 'card', 'bank_transfer')",
        )
