"""Add fulfillment method to orders."""

from alembic import op
import sqlalchemy as sa


revision = "a92c3f4b7d10"
down_revision = "8d4a2c91f703"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("fulfillment_method", sa.String(length=20), nullable=True)
        )
        batch_op.create_check_constraint(
            "ck_order_fulfillment_method",
            "fulfillment_method IS NULL OR fulfillment_method IN ('delivery', 'pickup')",
        )

    op.execute(
        """
        UPDATE orders
        SET fulfillment_method = 'delivery'
        WHERE EXISTS (
            SELECT 1
            FROM deliveries
            WHERE deliveries.order_id = orders.order_id
              AND deliveries.owner_id = orders.owner_id
        )
        """
    )


def downgrade():
    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.drop_constraint("ck_order_fulfillment_method", type_="check")
        batch_op.drop_column("fulfillment_method")
