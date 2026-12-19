"""Track PayMongo Payment Intents for custom checkout.

Revision ID: ab83e21d4f09
Revises: f4c2b9a741d6
Create Date: 2026-12-20 00:50:00.000000
"""

import sqlalchemy as sa
from alembic import op

revision = "ab83e21d4f09"
down_revision = "f4c2b9a741d6"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("payments") as batch_op:
        batch_op.add_column(sa.Column("payment_intent_id", sa.String(100)))
        batch_op.add_column(sa.Column("provider_client_key", sa.String(255)))
        batch_op.add_column(sa.Column("paymongo_method_type", sa.String(40)))
        batch_op.create_unique_constraint(
            "uq_payments_payment_intent_id",
            ["payment_intent_id"],
        )


def downgrade():
    with op.batch_alter_table("payments") as batch_op:
        batch_op.drop_constraint(
            "uq_payments_payment_intent_id",
            type_="unique",
        )
        batch_op.drop_column("paymongo_method_type")
        batch_op.drop_column("provider_client_key")
        batch_op.drop_column("payment_intent_id")
