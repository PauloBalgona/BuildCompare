from datetime import datetime, timezone

from app.extensions import db


class Payment(db.Model):
    __tablename__ = "payments"
    __table_args__ = (
        db.CheckConstraint("amount >= 0", name="ck_payment_amount_nonnegative"),
        db.CheckConstraint(
            "status IN ('awaiting_payment', 'paid', 'partial', 'failed')",
            name="ck_payment_status",
        ),
    )

    payment_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    reference_code = db.Column(db.String(50), nullable=False, index=True)
    order_id = db.Column(
        db.String(20),
        db.ForeignKey("orders.order_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    customer_name = db.Column(db.String(150), nullable=False)
    collection_method = db.Column(db.String(30), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    status = db.Column(
        db.String(24),
        nullable=False,
        default="awaiting_payment",
        index=True,
    )
    payment_reference = db.Column(db.String(150), nullable=True)
    recorded_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    paid_at = db.Column(db.DateTime(timezone=True), nullable=True, index=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

    owner = db.relationship("User", foreign_keys=[owner_id])
    customer = db.relationship("User", foreign_keys=[customer_id])
    recorded_by = db.relationship("User", foreign_keys=[recorded_by_id])
    order = db.relationship("Order")
