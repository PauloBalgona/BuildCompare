"""persist customer-confirmed delivery map pins

Revision ID: 9d64b712c30f
Revises: 7b41e8d2a6f0
Create Date: 2026-12-21 20:40:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "9d64b712c30f"
down_revision = "7b41e8d2a6f0"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("customer_carts") as batch_op:
        batch_op.add_column(sa.Column("delivery_latitude", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("delivery_longitude", sa.Float(), nullable=True))
        batch_op.create_check_constraint(
            "ck_customer_cart_delivery_coordinates",
            "(delivery_latitude IS NULL AND delivery_longitude IS NULL) OR "
            "(delivery_latitude IS NOT NULL AND delivery_longitude IS NOT NULL "
            "AND delivery_latitude BETWEEN -90 AND 90 "
            "AND delivery_longitude BETWEEN -180 AND 180)",
        )


def downgrade():
    with op.batch_alter_table("customer_carts") as batch_op:
        batch_op.drop_constraint(
            "ck_customer_cart_delivery_coordinates",
            type_="check",
        )
        batch_op.drop_column("delivery_longitude")
        batch_op.drop_column("delivery_latitude")
