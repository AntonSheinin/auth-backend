"""Store the latest ordered playback attempt instead of temporary retry records."""

import sqlalchemy as sa
from alembic import op

revision = "20261213_010000"
down_revision = "20261213_000000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "playback_orders",
        sa.Column("token_id", sa.Integer(), sa.ForeignKey("tokens.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("client_ip", sa.String(45), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("callback_key", sa.String(64), nullable=False),
    )
    op.drop_table("retired_sessions")


def downgrade() -> None:
    op.drop_table("playback_orders")
    op.create_table(
        "retired_sessions",
        sa.Column("callback_key", sa.String(64), primary_key=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_retired_sessions_expires_at", "retired_sessions", ["expires_at"])
