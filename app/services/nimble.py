"""Nimble playback callback and native management API formats."""

import asyncio
import base64
import hashlib
import ipaddress
import json
import logging
import secrets
from http.client import HTTPException
from urllib.parse import parse_qs, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from pydantic import BaseModel, Field

from app.config import Settings

logger = logging.getLogger(__name__)


class NimbleCallback(BaseModel):
    url: str = Field(min_length=1, max_length=8192)
    ip: str = Field(min_length=1, max_length=45)
    session_id: int | str
    session_type: str

    def playback(self, include_app: bool) -> tuple[str, str, str, str | None]:
        """Read a live HLS callback using the configured channel naming convention."""
        ipaddress.ip_address(self.ip)
        if self.session_type.lower() != "hls":
            raise ValueError("Unsupported playback protocol")

        url = urlsplit(self.url)
        parts = [unquote(part, errors="strict") for part in url.path.split("/")]
        if url.scheme not in {"", "http", "https"} or url.fragment or len(parts) != 4 or parts[0]:
            raise ValueError("Unsupported playback URL")
        _, app, channel, manifest = parts
        if any(
            not part or part in {".", ".."} or any(char in part for char in "/\\\x00")
            for part in (app, channel, manifest)
        ) or not manifest.endswith(".m3u8"):
            raise ValueError("Unsupported playback URL")

        query = parse_qs(url.query, keep_blank_values=True, max_num_fields=32)
        token = single_query_value(query, "token")
        attempt = single_query_value(query, "playback_attempt")
        stream = f"{app}/{channel}" if include_app else channel
        if token is None or len(stream) > 255:
            raise ValueError("Missing token or invalid channel")
        return stream, token, native_id(self.session_id), attempt


def single_query_value(query: dict[str, list[str]], name: str) -> str | None:
    values = query.get(name)
    if values is None:
        return None
    if len(values) != 1 or not values[0].strip() or len(values[0]) > 255 or "\x00" in values[0]:
        raise ValueError("Invalid query field")
    return values[0].strip()


def native_id(value: object) -> str:
    """Normalize the numeric identifier documented for the native API."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("Invalid Nimble session ID")
    value = str(value)
    if not value.isascii() or not value.isdecimal() or len(value) > 20:
        raise ValueError("Invalid Nimble session ID")
    return str(int(value))


def trusted_callback(networks: str, peer: str | None) -> bool:
    if not peer:
        return False
    try:
        address = ipaddress.ip_address(peer)
        allowed_networks = [ipaddress.ip_network(item.strip()) for item in networks.split(",") if item.strip()]
        return any(address in network for network in allowed_networks)
    except ValueError:
        return False


class NimbleUnavailable(Exception):
    """The configured Nimble server did not confirm the API operation."""


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(settings: Settings, path: str, data: bytes | None = None) -> object:
    try:
        url = urlsplit(settings.nimble_management_url or "")
        if url.scheme not in {"http", "https"} or not url.hostname or url.query or url.fragment:
            raise ValueError("Invalid management URL")
        endpoint = url.geturl().rstrip("/") + path
        if settings.nimble_management_token:
            salt = str(secrets.randbelow(1_000_001))
            digest = hashlib.md5(f"{salt}/{settings.nimble_management_token}".encode(), usedforsecurity=False)
            endpoint += "?" + urlencode({"salt": salt, "hash": base64.b64encode(digest.digest())})
        request = Request(endpoint, data=data, headers={"Content-Type": "application/json"})
        with build_opener(ProxyHandler({}), RejectRedirects()).open(request, timeout=3) as response:
            logger.debug("nimble.management_response path=%s status=%s", path, response.status)
            return json.load(response)
    except (OSError, ValueError, HTTPException) as exc:
        logger.warning("nimble.management_failure path=%s error_type=%s", path, type(exc).__name__)
        raise NimbleUnavailable from exc


async def active_session_ids(settings: Settings) -> set[str]:
    response = await asyncio.to_thread(_request, settings, "/manage/sessions")
    if not isinstance(response, list):
        raise NimbleUnavailable
    try:
        ids = {native_id(entry["id"]) for entry in response}
    except (TypeError, KeyError, ValueError) as exc:
        raise NimbleUnavailable from exc
    logger.debug("nimble.native_sessions active_count=%d", len(ids))
    return ids


async def disconnect_session(settings: Settings, session_id: str) -> None:
    data = json.dumps([int(session_id)]).encode()
    response = await asyncio.to_thread(_request, settings, "/manage/sessions/delete", data)
    if not isinstance(response, dict) or response.get("status") != "Ok":
        raise NimbleUnavailable
