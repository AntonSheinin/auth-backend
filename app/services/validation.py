"""Authorize playback and admit it to the shared per-user session pool."""

import hmac
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.enums import AccessResult, TokenStatus
from app.exceptions import DatabaseError
from app.models.session import ActiveSession, PlaybackOrder
from app.models.token import Token
from app.services.access_log_service import AccessLogService
from app.services.session_service import SessionService
from app.services.token_service import TokenService
from app.utils.session_id import generate_session_id

logger = logging.getLogger(__name__)


def verify_playback_attempt(value: str, token: str, stream_name: str, secret: str) -> int:
    sequence_text, separator, signature = value.partition(".")
    if not separator or not re.fullmatch(r"[1-9][0-9]{0,18}", sequence_text):
        raise ValueError("Invalid playback sequence")
    sequence = int(sequence_text)
    if sequence > 2**63 - 1 or not re.fullmatch(r"[0-9a-f]{64}", signature):
        raise ValueError("Invalid playback attempt")
    payload = json.dumps([sequence, token, stream_name], ensure_ascii=False, separators=(",", ":")).encode()
    expected = hmac.digest(secret.encode(), payload, "sha256").hex()
    if not hmac.compare_digest(expected, signature):
        raise ValueError("Invalid playback signature")
    return sequence


@dataclass(frozen=True)
class PlaybackRequest:
    stream_name: str
    client_ip: str
    token: str
    protocol: str
    provider: str = "flussonic"
    native_session_id: str | None = None
    is_update: bool = False
    sequence: int | None = None

    @property
    def legacy_key(self) -> str:
        return generate_session_id(self.stream_name, self.client_ip, self.token)

    @property
    def callback_key(self) -> str:
        if self.native_session_id is None and self.sequence is None and self.provider == "flussonic":
            return self.legacy_key
        fields = [self.provider, self.native_session_id, self.sequence, self.legacy_key]
        return sha256(json.dumps(fields).encode()).hexdigest()


@dataclass(frozen=True)
class AuthorizationDecision:
    allowed: bool
    reason: str
    user_id: str | None = None
    max_sessions: int | None = None


