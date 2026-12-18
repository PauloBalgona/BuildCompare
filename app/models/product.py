from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db


class Product(db.Model):
    __tablename__ = "products"
    __table_args__ = (
        db.UniqueConstraint("owner_id", "sku", name="uq_product_owner_sku"),
        db.Index(
            "ix_products_owner_search_sku",
            "owner_id",
            db.text("sku COLLATE NOCASE"),
        ).ddl_if(dialect="sqlite"),
        db.Index(
            "ix_products_owner_search_product_name",
            "owner_id",
            db.text("product_name COLLATE NOCASE"),
        ).ddl_if(dialect="sqlite"),
        db.Index(
            "ix_products_owner_search_brand",
            "owner_id",
            db.text("brand COLLATE NOCASE"),
        ).ddl_if(dialect="sqlite"),
        db.Index(
            "ix_products_name_trgm",
            "product_name",
            postgresql_using="gin",
            postgresql_ops={"product_name": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
        db.Index(
            "ix_products_brand_trgm",
            "brand",
            postgresql_using="gin",
            postgresql_ops={"brand": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
        db.Index(
            "ix_products_specification_trgm",
            "specification",
            postgresql_using="gin",
            postgresql_ops={"specification": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
        db.Index(
            "ix_products_owner_status_updated",
            "owner_id",
            "product_status",
            "updated_at",
            "product_id",
        ),
        db.Index(
            "ix_products_owner_search_specification",
            "owner_id",
            db.text("specification COLLATE NOCASE"),
        ).ddl_if(dialect="sqlite"),
        db.CheckConstraint("retail_price >= 0", name="ck_product_price_nonnegative"),
        db.CheckConstraint("stock_quantity >= 0", name="ck_product_stock_nonnegative"),
        db.CheckConstraint(
            "low_stock_threshold >= 0",
            name="ck_product_low_stock_threshold_nonnegative",
        ),
        db.CheckConstraint(
            "product_status IN ('active', 'draft', 'inactive')",
            name="ck_product_status",
        ),
    )

    product_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    sku = db.Column(db.String(50), nullable=False)
    product_name = db.Column(db.String(150), nullable=False)
    brand = db.Column(db.String(100), nullable=True)
    category_id = db.Column(
        db.Integer,
        db.ForeignKey("categories.category_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    classification_id = db.Column(
        db.Integer,
        db.ForeignKey("classifications.classification_id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    specification = db.Column(db.String(150), nullable=False)
    measurement_unit_id = db.Column(
        db.Integer,
        db.ForeignKey("measurement_units.unit_id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    description = db.Column(db.Text, nullable=True)
    retail_price = db.Column(
        db.Numeric(12, 2),
        nullable=False,
        default=Decimal("0.00"),
    )
    stock_quantity = db.Column(db.Integer, nullable=False, default=0)
    low_stock_threshold = db.Column(db.Integer, nullable=False, default=10)
    product_status = db.Column(db.String(20), nullable=False, default="active", index=True)
    image_url = db.Column(db.String(255), nullable=True)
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
    category = db.relationship("Category", back_populates="products")
    classification = db.relationship("Classification")
    measurement_unit = db.relationship("MeasurementUnit")