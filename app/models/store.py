from datetime import datetime, timezone

from app.extensions import db


class StoreDetails(db.Model):
    __tablename__ = "store_details"
    __table_args__ = (
        db.Index(
            "ix_store_details_name_trgm",
            "store_name",
            postgresql_using="gin",
            postgresql_ops={"store_name": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
        db.Index(
            "ix_store_details_city_trgm",
            "city_municipality",
            postgresql_using="gin",
            postgresql_ops={"city_municipality": "gin_trgm_ops"},
        ).ddl_if(dialect="postgresql"),
    )

    store_id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer,
        db.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    store_name = db.Column(db.String(150), nullable=False)
    registered_business_name = db.Column(db.String(150), nullable=True)
    business_description = db.Column(db.Text, nullable=True)
    business_type = db.Column(
        db.String(100),
        nullable=False,
        default="Hardware & Construction Supply",
    )
    store_image_url = db.Column(db.String(500), nullable=True)
    tin_registration_no = db.Column(db.String(50), nullable=True)
    street_address = db.Column(db.String(255), nullable=False)
    barangay = db.Column(db.String(100), nullable=True)
    city_municipality = db.Column(db.String(100), nullable=False)
    province = db.Column(db.String(100), nullable=False)
    postal_code = db.Column(db.String(20), nullable=True)
    latitude = db.Column(db.Float, nullable=True)
    longitude = db.Column(db.Float, nullable=True)
    phone_number = db.Column(db.String(50), nullable=False)
    email_address = db.Column(db.String(150), nullable=False)
    operating_days = db.Column(db.String(100), nullable=True)
    opening_time = db.Column(db.Time, nullable=True)
    closing_time = db.Column(db.Time, nullable=True)
    is_open = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    owner = db.relationship("User", foreign_keys=[owner_id])
