from datetime import UTC, datetime

from app.extensions import db


class CODCollection(db.Model):
    __tablename__ = "cod_collections"
    __table_args__ = (
        db.UniqueConstraint("delivery_id", name="uq_cod_collections_delivery_id"),
        db.CheckConstraint(
            "expected_amount >= 0",
            name="ck_cod_collection_expected_amount",
        ),
        db.CheckConstraint(
            "collected_amount >= 0",
            name="ck_cod_collection_collected_amount",
        ),
        db.CheckConstraint(
            "remitted_amount IS NULL OR remitted_amount >= 0",
            name="ck_cod_collection_remitted_amount",
        ),
        db.CheckConstraint(
            "status IN ('pending_remittance', 'disputed', 'verified')",
            name="ck_cod_collection_status",
        ),
        db.Index(
            "ix_cod_collections_owner_status",
            "owner_id",
            "status",
        ),
    )

    collection_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id = db.Column(
        db.String(20),
        db.ForeignKey("orders.order_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    delivery_id = db.Column(
        db.Integer,
        db.ForeignKey("deliveries.delivery_id", ondelete="CASCADE"),
        nullable=False,
    )
    expected_amount = db.Column(db.Numeric(12, 2), nullable=False)
    collected_amount = db.Column(db.Numeric(12, 2), nullable=False)
    remitted_amount = db.Column(db.Numeric(12, 2), nullable=True)
    collection_reference = db.Column(db.String(150), nullable=True)
    remittance_reference = db.Column(db.String(150), nullable=True)
    status = db.Column(
        db.String(24),
        nullable=False,
        default="pending_remittance",
        server_default="pending_remittance",
        index=True,
    )
    discrepancy_note = db.Column(db.String(1000), nullable=True)
    collected_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    collected_at = db.Column(db.DateTime(timezone=True), nullable=False)
    verified_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    verified_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        index=True,
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    owner = db.relationship("User", foreign_keys=[owner_id])
    order = db.relationship("Order", back_populates="cod_collections")
    delivery = db.relationship("Delivery", back_populates="cod_collection")
    collected_by = db.relationship("User", foreign_keys=[collected_by_id])
    verified_by = db.relationship("User", foreign_keys=[verified_by_id])


class OrderDispute(db.Model):
    __tablename__ = "order_disputes"
    __table_args__ = (
        db.CheckConstraint(
            "issue_type IN ('missing_items', 'damaged_items', 'wrong_items', "
            "'delivery_issue', 'payment_issue', 'other')",
            name="ck_order_dispute_issue_type",
        ),
        db.CheckConstraint(
            "status IN ('open', 'escalated', 'resolved')",
            name="ck_order_dispute_status",
        ),
        db.Index(
            "ix_order_disputes_owner_status_created",
            "owner_id",
            "status",
            "created_at",
        ),
    )

    dispute_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    order_id = db.Column(
        db.String(20),
        db.ForeignKey("orders.order_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    issue_type = db.Column(db.String(32), nullable=False)
    description = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="open", index=True)
    owner_response = db.Column(db.Text, nullable=True)
    admin_response = db.Column(db.Text, nullable=True)
    resolution = db.Column(db.Text, nullable=True)
    responded_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    responded_at = db.Column(db.DateTime(timezone=True), nullable=True)
    resolved_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    resolved_at = db.Column(db.DateTime(timezone=True), nullable=True)
    escalated_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    escalated_at = db.Column(db.DateTime(timezone=True), nullable=True)
    admin_responded_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    admin_responded_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        index=True,
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    owner = db.relationship("User", foreign_keys=[owner_id])
    customer = db.relationship("User", foreign_keys=[customer_id])
    order = db.relationship("Order", back_populates="disputes")
    responded_by = db.relationship("User", foreign_keys=[responded_by_id])
    resolved_by = db.relationship("User", foreign_keys=[resolved_by_id])
    escalated_by = db.relationship("User", foreign_keys=[escalated_by_id])
    admin_responded_by = db.relationship(
        "User",
        foreign_keys=[admin_responded_by_id],
    )
    evidence = db.relationship(
        "OrderDisputeEvidence",
        back_populates="dispute",
        cascade="all, delete-orphan",
        order_by="OrderDisputeEvidence.evidence_id",
        passive_deletes=True,
    )


class OrderDisputeEvidence(db.Model):
    __tablename__ = "order_dispute_evidence"
    __table_args__ = (
        db.CheckConstraint("file_size > 0", name="ck_dispute_evidence_size"),
    )

    evidence_id = db.Column(db.Integer, primary_key=True)
    dispute_id = db.Column(
        db.Integer,
        db.ForeignKey("order_disputes.dispute_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    storage_key = db.Column(db.String(64), nullable=False, unique=True)
    content_type = db.Column(db.String(40), nullable=False)
    file_size = db.Column(db.Integer, nullable=False)
    uploaded_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    dispute = db.relationship("OrderDispute", back_populates="evidence")
