# ruff: noqa: INP001
"""Store active countdown schedules."""

import sqlalchemy as sa
from alembic import op

revision = "8dfb350a2d13"
down_revision = "0b6300d25f39"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the countdowns table."""
    # The bot also creates missing tables during database initialization.
    op.create_table(
        "countdowns",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("creator_discord_id", sa.Integer(), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(128), nullable=False),
        sa.Column("event_date", sa.Date(), nullable=False),
        sa.Column("posting_time", sa.Time(), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("last_posted_date", sa.Date(), nullable=True),
        if_not_exists=True,
        sqlite_autoincrement=True,
    )


def downgrade() -> None:
    """Remove the countdowns table."""
    op.drop_table("countdowns")
