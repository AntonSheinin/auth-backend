"""Run against a disposable PostgreSQL database migrated to Alembic head."""

import asyncio
import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings
from app.db import get_db
from app.main import app
from app.models.session import ActiveSession
from app.routes import get_settings_dependency
from app.services.nimble import NimbleUnavailable, _request


@unittest.skipUnless(os.getenv("AUTH_NIMBLE_TEST_DATABASE"), "Requires a disposable PostgreSQL database")
class SharedPlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user = uuid4().hex
        self.token = f"token-{self.user}"
        self.settings = Settings(
            nimble_management_url="http://nimble.example:8082",
            nimble_callback_ip="127.0.0.1",
            flussonic_callback_ip="127.0.0.1",
        )
        dsn = os.environ["AUTH_NIMBLE_TEST_DATABASE"].replace("postgresql://", "postgresql+asyncpg://", 1)
        self.engine = create_async_engine(dsn)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False, autoflush=False)

        async def test_db():
            async with self.session_factory() as db:
                yield db

        app.dependency_overrides[get_db] = test_db
        app.dependency_overrides[get_settings_dependency] = lambda: self.settings
        self.client = AsyncClient(transport=ASGITransport(app=app), base_url="http://backend")
        await self.create_token(self.token, 1)

    async def asyncTearDown(self):
        await self.client.aclose()
        app.dependency_overrides.clear()
        await self.engine.dispose()

    async def create_token(self, token, max_sessions):
        response = await self.client.post("/api/tokens", json={
            "token": token, "user_id": self.user, "max_sessions": max_sessions,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["id"]

    async def flussonic(self, stream, native_session, request_type="new_session", ip="192.0.2.1", token=None):
        token = token or self.token
        return await self.client.get("/auth", params={
            "name": stream, "ip": ip, "token": token, "proto": "hls",
            "session_id": native_session, "request_type": request_type,
        })

    async def nimble(self, stream, native_session, ip="192.0.2.1", token=None):
        token = token or self.token
        response = await self.client.post("/auth/nimble", json={
            "url": f"/live/{stream}/playlist.m3u8?token={token}",
            "ip": ip, "session_id": native_session, "session_type": "HLS",
        })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["return_code"]

    async def sessions(self):
        response = await self.client.get(f"/api/sessions/user/{self.user}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def age_nimble_session(self):
        async with self.session_factory() as db:
            old = datetime.now() - timedelta(minutes=10)
            await db.execute(update(ActiveSession).where(
                ActiveSession.user_id == self.user, ActiveSession.provider == "nimble",
            ).values(started_at=old, last_checked_at=old))
            await db.commit()

    async def test_switch_both_directions_and_deny_old_callbacks(self):
        first = await self.flussonic("news", "first")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers["x-max-sessions"], "1")
        self.assertEqual(await self.nimble("sports", 101), 200)
        self.assertEqual((await self.flussonic("news", "first", "update_session")).status_code, 403)
        self.assertEqual((await self.flussonic("news", "first")).status_code, 200)
        self.assertEqual(await self.nimble("sports", 102), 200)
        self.assertEqual([row["provider"] for row in await self.sessions()], ["nimble"])

    async def test_first_admission_is_serialized_across_servers(self):
        flussonic, nimble = await asyncio.gather(
            self.flussonic("news", "first"), self.nimble("sports", 201, ip="192.0.2.2"),
        )
        self.assertCountEqual([flussonic.status_code, nimble], [200, 403])
        self.assertEqual(len(await self.sessions()), 1)

    async def test_startup_grace_cleanup_outage_and_reclaim(self):
        self.assertEqual(await self.nimble("sports", 301), 200)
        with patch("app.services.session_service.active_session_ids", new_callable=AsyncMock) as live:
            live.return_value = set()
            self.assertEqual((await self.flussonic("news", "other", ip="192.0.2.2")).status_code, 403)
            live.assert_not_awaited()

            await self.age_nimble_session()
            live.return_value = {"301"}
            self.assertEqual((await self.client.post("/api/sessions/cleanup")).status_code, 200)
            self.assertEqual((await self.flussonic("news", "other", ip="192.0.2.2")).status_code, 403)

            live.side_effect = NimbleUnavailable
            self.assertEqual((await self.flussonic("news", "other", ip="192.0.2.2")).status_code, 403)

            live.side_effect = None
            live.return_value = set()
            self.assertEqual((await self.flussonic("news", "other", ip="192.0.2.2")).status_code, 200)
            self.assertEqual([row["provider"] for row in await self.sessions()], ["flussonic"])

    async def test_deleting_token_keeps_playback_counted_and_disconnect_can_retry(self):
        token = f"another-{self.user}"
        token_id = await self.create_token(token, 5)
        self.assertEqual(await self.nimble("sports", 401, token=token), 200)
        self.assertEqual((await self.client.delete(f"/api/tokens/{token_id}")).status_code, 204)
        self.assertEqual(await self.nimble("sports", 402, token=token), 403)
        self.assertEqual((await self.flussonic("news", "other", ip="192.0.2.2")).status_code, 403)
        session_id = (await self.sessions())[0]["session_id"]
        await self.age_nimble_session()

        with patch("app.services.session_service.disconnect_session", new_callable=AsyncMock) as disconnect:
            disconnect.side_effect = NimbleUnavailable
            self.assertEqual((await self.client.delete(f"/api/sessions/{session_id}")).status_code, 502)
            self.assertEqual(len(await self.sessions()), 1)

            disconnect.side_effect = None
            self.assertEqual((await self.client.delete(f"/api/sessions/{session_id}")).status_code, 204)
            self.assertEqual(await self.sessions(), [])

    async def test_uses_same_user_limit_for_admission_and_header(self):
        token = f"higher-{self.user}"
        await self.create_token(token, 5)
        first = await self.flussonic("news", "first", token=token)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers["x-max-sessions"], "1")
        self.assertEqual(await self.nimble("sports", 501, token=token, ip="192.0.2.2"), 403)

    async def test_bad_nimble_urls_have_sanitized_denials(self):
        for url in (
            f"/live/news/playlist.m3u8?token={self.token}&token=second",
            f"/live/%2Fnews/playlist.m3u8?token={self.token}",
            "/live/news/playlist.m3u8",
        ):
            response = await self.client.post("/auth/nimble", json={
                "url": url, "ip": "192.0.2.1", "session_id": 601, "session_type": "HLS",
            })
            self.assertEqual(response.json(), {"return_code": 403})

    async def test_legacy_flussonic_can_switch_back_without_session_fields(self):
        for stream in ("news", "sports", "news"):
            response = await self.client.get("/auth", params={
                "name": stream, "ip": "192.0.2.1", "token": self.token,
            })
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual([row["stream_name"] for row in await self.sessions()], ["news"])

    async def test_flussonic_only_can_switch_back_with_reused_native_id(self):
        for stream in ("news", "sports", "news"):
            self.assertEqual((await self.flussonic(stream, f"stable-{stream}")).status_code, 200)

    async def test_same_token_ip_and_channel_share_capacity_across_servers(self):
        before = (await self.client.get("/stats")).json()["active_sessions"]
        self.assertEqual((await self.flussonic("news", "first")).status_code, 200)
        self.assertEqual(await self.nimble("news", 701), 200)
        self.assertEqual(len(await self.sessions()), 2)
        after = (await self.client.get("/stats")).json()["active_sessions"]
        self.assertEqual(after, before + 1)
        self.assertEqual(await self.nimble("sports", 702), 200)
        self.assertEqual([row["stream_name"] for row in await self.sessions()], ["sports"])

    async def test_cleanup_keeps_session_reapproved_during_lookup(self):
        self.assertEqual(await self.nimble("sports", 1001), 200)
        await self.age_nimble_session()
        lookup_started = asyncio.Event()
        finish_lookup = asyncio.Event()

        async def get_missing_sessions(settings):
            lookup_started.set()
            await finish_lookup.wait()
            return set()

        with patch("app.services.session_service.active_session_ids", side_effect=get_missing_sessions):
            with self.assertLogs("app.services.session_service", "DEBUG") as captured:
                cleanup = asyncio.create_task(self.client.post("/api/sessions/cleanup"))
                await asyncio.wait_for(lookup_started.wait(), 5)
                self.assertEqual(await self.nimble("sports", 1001), 200)
                finish_lookup.set()
                self.assertEqual((await cleanup).status_code, 200)
        self.assertIn("reason=changed_since_lookup", "\n".join(captured.output))
        self.assertEqual([row["provider"] for row in await self.sessions()], ["nimble"])

    async def test_both_callbacks_require_the_exact_peer_ip(self):
        async with AsyncClient(transport=ASGITransport(app=app, client=("192.0.2.99", 1000)),
                               base_url="http://backend") as client:
            flussonic = await client.get("/auth", params={"name": "news", "ip": "192.0.2.1", "token": self.token})
            nimble = await client.post("/auth/nimble", json={})
        self.assertEqual(flussonic.status_code, 403)
        self.assertEqual(nimble.status_code, 403)
        self.assertEqual(await self.sessions(), [])

    async def test_provider_callback_ips_can_be_distinct(self):
        self.settings.nimble_callback_ip = "192.0.2.99"
        denied = await self.client.post("/auth/nimble", json={})
        self.assertEqual(denied.status_code, 403)
        self.assertEqual((await self.flussonic("news", "first")).status_code, 200)

        async with AsyncClient(transport=ASGITransport(app=app, client=("192.0.2.99", 1000)),
                               base_url="http://backend") as client:
            allowed = await client.post("/auth/nimble", json={
                "url": f"/live/sports/playlist.m3u8?token={self.token}",
                "ip": "192.0.2.1", "session_id": 902, "session_type": "HLS",
            })
            self.assertEqual(allowed.json(), {"return_code": 200})
            denied = await client.get("/auth", params={"name": "news", "ip": "192.0.2.1", "token": self.token})
            self.assertEqual(denied.status_code, 403)

    async def test_debug_events_correlate_handoffs_without_credentials(self):
        with self.assertLogs("app.services.validation", "DEBUG") as captured:
            self.assertEqual((await self.flussonic("news", "first")).status_code, 200)
            self.assertEqual(await self.nimble("sports", 1201), 200)
            self.assertEqual((await self.flussonic("news", "first", "update_session")).status_code, 403)
        logs = "\n".join(captured.output)
        self.assertIn("playback.handoff", logs)
        self.assertIn("native_ref=1201", logs)
        self.assertIn("reason=stale_session", logs)
        self.assertNotIn(self.token, logs)
        self.assertNotIn("playlist.m3u8", logs)


class PlaybackSettingsTests(unittest.TestCase):
    def test_requires_both_ips_and_management_url(self):
        settings = Settings(nimble_management_url=None, nimble_callback_ip="", flussonic_callback_ip="")
        with self.assertRaisesRegex(RuntimeError, r"NIMBLE_MANAGEMENT_URL, NIMBLE_CALLBACK_IP, FLUSSONIC_CALLBACK_IP"):
            settings.require_playback_settings()

    def test_accepts_exact_shared_ip_and_rejects_network(self):
        Settings(nimble_management_url="http://127.0.0.1:8082", nimble_callback_ip="127.0.0.1",
                 flussonic_callback_ip="127.0.0.1").require_playback_settings()
        with self.assertRaises(ValidationError):
            Settings(nimble_callback_ip="127.0.0.0/24")

    def test_nimble_management_sends_the_raw_base64_signature(self):
        settings = Settings(nimble_management_url="http://nimble.example:8082",
                            nimble_management_token="test-management-token")
        with patch("app.services.nimble.secrets.randbelow", return_value=13), \
                patch("app.services.nimble.build_opener") as build_opener:
            open_request = build_opener.return_value.open
            open_request.return_value.__enter__.return_value.read.return_value = "[]"
            self.assertEqual(_request(settings, "/manage/sessions"), [])
            self.assertEqual(
                open_request.call_args.args[0].full_url,
                "http://nimble.example:8082/manage/sessions?salt=13&hash=/ScywvYf3FEaJWaL+3/Szg==",
            )
