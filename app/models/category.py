from datetime import datetime, timezone

from app.extensions import db


class Category(db.Model):
    __tablename__ = "categories"
    __table_args__ = (
        db.UniqueConstraint("owner_id", "category_name", name="uq_category_owner_name"),
        db.Index(
            "ix_categories_name_trgm",
            "category_name",
            postgresql_using="gin",
            postgresql_ops={"category_name": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
        db.CheckConstraint(
            "status IN ('active', 'inactive')",
            name="ck_category_status",
        ),
    )

    category_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    category_name = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text, nullable=True)
    image_url = db.Column(db.String(255), nullable=True)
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

    products = db.relationship("Product", back_populates="category")