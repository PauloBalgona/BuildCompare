from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db


class Quotation(db.Model):
    __tablename__ = "quotations"
    __table_args__ = (
        db.UniqueConstraint("owner_id", "quotation_number", name="uq_quotation_owner_number"),
        db.CheckConstraint("subtotal >= 0", name="ck_quotation_subtotal_nonnegative"),
        db.CheckConstraint("delivery_fee >= 0", name="ck_quotation_delivery_fee_nonnegative"),
        db.CheckConstraint("discount >= 0", name="ck_quotation_discount_nonnegative"),
        db.CheckConstraint("quotation_total >= 0", name="ck_quotation_total_nonnegative"),
        db.CheckConstraint(
            "status IN ('to_review', 'draft', 'sent', 'accepted', 'preparing', 'declined', 'expired', 'cancelled')",
            name="ck_quotation_status",
        ),
    )

    quotation_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    quotation_number = db.Column(db.String(30), nullable=False)
    customer_name = db.Column(db.String(150), nullable=False)
    contact_number = db.Column(db.String(50), nullable=True)
    email_address = db.Column(db.String(150), nullable=True)
    project_name = db.Column(db.String(150), nullable=True)
    customer_message = db.Column(db.Text, nullable=True)
    fulfillment_method = db.Column(db.String(20), nullable=False, default="delivery")
    delivery_address = db.Column(db.Text, nullable=True)
    valid_until = db.Column(db.Date, nullable=True)
    message_to_customer = db.Column(db.Text, nullable=True)
    subtotal = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    delivery_fee = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    discount = db.Column(db.Numeric(12, 2), nullable=False, default=Decimal("0.00"))
    quotation_total = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    status = db.Column(db.String(20), nullable=False, default="draft", index=True)
    prepared_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    owner = db.relationship("User", foreign_keys=[owner_id])
    customer = db.relationship("User", foreign_keys=[customer_id])
    prepared_by = db.relationship("User", foreign_keys=[prepared_by_id])
    items = db.relationship(
        "QuotationItem",
        back_populates="quotation",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class QuotationItem(db.Model):
    __tablename__ = "quotation_items"
    __table_args__ = (
        db.CheckConstraint("quantity > 0", name="ck_quotation_item_quantity_positive"),
        db.CheckConstraint("unit_price >= 0", name="ck_quotation_item_price_nonnegative"),
        db.CheckConstraint("line_total >= 0", name="ck_quotation_item_total_nonnegative"),
    )

    quotation_item_id = db.Column(db.Integer, primary_key=True)
    quotation_id = db.Column(
        db.Integer,
        db.ForeignKey("quotations.quotation_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.product_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    product_name = db.Column(db.String(150), nullable=False)
    specification = db.Column(db.String(150), nullable=True)
    quantity = db.Column(db.Integer, nullable=False)
    unit = db.Column(db.String(50), nullable=False)
    unit_price = db.Column(db.Numeric(12, 2), nullable=False)
    line_total = db.Column(db.Numeric(12, 2), nullable=False)

    quotation = db.relationship("Quotation", back_populates="items")
    product = db.relationship("Product")
