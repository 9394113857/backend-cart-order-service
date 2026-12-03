"""add order payment method and item display snapshots

Revision ID: 8d4f2a1c6b90
Revises: 3c7a91e2d5f4
Create Date: 2026-12-03
"""
from alembic import op
import sqlalchemy as sa

revision = "8d4f2a1c6b90"
down_revision = "3c7a91e2d5f4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "orders",
        sa.Column(
            "payment_method",
            sa.String(length=30),
            nullable=False,
            server_default="cash_on_delivery"
        )
    )
    op.add_column("order_items", sa.Column("product_name", sa.String(length=200), nullable=True))
    op.add_column("order_items", sa.Column("color", sa.String(length=50), nullable=True))


def downgrade():
    op.drop_column("order_items", "color")
    op.drop_column("order_items", "product_name")
    op.drop_column("orders", "payment_method")
