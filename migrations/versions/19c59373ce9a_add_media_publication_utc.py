# ruff: noqa: INP001
"""Store media publication timestamps in UTC alongside legacy dates."""

import sqlalchemy as sa
from alembic import op

revision = "19c59373ce9a"
down_revision = "c0736c9f5911"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable UTC timestamps so existing media rows retain their dates."""
    for table in ("watched_movies", "logged_games"):
        op.add_column(table, sa.Column("published_date_utc", sa.DateTime(), nullable=True))


def downgrade() -> None:
    """Remove the UTC columns."""
    for table in ("watched_movies", "logged_games"):
        op.drop_column(table, "published_date_utc")
