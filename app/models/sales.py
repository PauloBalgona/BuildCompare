from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db


class WalkInSale(db.Model):
    __tablename__ = "walk_in_sales"
    __table_args__ = (
        db.UniqueConstraint("owner_id", "transaction_code", name="uq_walk_in_sale_owner_code"),
        db.CheckConstraint("total_amount >= 0", name="ck_walk_in_sale_total_nonnegative"),
        db.CheckConstraint("amount_received >= 0", name="ck_walk_in_sale_received_nonnegative"),
        db.CheckConstraint("change_due >= 0", name="ck_walk_in_sale_change_nonnegative"),
        db.CheckConstraint(
            "payment_method IN ('cash', 'gcash', 'maya', 'card', 'bank_transfer')",
            name="ck_walk_in_sale_payment_method",
        ),
        db.CheckConstraint(
            "status IN ('unsaved', 'completed', 'cancelled')",
            name="ck_walk_in_sale_status",
        ),
    )

    sale_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    transaction_code = db.Column(db.String(30), nullable=False)
    customer_label = db.Column(
        db.String(150),
        nullable=False,
        default="Walk-in customer",
    )
    total_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    payment_method = db.Column(db.String(24), nullable=False, default="cash")
    amount_received = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    change_due = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    status = db.Column(db.String(20), nullable=False, default="completed", index=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

    owner = db.relationship("User", foreign_keys=[owner_id])
    items = db.relationship(
        "WalkInSaleItem",
        back_populates="sale",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class WalkInSaleItem(db.Model):
    __tablename__ = "walk_in_sale_items"
    __table_args__ = (
        db.CheckConstraint("quantity > 0", name="ck_walk_in_item_quantity_positive"),
        db.CheckConstraint("unit_price >= 0", name="ck_walk_in_item_price_nonnegative"),
        db.CheckConstraint("line_total >= 0", name="ck_walk_in_item_total_nonnegative"),
    )

    sale_item_id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(
        db.Integer,
        db.ForeignKey("walk_in_sales.sale_id", ondelete="CASCADE"),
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

    sale = db.relationship("WalkInSale", back_populates="items")
    product = db.relationship("Product")
