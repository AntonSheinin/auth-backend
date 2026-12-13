"""Track shared playback sessions and recently replaced callbacks."""

import sqlalchemy as sa
from alembic import op

revision = "20261213_000000"
down_revision = "001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("active_sessions_token_id_fkey", "active_sessions", type_="foreignkey")
    op.add_column("active_sessions", sa.Column("provider", sa.String(12), server_default="flussonic", nullable=False))
    op.add_column("active_sessions", sa.Column("native_session_id", sa.String(255)))
    op.add_column("active_sessions", sa.Column("callback_key", sa.String(64)))
    op.create_table(
        "retired_sessions",
        sa.Column("callback_key", sa.String(64), primary_key=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_retired_sessions_expires_at", "retired_sessions", ["expires_at"])


def downgrade() -> None:
    op.drop_table("retired_sessions")
    op.execute("DELETE FROM active_sessions WHERE provider = 'nimble'")
    op.drop_column("active_sessions", "callback_key")
    op.drop_column("active_sessions", "native_session_id")
    op.drop_column("active_sessions", "provider")
    op.create_foreign_key(
        "active_sessions_token_id_fkey", "active_sessions", "tokens", ["token_id"], ["id"], ondelete="CASCADE"
    )
