from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import text

from app.extensions import db


class CustomerCart(db.Model):
    __tablename__ = "customer_carts"
    __table_args__ = (
        db.CheckConstraint(
            "status IN ('active', 'submitted', 'abandoned')",
            name="ck_customer_cart_status",
        ),
        db.CheckConstraint(
            "fulfillment_method IS NULL OR fulfillment_method IN ('delivery', 'pickup')",
            name="ck_customer_cart_fulfillment_method",
        ),
        db.CheckConstraint(
            "delivery_fee >= 0",
            name="ck_customer_cart_delivery_fee_nonnegative",
        ),
        db.CheckConstraint(
            "(delivery_latitude IS NULL AND delivery_longitude IS NULL) OR "
            "(delivery_latitude IS NOT NULL AND delivery_longitude IS NOT NULL "
            "AND delivery_latitude BETWEEN -90 AND 90 "
            "AND delivery_longitude BETWEEN -180 AND 180)",
            name="ck_customer_cart_delivery_coordinates",
        ),
        db.Index(
            "uq_customer_carts_active_store",
            "customer_id",
            "owner_id",
            unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
    )

    cart_id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status = db.Column(
        db.String(20),
        nullable=False,
        default="active",
        server_default="active",
        index=True,
    )
    fulfillment_method = db.Column(db.String(20), nullable=True)
    recipient_name = db.Column(db.String(150), nullable=True)
    contact_number = db.Column(db.String(50), nullable=True)
    delivery_address = db.Column(db.Text, nullable=True)
    delivery_city_municipality = db.Column(db.String(100), nullable=True)
    delivery_latitude = db.Column(db.Float, nullable=True)
    delivery_longitude = db.Column(db.Float, nullable=True)
    delivery_instructions = db.Column(db.String(500), nullable=True)
    delivery_date = db.Column(db.Date, nullable=True)
    time_slot = db.Column(db.String(50), nullable=True)
    delivery_fee = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default="0.00",
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    customer = db.relationship("User", foreign_keys=[customer_id])
    owner = db.relationship("User", foreign_keys=[owner_id])
    items = db.relationship(
        "CustomerCartItem",
        back_populates="cart",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CustomerCartItem.cart_item_id",
    )


class CustomerCartItem(db.Model):
    __tablename__ = "customer_cart_items"
    __table_args__ = (
        db.CheckConstraint(
            "quantity > 0",
            name="ck_customer_cart_item_quantity_positive",
        ),
        db.CheckConstraint(
            "unit_price >= 0",
            name="ck_customer_cart_item_price_nonnegative",
        ),
        db.CheckConstraint(
            "line_total >= 0",
            name="ck_customer_cart_item_total_nonnegative",
        ),
        db.UniqueConstraint(
            "source_quotation_item_id",
            name="uq_customer_cart_item_source_quotation_item",
        ),
    )

    cart_item_id = db.Column(db.Integer, primary_key=True)
    cart_id = db.Column(
        db.Integer,
        db.ForeignKey("customer_carts.cart_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_quotation_item_id = db.Column(
        db.Integer,
        db.ForeignKey("quotation_items.quotation_item_id", ondelete="SET NULL"),
        nullable=True,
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

    cart = db.relationship("CustomerCart", back_populates="items")
    source_quotation_item = db.relationship("QuotationItem")
    product = db.relationship("Product")
