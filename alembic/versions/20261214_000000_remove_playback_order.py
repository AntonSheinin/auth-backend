"""Remove signed playback-attempt state."""

import sqlalchemy as sa
from alembic import op

revision = "20261214_000000"
down_revision = "20261213_010000"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("playback_orders")


def downgrade() -> None:
    op.create_table(
        "playback_orders",
        sa.Column("token_id", sa.Integer(), sa.ForeignKey("tokens.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("client_ip", sa.String(45), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("callback_key", sa.String(64), nullable=False),
    )
