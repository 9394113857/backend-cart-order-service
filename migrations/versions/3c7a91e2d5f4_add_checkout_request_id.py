"""add unique checkout request id to orders

Revision ID: 3c7a91e2d5f4
Revises: b93a1f66d71e
Create Date: 2026-12-01
"""
from alembic import op
import sqlalchemy as sa

revision = "3c7a91e2d5f4"
down_revision = "b93a1f66d71e"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("orders", sa.Column("checkout_request_id", sa.String(length=36), nullable=True))
    op.create_unique_constraint(
        "uq_orders_checkout_request_id", "orders", ["checkout_request_id"]
    )


def downgrade():
    op.drop_constraint("uq_orders_checkout_request_id", "orders", type_="unique")
    op.drop_column("orders", "checkout_request_id")
