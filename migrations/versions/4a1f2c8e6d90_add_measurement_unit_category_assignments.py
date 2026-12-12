"""Associate measurement units with product categories."""

import sqlalchemy as sa
from alembic import op

revision = "4a1f2c8e6d90"
down_revision = "3b1a9c5e7d20"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "measurement_unit_categories",
        sa.Column("unit_id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.category_id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["unit_id"],
            ["measurement_units.unit_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("unit_id", "category_id"),
    )
    op.create_index(
        "ix_measurement_unit_categories_category_id",
        "measurement_unit_categories",
        ["category_id"],
    )

    op.execute(
        sa.text(
            """
            INSERT INTO measurement_unit_categories (unit_id, category_id)
            SELECT DISTINCT measurement_unit_id, category_id
            FROM products
            WHERE measurement_unit_id IS NOT NULL
              AND category_id IS NOT NULL
            """
        )
    )
    op.execute(
        sa.text(
            """
            INSERT INTO classification_categories (classification_id, category_id)
            SELECT DISTINCT products.classification_id, products.category_id
            FROM products
            WHERE products.classification_id IS NOT NULL
              AND products.category_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM classification_categories
                  WHERE classification_categories.classification_id =
                        products.classification_id
                    AND classification_categories.category_id =
                        products.category_id
              )
            """
        )
    )


def downgrade():
    op.drop_table("measurement_unit_categories")
