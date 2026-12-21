"""add order management workflow

Revision ID: c8f31a2d9e64
Revises: d72a5c1e9b34
Create Date: 2026-12-20 02:10:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "c8f31a2d9e64"
down_revision = "d72a5c1e9b34"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_constraint("ck_order_status", type_="check")
        batch_op.drop_constraint("ck_order_payment_status", type_="check")
        batch_op.add_column(sa.Column("assigned_staff_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_orders_assigned_staff_id_users",
            "users",
            ["assigned_staff_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index("ix_orders_assigned_staff_id", ["assigned_staff_id"])
        batch_op.create_check_constraint(
            "ck_order_status",
            "order_status IN ('to_process', 'paid', 'processing', 'preparing', "
            "'ready_for_delivery', 'out_for_delivery', 'delivered', 'completed', "
            "'cancelled', 'refunded')",
        )
        batch_op.create_check_constraint(
            "ck_order_payment_status",
            "payment_status IN ('awaiting_payment', 'paid', 'partial', 'failed', 'refunded')",
        )

    with op.batch_alter_table("payments") as batch_op:
        batch_op.drop_constraint("ck_payment_status", type_="check")
        batch_op.add_column(sa.Column("provider_refund_id", sa.String(length=100), nullable=True))
        batch_op.add_column(sa.Column("provider_refund_status", sa.String(length=24), nullable=True))
        batch_op.create_unique_constraint(
            "uq_payments_provider_refund_id",
            ["provider_refund_id"],
        )
        batch_op.create_check_constraint(
            "ck_payment_status",
            "status IN ('awaiting_payment', 'paid', 'partial', 'failed', 'refunded')",
        )
        batch_op.create_check_constraint(
            "ck_payment_provider_refund_status",
            "provider_refund_status IS NULL OR provider_refund_status IN "
            "('pending', 'succeeded', 'failed')",
        )

    op.create_table(
        "order_activities",
        sa.Column("activity_id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.String(length=20), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("assigned_staff_id", sa.Integer(), nullable=True),
        sa.Column("event_type", sa.String(length=16), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=True),
        sa.Column("to_status", sa.String(length=32), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event_type IN ('status', 'payment', 'assignment', 'note', 'refund')",
            name="ck_order_activity_event_type",
        ),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["assigned_staff_id"],
            ["users.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.order_id"], ondelete="CASCADE"),
    )
    op.create_index("ix_order_activities_order_id", "order_activities", ["order_id"])
    op.create_index("ix_order_activities_actor_id", "order_activities", ["actor_id"])
    op.create_index(
        "ix_order_activities_event_type",
        "order_activities",
        ["event_type"],
    )
    op.create_index(
        "ix_order_activities_created_at",
        "order_activities",
        ["created_at"],
    )
    op.create_index(
        "ix_order_activities_order_created",
        "order_activities",
        ["order_id", "created_at", "activity_id"],
    )
    op.execute(
        sa.text(
            "INSERT INTO order_activities "
            "(order_id, event_type, to_status, created_at) "
            "SELECT order_id, 'status', order_status, created_at FROM orders"
        )
    )


def downgrade():
    op.execute(
        sa.text(
            "UPDATE orders SET order_status = CASE order_status "
            "WHEN 'paid' THEN 'to_process' "
            "WHEN 'processing' THEN 'to_process' "
            "WHEN 'ready_for_delivery' THEN 'preparing' "
            "WHEN 'completed' THEN 'delivered' "
            "WHEN 'refunded' THEN 'cancelled' "
            "ELSE order_status END"
        )
    )
    op.execute(
        sa.text(
            "UPDATE orders SET payment_status = 'paid' "
            "WHERE payment_status = 'refunded'"
        )
    )
    op.execute(
        sa.text(
            "UPDATE payments SET status = 'paid' WHERE status = 'refunded'"
        )
    )
    op.drop_table("order_activities")

    with op.batch_alter_table("payments") as batch_op:
        batch_op.drop_constraint("ck_payment_provider_refund_status", type_="check")
        batch_op.drop_constraint("ck_payment_status", type_="check")
        batch_op.drop_constraint("uq_payments_provider_refund_id", type_="unique")
        batch_op.drop_column("provider_refund_status")
        batch_op.drop_column("provider_refund_id")
        batch_op.create_check_constraint(
            "ck_payment_status",
            "status IN ('awaiting_payment', 'paid', 'partial', 'failed')",
        )

    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_constraint("ck_order_status", type_="check")
        batch_op.drop_constraint("ck_order_payment_status", type_="check")
        batch_op.drop_index("ix_orders_assigned_staff_id")
        batch_op.drop_constraint(
            "fk_orders_assigned_staff_id_users",
            type_="foreignkey",
        )
        batch_op.drop_column("assigned_staff_id")
        batch_op.create_check_constraint(
            "ck_order_status",
            "order_status IN ('to_process', 'preparing', 'out_for_delivery', "
            "'delivered', 'cancelled')",
        )
        batch_op.create_check_constraint(
            "ck_order_payment_status",
            "payment_status IN ('awaiting_payment', 'paid', 'partial', 'failed')",
        )
