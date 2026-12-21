from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db


class Driver(db.Model):
    __tablename__ = "drivers"
    __table_args__ = (
        db.CheckConstraint(
            "availability_status IN ('available', 'on_delivery', 'offline')",
            name="ck_driver_availability_status",
        ),
    )

    driver_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        unique=True,
    )
    driver_name = db.Column(db.String(150), nullable=False)
    phone_number = db.Column(db.String(50), nullable=True)
    vehicle_info = db.Column(db.String(100), nullable=True)
    availability_status = db.Column(
        db.String(20),
        nullable=False,
        default="available",
        index=True,
    )
    current_assignment = db.Column(db.String(150), nullable=True)
    current_latitude = db.Column(db.Float, nullable=True)
    current_longitude = db.Column(db.Float, nullable=True)
    location_updated_at = db.Column(db.DateTime(timezone=True), nullable=True)

    owner = db.relationship("User", foreign_keys=[owner_id])
    user = db.relationship("User", foreign_keys=[user_id])


class Delivery(db.Model):
    __tablename__ = "deliveries"
    __table_args__ = (
        db.CheckConstraint("delivery_fee >= 0", name="ck_delivery_fee_nonnegative"),
        db.CheckConstraint("total_amount >= 0", name="ck_delivery_total_nonnegative"),
        db.CheckConstraint(
            "status IN ('scheduled', 'out_for_delivery', 'delivered', 'cancelled')",
            name="ck_delivery_status",
        ),
        db.Index("ix_deliveries_owner_status_date", "owner_id", "status", "delivery_date"),
    )

    delivery_id = db.Column(db.Integer, primary_key=True)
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
    customer_name = db.Column(db.String(150), nullable=False)
    contact_number = db.Column(db.String(50), nullable=True)
    delivery_address = db.Column(db.Text, nullable=False)
    delivery_instructions = db.Column(db.String(500), nullable=True)
    delivery_latitude = db.Column(db.Float, nullable=True)
    delivery_longitude = db.Column(db.Float, nullable=True)
    delivery_date = db.Column(db.Date, nullable=False, index=True)
    time_slot = db.Column(db.String(50), nullable=False)
    driver_id = db.Column(
        db.Integer,
        db.ForeignKey("drivers.driver_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    delivery_fee = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    total_amount = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    status = db.Column(db.String(24), nullable=False, default="scheduled", index=True)
    accepted_at = db.Column(db.DateTime(timezone=True), nullable=True)
    started_at = db.Column(db.DateTime(timezone=True), nullable=True)
    delivered_at = db.Column(db.DateTime(timezone=True), nullable=True)
    receiver_name = db.Column(db.String(150), nullable=True)
    proof_of_delivery_key = db.Column(db.String(64), nullable=True, unique=True)
    proof_uploaded_at = db.Column(db.DateTime(timezone=True), nullable=True)
    customer_confirmed_at = db.Column(db.DateTime(timezone=True), nullable=True)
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
    order = db.relationship("Order")
    driver = db.relationship("Driver")
    items = db.relationship(
        "DeliveryItem",
        back_populates="delivery",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    cod_collection = db.relationship(
        "CODCollection",
        back_populates="delivery",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class DeliveryItem(db.Model):
    __tablename__ = "delivery_items"
    __table_args__ = (
        db.CheckConstraint("quantity > 0", name="ck_delivery_item_quantity_positive"),
        db.CheckConstraint("line_total >= 0", name="ck_delivery_item_total_nonnegative"),
        db.CheckConstraint(
            "delivered_quantity IS NULL OR "
            "(delivered_quantity >= 0 AND delivered_quantity <= quantity)",
            name="ck_delivery_item_delivered_quantity",
        ),
    )

    delivery_item_id = db.Column(db.Integer, primary_key=True)
    delivery_id = db.Column(
        db.Integer,
        db.ForeignKey("deliveries.delivery_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.product_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    item_name = db.Column(db.String(150), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit = db.Column(db.String(50), nullable=False)
    line_total = db.Column(db.Numeric(12, 2), nullable=False)
    delivered_quantity = db.Column(db.Integer, nullable=True)

    delivery = db.relationship("Delivery", back_populates="items")
    product = db.relationship("Product")
