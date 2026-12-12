from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db

classification_categories = db.Table(
    "classification_categories",
    db.Column(
        "classification_id",
        db.Integer,
        db.ForeignKey("classifications.classification_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    db.Column(
        "category_id",
        db.Integer,
        db.ForeignKey("categories.category_id", ondelete="CASCADE"),
        primary_key=True,
    ),
)

measurement_unit_categories = db.Table(
    "measurement_unit_categories",
    db.Column(
        "unit_id",
        db.Integer,
        db.ForeignKey("measurement_units.unit_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    db.Column(
        "category_id",
        db.Integer,
        db.ForeignKey("categories.category_id", ondelete="CASCADE"),
        primary_key=True,
    ),
    db.Index("ix_measurement_unit_categories_category_id", "category_id"),
)


class MeasurementUnit(db.Model):
    __tablename__ = "measurement_units"
    __table_args__ = (
        db.CheckConstraint(
            "conversion_value > 0",
            name="ck_measurement_unit_conversion_positive",
        ),
        db.CheckConstraint(
            "status IN ('active', 'inactive')",
            name="ck_measurement_unit_status",
        ),
    )

    unit_id = db.Column(db.Integer, primary_key=True)
    unit_name = db.Column(db.String(50), nullable=False, unique=True)
    abbreviation = db.Column(db.String(20), nullable=False)
    measurement_type = db.Column(db.String(50), nullable=False)
    conversion_value = db.Column(
        db.Numeric(10, 4),
        nullable=False,
        default=Decimal("1.0000"),
    )
    status = db.Column(db.String(20), nullable=False, default="active")
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    categories = db.relationship(
        "Category",
        secondary=measurement_unit_categories,
        backref="measurement_units",
    )


class Classification(db.Model):
    __tablename__ = "classifications"
    __table_args__ = (
        db.CheckConstraint(
            "status IN ('active', 'inactive')",
            name="ck_classification_status",
        ),
    )

    classification_id = db.Column(db.Integer, primary_key=True)
    classification_name = db.Column(db.String(150), nullable=False, unique=True)
    description = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(20), nullable=False, default="active")
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    categories = db.relationship(
        "Category",
        secondary=classification_categories,
        backref="classifications",
    )


class PriceHistory(db.Model):
    __tablename__ = "price_history"
    __table_args__ = (
        db.CheckConstraint("old_price >= 0", name="ck_price_history_old_nonnegative"),
        db.CheckConstraint("new_price >= 0", name="ck_price_history_new_nonnegative"),
    )

    price_history_id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.product_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    old_price = db.Column(db.Numeric(12, 2), nullable=False)
    new_price = db.Column(db.Numeric(12, 2), nullable=False)
    reason = db.Column(db.String(255), nullable=True)
    changed_by_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    changed_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

    product = db.relationship("Product")
    changed_by = db.relationship("User", foreign_keys=[changed_by_id])


class StockMovement(db.Model):
    __tablename__ = "stock_movements"

    movement_id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.product_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    quantity_change = db.Column(db.Integer, nullable=False)
    movement_reason = db.Column(db.String(100), nullable=False)
    reference_notes = db.Column(db.String(255), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

    product = db.relationship("Product")
