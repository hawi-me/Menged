"""tour extras: then-vs-now / tips on places, shared trips

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11
"""
from alembic import op
import sqlalchemy as sa


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("trip_places") as t:
        t.add_column(sa.Column("demo_id", sa.String(64), nullable=True))
        t.add_column(sa.Column("tip", sa.String(16), nullable=True))
    op.create_table(
        "trip_shares",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("code", sa.String(16), nullable=False),
        sa.Column("trip_id", sa.Integer(), sa.ForeignKey("trips.id", ondelete="CASCADE"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_trip_shares_code", "trip_shares", ["code"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_trip_shares_code", table_name="trip_shares")
    op.drop_table("trip_shares")
    with op.batch_alter_table("trip_places") as t:
        t.drop_column("tip")
        t.drop_column("demo_id")
