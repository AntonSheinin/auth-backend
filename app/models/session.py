"""Active session model for tracking concurrent streams."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from app.db import Base


class ActiveSession(Base):
    """Active sessions table - tracks currently active streaming sessions."""

    __tablename__ = "active_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    # Preserve the token identity for playback that survives token deletion.
    token_id: Mapped[int] = mapped_column(Integer, nullable=False)
    user_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    stream_name: Mapped[str] = mapped_column(String(255), nullable=False)
    client_ip: Mapped[str] = mapped_column(String(45), nullable=False)
    protocol: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    last_checked_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(12), server_default="flussonic", nullable=False)
    native_session_id: Mapped[str | None] = mapped_column(String(255))
    callback_key: Mapped[str | None] = mapped_column(String(64))

    def __repr__(self) -> str:
        """String representation of ActiveSession."""
        session_preview = self.session_id[:10] if len(self.session_id) >= 10 else self.session_id
        return (
            f"<ActiveSession(id={self.id}, session_id={session_preview}..., "
            f"user_id={self.user_id}, stream={self.stream_name})>"
        )


class PlaybackOrder(Base):
    """Latest approved playback attempt for a token and viewer IP."""

    __tablename__ = "playback_orders"

    token_id: Mapped[int] = mapped_column(ForeignKey("tokens.id", ondelete="CASCADE"), primary_key=True)
    client_ip: Mapped[str] = mapped_column(String(45), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    callback_key: Mapped[str] = mapped_column(String(64), nullable=False)
