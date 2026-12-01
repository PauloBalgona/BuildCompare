"""Clean user columns and add review_remarks

Revision ID: 77c1a26cf31a
Revises: c7bdc5e8f994
Create Date: 2026-12-01 20:23:44.666652

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '77c1a26cf31a'
down_revision = 'c7bdc5e8f994'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('review_remarks', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('review_remarks')