# ruff: noqa: INP001
"""Queue pending Discord notifications for media entries."""

import sqlalchemy as sa
from alembic import op

revision = "0b6300d25f39"
down_revision = "19c59373ce9a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the pending notification table."""
    op.create_table(
        "media_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("service", sa.String(16), nullable=False),
        sa.Column("channel_id", sa.Integer(), nullable=False),
        sa.Column("discord_id", sa.Integer(), nullable=False),
        sa.Column("embeds", sa.JSON(), nullable=False),
    )
    op.create_index("ix_media_notifications_service_channel", "media_notifications", ["service", "channel_id"])


def downgrade() -> None:
    """Remove the pending notification table."""
    op.drop_table("media_notifications")
