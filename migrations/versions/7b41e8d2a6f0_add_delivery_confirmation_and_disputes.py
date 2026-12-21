"""add delivery confirmation, COD remittance, and order disputes

Revision ID: 7b41e8d2a6f0
Revises: c8f31a2d9e64
Create Date: 2026-12-21 11:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

revision = "7b41e8d2a6f0"
down_revision = "c8f31a2d9e64"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("deliveries") as batch_op:
        batch_op.add_column(sa.Column("receiver_name", sa.String(length=150)))
        batch_op.add_column(sa.Column("proof_of_delivery_key", sa.String(length=64)))
        batch_op.add_column(sa.Column("proof_uploaded_at", sa.DateTime(timezone=True)))
        batch_op.add_column(sa.Column("customer_confirmed_at", sa.DateTime(timezone=True)))
        batch_op.create_unique_constraint(
            "uq_deliveries_proof_of_delivery_key",
            ["proof_of_delivery_key"],
        )

    with op.batch_alter_table("delivery_items") as batch_op:
        batch_op.add_column(sa.Column("delivered_quantity", sa.Integer()))
        batch_op.create_check_constraint(
            "ck_delivery_item_delivered_quantity",
            "delivered_quantity IS NULL OR "
            "(delivered_quantity >= 0 AND delivered_quantity <= quantity)",
        )

    op.create_table(
        "cod_collections",
        sa.Column("collection_id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.String(length=20), nullable=False),
        sa.Column("delivery_id", sa.Integer(), nullable=False),
        sa.Column("expected_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("collected_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("remitted_amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("collection_reference", sa.String(length=150), nullable=True),
        sa.Column("remittance_reference", sa.String(length=150), nullable=True),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default="pending_remittance",
        ),
        sa.Column("discrepancy_note", sa.String(length=1000), nullable=True),
        sa.Column("collected_by_id", sa.Integer(), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_by_id", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "expected_amount >= 0",
            name="ck_cod_collection_expected_amount",
        ),
        sa.CheckConstraint(
            "collected_amount >= 0",
            name="ck_cod_collection_collected_amount",
        ),
        sa.CheckConstraint(
            "remitted_amount IS NULL OR remitted_amount >= 0",
            name="ck_cod_collection_remitted_amount",
        ),
        sa.CheckConstraint(
            "status IN ('pending_remittance', 'disputed', 'verified')",
            name="ck_cod_collection_status",
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.order_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["delivery_id"], ["deliveries.delivery_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["collected_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["verified_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.UniqueConstraint("delivery_id", name="uq_cod_collections_delivery_id"),
    )
    op.create_index("ix_cod_collections_owner_id", "cod_collections", ["owner_id"])
    op.create_index("ix_cod_collections_order_id", "cod_collections", ["order_id"])
    op.create_index("ix_cod_collections_status", "cod_collections", ["status"])
    op.create_index(
        "ix_cod_collections_collected_by_id",
        "cod_collections",
        ["collected_by_id"],
    )
    op.create_index(
        "ix_cod_collections_verified_by_id",
        "cod_collections",
        ["verified_by_id"],
    )
    op.create_index(
        "ix_cod_collections_created_at",
        "cod_collections",
        ["created_at"],
    )
    op.create_index(
        "ix_cod_collections_owner_status",
        "cod_collections",
        ["owner_id", "status"],
    )

    op.create_table(
        "order_disputes",
        sa.Column("dispute_id", sa.Integer(), primary_key=True),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.String(length=20), nullable=False),
        sa.Column("customer_id", sa.Integer(), nullable=True),
        sa.Column("issue_type", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("owner_response", sa.Text(), nullable=True),
        sa.Column("admin_response", sa.Text(), nullable=True),
        sa.Column("resolution", sa.Text(), nullable=True),
        sa.Column("responded_by_id", sa.Integer(), nullable=True),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by_id", sa.Integer(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("escalated_by_id", sa.Integer(), nullable=True),
        sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("admin_responded_by_id", sa.Integer(), nullable=True),
        sa.Column("admin_responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "issue_type IN ('missing_items', 'damaged_items', 'wrong_items', "
            "'delivery_issue', 'payment_issue', 'other')",
            name="ck_order_dispute_issue_type",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'escalated', 'resolved')",
            name="ck_order_dispute_status",
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.order_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["customer_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["responded_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["resolved_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["escalated_by_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["admin_responded_by_id"],
            ["users.id"],
            ondelete="SET NULL",
        ),
    )
    op.create_index("ix_order_disputes_owner_id", "order_disputes", ["owner_id"])
    op.create_index("ix_order_disputes_order_id", "order_disputes", ["order_id"])
    op.create_index("ix_order_disputes_customer_id", "order_disputes", ["customer_id"])
    op.create_index("ix_order_disputes_status", "order_disputes", ["status"])
    op.create_index("ix_order_disputes_created_at", "order_disputes", ["created_at"])
    op.create_index(
        "ix_order_disputes_owner_status_created",
        "order_disputes",
        ["owner_id", "status", "created_at"],
    )

    op.create_table(
        "order_dispute_evidence",
        sa.Column("evidence_id", sa.Integer(), primary_key=True),
        sa.Column("dispute_id", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(length=64), nullable=False),
        sa.Column("content_type", sa.String(length=40), nullable=False),
        sa.Column("file_size", sa.Integer(), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("file_size > 0", name="ck_dispute_evidence_size"),
        sa.ForeignKeyConstraint(
            ["dispute_id"],
            ["order_disputes.dispute_id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "storage_key",
            name="uq_order_dispute_evidence_storage_key",
        ),
    )
    op.create_index(
        "ix_order_dispute_evidence_dispute_id",
        "order_dispute_evidence",
        ["dispute_id"],
    )


def downgrade():
    op.drop_table("order_dispute_evidence")
    op.drop_table("order_disputes")
    op.drop_table("cod_collections")

    with op.batch_alter_table("delivery_items") as batch_op:
        batch_op.drop_constraint(
            "ck_delivery_item_delivered_quantity",
            type_="check",
        )
        batch_op.drop_column("delivered_quantity")

    with op.batch_alter_table("deliveries") as batch_op:
        batch_op.drop_constraint(
            "uq_deliveries_proof_of_delivery_key",
            type_="unique",
        )
        batch_op.drop_column("customer_confirmed_at")
        batch_op.drop_column("proof_uploaded_at")
        batch_op.drop_column("proof_of_delivery_key")
        batch_op.drop_column("receiver_name")
