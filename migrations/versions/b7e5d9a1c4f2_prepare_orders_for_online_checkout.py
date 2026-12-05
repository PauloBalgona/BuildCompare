"""Prepare orders for future online checkout and receipt tracking.

Revision ID: b7e5d9a1c4f2
Revises: a92c3f4b7d10
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "b7e5d9a1c4f2"
down_revision = "a92c3f4b7d10"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "created_by_id",
                sa.Integer(),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "customer_email",
                sa.String(length=255),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "order_source",
                sa.String(length=16),
                server_default="manual",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "receipt_email_status",
                sa.String(length=16),
                server_default="not_sent",
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "receipt_sent_to",
                sa.String(length=255),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "receipt_sent_at",
                sa.DateTime(timezone=True),
                nullable=True,
            )
        )
        batch_op.create_check_constraint(
            "ck_order_source",
            "order_source IN ('online', 'manual')",
        )
        batch_op.create_check_constraint(
            "ck_order_receipt_email_status",
            "receipt_email_status IN ('not_sent', 'sent', 'failed', 'skipped')",
        )
        batch_op.create_foreign_key(
            "fk_orders_created_by_id_users",
            "users",
            ["created_by_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(
            "ix_orders_created_by_id",
            ["created_by_id"],
            unique=False,
        )
        batch_op.create_index(
            "ix_orders_owner_source_payment_status",
            ["owner_id", "order_source", "payment_status"],
            unique=False,
        )


def downgrade():
    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.drop_index("ix_orders_owner_source_payment_status")
        batch_op.drop_index("ix_orders_created_by_id")
        batch_op.drop_constraint("fk_orders_created_by_id_users", type_="foreignkey")
        batch_op.drop_constraint("ck_order_receipt_email_status", type_="check")
        batch_op.drop_constraint("ck_order_source", type_="check")
        batch_op.drop_column("receipt_sent_at")
        batch_op.drop_column("receipt_sent_to")
        batch_op.drop_column("receipt_email_status")
        batch_op.drop_column("order_source")
        batch_op.drop_column("customer_email")
        batch_op.drop_column("created_by_id")
