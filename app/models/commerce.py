from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db


class Order(db.Model):
    __tablename__ = "orders"
    __table_args__ = (
        db.Index("ix_orders_owner_status_created", "owner_id", "order_status", "created_at"),
        db.Index("ix_orders_owner_created", "owner_id", "created_at"),
        db.Index(
            "ix_orders_owner_source_payment_status",
            "owner_id",
            "order_source",
            "payment_status",
        ),
        db.CheckConstraint("amount >= 0", name="ck_order_amount_nonnegative"),
        db.CheckConstraint(
            "order_source IN ('online', 'manual')",
            name="ck_order_source",
        ),
        db.CheckConstraint(
            "receipt_email_status IN ('not_sent', 'sent', 'failed', 'skipped')",
            name="ck_order_receipt_email_status",
        ),
        db.CheckConstraint(
            "payment_method IN ('cod', 'cash', 'gcash', 'maya', 'card', 'bank_transfer')",
            name="ck_order_payment_method",
        ),
        db.CheckConstraint(
            "payment_status IN ('awaiting_payment', 'paid', 'partial', 'failed')",
            name="ck_order_payment_status",
        ),
        db.CheckConstraint(
            "fulfillment_method IS NULL OR fulfillment_method IN ('delivery', 'pickup')",
            name="ck_order_fulfillment_method",
        ),
        db.CheckConstraint(
            "order_status IN ('to_process', 'preparing', 'out_for_delivery', 'delivered', 'cancelled')",
            name="ck_order_status",
        ),
    )

    OPEN_STATUSES = ("to_process", "preparing")

    order_id = db.Column(db.String(20), primary_key=True)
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
    created_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    customer_name = db.Column(db.String(150), nullable=False)
    customer_email = db.Column(db.String(255), nullable=True)
    order_source = db.Column(
        db.String(16),
        nullable=False,
        default="manual",
        server_default="manual",
    )
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    payment_method = db.Column(db.String(24), nullable=False, default="cod")
    payment_status = db.Column(
        db.String(24),
        nullable=False,
        default="awaiting_payment",
        index=True,
    )
    fulfillment_method = db.Column(
        db.String(20),
        nullable=True,
        default="delivery",
    )
    order_status = db.Column(
        db.String(32),
        nullable=False,
        default="to_process",
        index=True,
    )
    receipt_email_status = db.Column(
        db.String(16),
        nullable=False,
        default="not_sent",
        server_default="not_sent",
    )
    receipt_sent_to = db.Column(db.String(255), nullable=True)
    receipt_sent_at = db.Column(db.DateTime(timezone=True), nullable=True)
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
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    items = db.relationship(
        "OrderItem",
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class OrderItem(db.Model):
    __tablename__ = "order_items"
    __table_args__ = (
        db.CheckConstraint("quantity > 0", name="ck_order_item_quantity_positive"),
        db.CheckConstraint("unit_price >= 0", name="ck_order_item_price_nonnegative"),
        db.CheckConstraint("line_total >= 0", name="ck_order_item_total_nonnegative"),
    )

    order_item_id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(
        db.String(20),
        db.ForeignKey("orders.order_id", ondelete="CASCADE"),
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

    order = db.relationship("Order", back_populates="items")
    product = db.relationship("Product")


class Quotation(db.Model):
    __tablename__ = "quotations"
    __table_args__ = (
        db.UniqueConstraint("owner_id", "quotation_number", name="uq_quotation_owner_number"),
        db.CheckConstraint("subtotal >= 0", name="ck_quotation_subtotal_nonnegative"),
        db.CheckConstraint("delivery_fee >= 0", name="ck_quotation_delivery_fee_nonnegative"),
        db.CheckConstraint("discount >= 0", name="ck_quotation_discount_nonnegative"),
        db.CheckConstraint("quotation_total >= 0", name="ck_quotation_total_nonnegative"),
        db.CheckConstraint(
            "status IN ('to_review', 'draft', 'sent', 'accepted', 'preparing', 'declined', 'expired')",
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


class DeliveryItem(db.Model):
    __tablename__ = "delivery_items"
    __table_args__ = (
        db.CheckConstraint("quantity > 0", name="ck_delivery_item_quantity_positive"),
        db.CheckConstraint("line_total >= 0", name="ck_delivery_item_total_nonnegative"),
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

    delivery = db.relationship("Delivery", back_populates="items")
    product = db.relationship("Product")
