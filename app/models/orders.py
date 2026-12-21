from datetime import datetime, timezone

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
            "payment_method IN ('cod', 'cash', 'gcash', 'maya', 'card', 'bank_transfer', 'paymongo')",
            name="ck_order_payment_method",
        ),
        db.CheckConstraint(
            "payment_status IN ('awaiting_payment', 'paid', 'partial', 'failed', 'refunded')",
            name="ck_order_payment_status",
        ),
        db.CheckConstraint(
            "fulfillment_method IS NULL OR fulfillment_method IN ('delivery', 'pickup')",
            name="ck_order_fulfillment_method",
        ),
        db.CheckConstraint(
            "order_status IN ('to_process', 'paid', 'processing', 'preparing', "
            "'ready_for_delivery', 'out_for_delivery', 'delivered', 'completed', "
            "'cancelled', 'refunded')",
            name="ck_order_status",
        ),
    )

    OPEN_STATUSES = (
        "to_process",
        "paid",
        "processing",
        "preparing",
        "ready_for_delivery",
    )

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
    customer_contact_number = db.Column(db.String(50), nullable=True)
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
    assigned_staff_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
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
    assigned_staff = db.relationship("User", foreign_keys=[assigned_staff_id])
    items = db.relationship(
        "OrderItem",
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    activities = db.relationship(
        "OrderActivity",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderActivity.created_at, OrderActivity.activity_id",
        passive_deletes=True,
    )
    disputes = db.relationship(
        "OrderDispute",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="OrderDispute.created_at, OrderDispute.dispute_id",
        passive_deletes=True,
    )
    cod_collections = db.relationship(
        "CODCollection",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="CODCollection.created_at, CODCollection.collection_id",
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


class OrderActivity(db.Model):
    __tablename__ = "order_activities"
    __table_args__ = (
        db.CheckConstraint(
            "event_type IN ('status', 'payment', 'assignment', 'note', 'refund')",
            name="ck_order_activity_event_type",
        ),
        db.Index(
            "ix_order_activities_order_created",
            "order_id",
            "created_at",
            "activity_id",
        ),
    )

    activity_id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(
        db.String(20),
        db.ForeignKey("orders.order_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    actor_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    assigned_staff_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    event_type = db.Column(db.String(16), nullable=False, index=True)
    from_status = db.Column(db.String(32), nullable=True)
    to_status = db.Column(db.String(32), nullable=True)
    note = db.Column(db.Text, nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

    order = db.relationship("Order", back_populates="activities")
    actor = db.relationship("User", foreign_keys=[actor_id])
    assigned_staff = db.relationship("User", foreign_keys=[assigned_staff_id])
