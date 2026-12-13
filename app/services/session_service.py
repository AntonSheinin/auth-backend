"""Shared persistence and lifecycle operations for playback sessions."""

import logging
from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import BigInteger, delete, func, literal, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.exceptions import DatabaseError, SessionNotFoundError
from app.models.session import ActiveSession
from app.services.nimble import NimbleUnavailable, active_session_ids, disconnect_session

logger = logging.getLogger(__name__)


class SessionService:
    @staticmethod
    async def lock_user(db: AsyncSession, user_id: str) -> None:
        digest = sha256(f"playback:{user_id}".encode()).digest()
        lock_id = int.from_bytes(digest[:8], signed=True)
        await db.execute(select(func.pg_advisory_xact_lock(literal(lock_id, BigInteger))))

    @staticmethod
    async def get_by_session_id(db: AsyncSession, session_id: str) -> ActiveSession | None:
        result = await db.execute(
            select(ActiveSession).where(ActiveSession.session_id == session_id)
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def get_active_sessions_by_user(
        db: AsyncSession, user_id: str, *, for_update: bool = False
    ) -> list[ActiveSession]:
        try:
            query = select(ActiveSession).where(
                ActiveSession.user_id == user_id,
                (ActiveSession.expires_at.is_(None)) | (ActiveSession.expires_at > datetime.now()),
            ).execution_options(populate_existing=True)
            if for_update:
                query = query.with_for_update()
            result = await db.scalars(query)
            return list(result)
        except SQLAlchemyError as exc:
            raise DatabaseError("get_active_sessions_by_user", exc) from exc

    @staticmethod
    async def delete_session(db: AsyncSession, session_id: str, settings: Settings) -> None:
        session = await SessionService.get_by_session_id(db, session_id)
        if session is None:
            raise SessionNotFoundError(session_id)
        row_id, user_id = session.id, session.user_id
        provider, native_id, approved_at = session.provider, session.native_session_id, session.last_checked_at

        if provider == "nimble" and native_id:
            await db.commit()
            try:
                if datetime.now() < approved_at + timedelta(seconds=settings.nimble_startup_grace):
                    if native_id not in await active_session_ids(settings):
                        raise NimbleUnavailable
                await disconnect_session(settings, native_id)
            except NimbleUnavailable:
                logger.warning("nimble.disconnect_unconfirmed user=%r native_ref=%s callback=%s",
                               user_id, native_id, session_id[:12])
                raise

        await SessionService.lock_user(db, user_id)
        current = await SessionService.get_by_session_id(db, session_id)
        if current is not None and current.id == row_id and current.native_session_id == native_id:
            if provider == "nimble" and current.last_checked_at != approved_at:
                logger.debug("nimble.disconnect_superseded user=%r native_ref=%s callback=%s",
                             user_id, native_id, session_id[:12])
                raise NimbleUnavailable
            await db.delete(current)
            logger.debug("playback.session_deleted provider=%s user=%r callback=%s", provider, user_id, session_id[:12])

    @staticmethod
    async def reconcile_nimble(db: AsyncSession, settings: Settings, user_id: str | None = None) -> int:
        if not settings.nimble_management_url:
            return 0

        cutoff = datetime.now() - timedelta(seconds=settings.nimble_startup_grace)
        query = select(
            ActiveSession.id, ActiveSession.user_id, ActiveSession.session_id,
            ActiveSession.native_session_id, ActiveSession.last_checked_at,
        ).where(
            ActiveSession.provider == "nimble",
            ActiveSession.native_session_id.is_not(None),
        ).order_by(ActiveSession.user_id)
        if user_id is not None:
            query = query.where(ActiveSession.user_id == user_id)
        snapshot = (await db.execute(query)).all()
        await db.commit()
        candidates = [row for row in snapshot if row.last_checked_at <= cutoff]
        logger.debug("nimble.reconciliation_started user=%r candidates=%d in_startup_grace=%d grace_seconds=%d",
                     user_id, len(candidates), len(snapshot) - len(candidates), settings.nimble_startup_grace)
        if not candidates:
            return 0

        try:
            active_ids = await active_session_ids(settings)
        except NimbleUnavailable:
            logger.warning("nimble.reconciliation_unconfirmed user=%r candidates=%d", user_id, len(candidates))
            return 0

        removed = 0
        for row_id, owner, session_id, native_id, approved_at in candidates:
            if native_id in active_ids:
                logger.debug("nimble.reconciliation_kept user=%r native_ref=%s callback=%s reason=active",
                             owner, native_id, session_id[:12])
                continue
            await SessionService.lock_user(db, owner)
            current = await SessionService.get_by_session_id(db, session_id)
            unchanged = (
                current is not None and current.id == row_id and current.native_session_id == native_id
                and current.last_checked_at == approved_at
            )
            if unchanged:
                await db.delete(current)
            await db.commit()
            if unchanged:
                removed += 1
                logger.debug("nimble.reconciliation_reclaimed user=%r native_ref=%s callback=%s",
                             owner, native_id, session_id[:12])
            else:
                logger.debug("nimble.reconciliation_kept user=%r native_ref=%s callback=%s reason=changed_since_lookup",
                             owner, native_id, session_id[:12])
        return removed

    @staticmethod
    async def cleanup_expired_sessions(db: AsyncSession, settings: Settings) -> int:
        try:
            now = datetime.now()
            result = await db.execute(delete(ActiveSession).where(
                ActiveSession.provider == "flussonic", ActiveSession.expires_at <= now
            ))
            await db.commit()
            return (result.rowcount or 0) + await SessionService.reconcile_nimble(db, settings)
        except SQLAlchemyError as exc:
            await db.rollback()
            raise DatabaseError("cleanup_expired_sessions", exc) from exc

    @staticmethod
    async def list_sessions(
        db: AsyncSession, user_id: str | None = None, skip: int = 0, limit: int = 100
    ) -> list[ActiveSession]:
        try:
            query = select(ActiveSession)
            if user_id:
                query = query.where(ActiveSession.user_id == user_id)
            query = query.order_by(ActiveSession.started_at.desc()).offset(skip).limit(limit)
            return list(await db.scalars(query))
        except SQLAlchemyError as exc:
            raise DatabaseError("list_sessions", exc) from exc
