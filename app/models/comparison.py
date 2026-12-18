from datetime import UTC, datetime

from app.extensions import db


class CustomerComparisonList(db.Model):
    __tablename__ = "customer_comparison_lists"
    __table_args__ = (
        db.CheckConstraint(
            "length(trim(project_name)) > 0",
            name="ck_customer_comparison_list_project_name_nonempty",
        ),
        db.Index(
            "ix_customer_comparison_lists_customer_updated",
            "customer_id",
            "updated_at",
        ),
    )

    list_id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    project_name = db.Column(db.String(150), nullable=False)
    project_location = db.Column(db.String(150), nullable=True)
    project_description = db.Column(db.Text, nullable=True)
    target_date = db.Column(db.Date, nullable=True)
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
    items = db.relationship(
        "CustomerComparisonItem",
        back_populates="comparison_list",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="CustomerComparisonItem.sort_order, CustomerComparisonItem.item_id",
    )


class CustomerComparisonItem(db.Model):
    __tablename__ = "customer_comparison_items"
    __table_args__ = (
        db.CheckConstraint(
            "quantity > 0",
            name="ck_customer_comparison_item_quantity_positive",
        ),
        db.UniqueConstraint(
            "list_id",
            "product_id",
            name="uq_customer_comparison_item_product",
        ),
    )

    item_id = db.Column(db.Integer, primary_key=True)
    list_id = db.Column(
        db.Integer,
        db.ForeignKey("customer_comparison_lists.list_id", ondelete="CASCADE"),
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
    brand = db.Column(db.String(100), nullable=True)
    specification = db.Column(db.String(150), nullable=False, default="")
    unit = db.Column(db.String(50), nullable=False, default="unit")
    category_name = db.Column(db.String(150), nullable=True)
    image_url = db.Column(db.String(500), nullable=True)
    quantity = db.Column(db.Integer, nullable=False, default=1)
    sort_order = db.Column(db.Integer, nullable=False, default=0)

    comparison_list = db.relationship(
        "CustomerComparisonList",
        back_populates="items",
    )
    product = db.relationship("Product")