class ValidationService:
    @staticmethod
    async def validate_authorization(
        db: AsyncSession, playback: PlaybackRequest, settings: Settings
    ) -> AuthorizationDecision:
        try:
            decision = await ValidationService._authorize(db, playback, settings)
            if settings.nimble_management_url and decision.reason == "max_sessions_reached" and decision.user_id:
                # Release the user's lock before querying the streaming server.
                await db.commit()
                await SessionService.reconcile_nimble(db, settings, decision.user_id)
                decision = await ValidationService._authorize(db, playback, settings)

            await AccessLogService.log_access(
                db, playback.token, decision.user_id, playback.stream_name, playback.client_ip,
                playback.protocol, AccessResult.ALLOWED if decision.allowed else AccessResult.DENIED,
                decision.reason, settings,
            )
            await db.commit()
            native_ref = playback.native_session_id
            if playback.provider == "flussonic" and native_ref:
                native_ref = sha256(native_ref.encode()).hexdigest()[:12]
            logger.debug(
                "playback.decision provider=%s user=%r channel=%r ip=%r protocol=%r native_ref=%s "
                "callback=%s sequence=%s update=%s allowed=%s reason=%s limit=%s",
                playback.provider, decision.user_id, playback.stream_name, playback.client_ip,
                playback.protocol, native_ref, playback.callback_key[:12], playback.sequence,
                playback.is_update, decision.allowed, decision.reason, decision.max_sessions,
            )
            return decision
        except (DatabaseError, SQLAlchemyError) as exc:
            await db.rollback()
            raise DatabaseError("validate_authorization", exc) from exc

    @staticmethod
    async def _authorize(
        db: AsyncSession, playback: PlaybackRequest, settings: Settings
    ) -> AuthorizationDecision:
        owner = await db.scalar(select(Token.user_id).where(Token.token == playback.token))
        if owner is None:
            return AuthorizationDecision(False, "token_not_found")
        await SessionService.lock_user(db, owner)
        token = await TokenService.get_by_token(db, playback.token)
        if token is None or token.user_id != owner:
            return AuthorizationDecision(False, "token_not_found")

        now = datetime.now()
        if token.status != TokenStatus.ACTIVE.value:
            reason = {
                TokenStatus.SUSPENDED.value: "token_suspended",
                TokenStatus.EXPIRED.value: "token_expired",
            }.get(token.status, "token_invalid_status")
            return AuthorizationDecision(False, reason, owner)
        if token.valid_from > now:
            return AuthorizationDecision(False, "token_not_yet_valid", owner)
        if token.valid_until is not None and token.valid_until < now:
            await TokenService.update_token(db, token.id, status=TokenStatus.EXPIRED)
            return AuthorizationDecision(False, "token_expired", owner)
        if (allowed_ips := token.get_allowed_ips()) and playback.client_ip not in allowed_ips:
            return AuthorizationDecision(False, "ip_not_allowed", owner)
        if (allowed_streams := token.get_allowed_streams()) and playback.stream_name not in allowed_streams:
            return AuthorizationDecision(False, "stream_not_allowed", owner)

        limit = await db.scalar(select(func.min(Token.max_sessions)).where(
            Token.user_id == owner,
            Token.status == TokenStatus.ACTIVE.value,
            Token.valid_from <= now,
            (Token.valid_until.is_(None)) | (Token.valid_until >= now),
        ))
        max_sessions = limit if limit is not None else token.max_sessions

        callback_key = playback.callback_key
        active = await SessionService.get_active_sessions_by_user(db, owner, for_update=True)
        viewer = (token.id, playback.client_ip)
        same_viewer = [session for session in active if (session.token_id, session.client_ip) == viewer]
        current = next((
            session for session in same_viewer
            if session.callback_key == callback_key or (
                playback.provider == "flussonic" and session.callback_key is None
                and session.session_id == playback.legacy_key and playback.sequence is None
            )
        ), None)
        order = await db.get(PlaybackOrder, viewer, populate_existing=True) if (
            settings.mixed_playback_enabled or playback.sequence is not None
        ) else None
        if playback.sequence is None and settings.mixed_playback_enabled:
            if current is None or order is not None or not playback.is_update:
                return AuthorizationDecision(False, "missing_playback_attempt", owner, max_sessions)
        if playback.sequence is not None:
            if order is not None and playback.sequence <= order.sequence:
                if (
                    playback.sequence < order.sequence or order.callback_key != callback_key
                    or (playback.provider == "nimble" and current is None)
                ):
                    logger.debug("playback.stale_order user=%r incoming=%s latest=%s", owner, playback.sequence, order.sequence)
                    return AuthorizationDecision(False, "stale_session", owner, max_sessions)
            elif playback.is_update:
                return AuthorizationDecision(False, "stale_session", owner, max_sessions)

        expires_at = now + timedelta(seconds=settings.auth_duration) if playback.provider == "flussonic" else None
        if current is not None:
            current.callback_key = callback_key
            current.native_session_id = playback.native_session_id
            current.last_checked_at = now
            current.expires_at = expires_at
            return AuthorizationDecision(True, "session_recheck", owner, max_sessions)

        previous = [session for session in same_viewer if (
            session.stream_name != playback.stream_name or (
                playback.native_session_id is not None and session.provider == playback.provider
                and session.native_session_id == playback.native_session_id
            )
        )]
        if playback.is_update and previous:
            return AuthorizationDecision(False, "stale_session", owner, max_sessions)
        if playback.sequence is None and any(session.provider == "nimble" for session in previous):
            return AuthorizationDecision(False, "missing_playback_attempt", owner, max_sessions)

        other_viewers = {(session.token_id, session.client_ip) for session in active} - {viewer}
        if not same_viewer and len(other_viewers) >= max_sessions:
            return AuthorizationDecision(False, "max_sessions_reached", owner, max_sessions)

        for session in previous:
            logger.debug(
                "playback.handoff_pending user=%r from_provider=%s from_channel=%r from_callback=%s "
                "to_provider=%s to_channel=%r to_callback=%s sequence=%s",
                owner, session.provider, session.stream_name, (session.callback_key or session.session_id)[:12],
                playback.provider, playback.stream_name, callback_key[:12], playback.sequence,
            )
            await db.delete(session)
        # A Flussonic refresh can land after expiry and before the cleanup job.
        expired = await SessionService.get_by_session_id(db, callback_key)
        if expired is not None:
            await db.delete(expired)
        if previous or expired is not None:
            await db.flush()

        if playback.sequence is not None:
            if order is None:
                db.add(PlaybackOrder(token_id=token.id, client_ip=playback.client_ip,
                                     sequence=playback.sequence, callback_key=callback_key))
            else:
                order.sequence = playback.sequence
                order.callback_key = callback_key

        db.add(ActiveSession(
            session_id=callback_key, callback_key=callback_key, provider=playback.provider,
            native_session_id=playback.native_session_id, token_id=token.id, user_id=owner,
            stream_name=playback.stream_name, client_ip=playback.client_ip,
            protocol=playback.protocol, started_at=now, last_checked_at=now, expires_at=expires_at,
        ))
        return AuthorizationDecision(True, "new_session", owner, max_sessions)
