"""tour mode

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-23
"""
from alembic import op
import sqlalchemy as sa


revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as t:
        t.add_column(sa.Column("default_mode", sa.String(16), nullable=False, server_default="commute"))
    with op.batch_alter_table("trips") as t:
        t.add_column(sa.Column("mode", sa.String(16), nullable=False, server_default="commute"))
        t.add_column(sa.Column("tour_id", sa.String(64), nullable=True))
    with op.batch_alter_table("trip_places") as t:
        t.add_column(sa.Column("wikipedia", sa.String(255), nullable=True))
        t.add_column(sa.Column("wikidata", sa.String(32), nullable=True))
        t.add_column(sa.Column("story_short", sa.Text(), nullable=True))
        t.add_column(sa.Column("story_long", sa.Text(), nullable=True))
        t.add_column(sa.Column("story_source", sa.String(16), nullable=True))
        t.add_column(sa.Column("story_url", sa.String(512), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("trip_places") as t:
        for c in ("story_url", "story_source", "story_long", "story_short", "wikidata", "wikipedia"):
            t.drop_column(c)
    with op.batch_alter_table("trips") as t:
        t.drop_column("tour_id")
        t.drop_column("mode")
    with op.batch_alter_table("users") as t:
        t.drop_column("default_mode")
