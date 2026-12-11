"""Session-per-request mode: the caller (an MCP gateway) sends the session in a header.

Set TELEGRAM_SESSION_HEADER (e.g. ``X-Telegram-Session``). The server then keeps no
session of its own: a gateway that stores each user's session (BYOK) injects it on
every request, and the request is served by a client for that session. Clients are
cached by a hash of the session and disconnected after TELEGRAM_SESSION_IDLE_SECONDS
without use, so one account is not reconnected on every call.
"""

import asyncio
import hashlib
import logging
import os
import time

from telethon.sessions import StringSession

from telegram_mcp import runtime as _rt

logger = logging.getLogger("telegram_mcp")

_cache: dict[str, tuple] = {}  # sha256(session) -> (client, last used)
_locks: dict[str, asyncio.Lock] = {}

NO_SESSION = (
    "No Telegram account is connected for this caller. "
    "Connect Telegram through the MCP gateway (mcp_connect), then retry."
)
BAD_SESSION = (
    "The Telegram session for this caller is not authorized (revoked or invalid). "
    "Connect Telegram again through the MCP gateway (mcp_connect)."
)


def header_name() -> str:
    return os.getenv("TELEGRAM_SESSION_HEADER", "").strip()


def _idle_seconds() -> float:
    return float(os.getenv("TELEGRAM_SESSION_IDLE_SECONDS", "1800"))


async def _evict_idle(now: float) -> None:
    for key, (client, last) in list(_cache.items()):
        if now - last > _idle_seconds():
            _cache.pop(key, None)
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass


async def acquire(session: str):
    """Return a connected, authorized client for this session string, or an error text."""
    now = time.monotonic()
    await _evict_idle(now)
    key = hashlib.sha256(session.encode()).hexdigest()
    async with _locks.setdefault(key, asyncio.Lock()):
        cached = _cache.get(key)
        if cached is not None:
            _cache[key] = (cached[0], now)
            return cached[0]
        try:
            client = _rt._build_client(StringSession(session), "default")
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                return BAD_SESSION
        except Exception as exc:  # noqa: BLE001 - a bad header must not crash the server
            logger.warning("Session from header rejected: %s", type(exc).__name__)
            return BAD_SESSION
        _cache[key] = (client, now)
        return client


class SessionHeaderMiddleware:
    """Puts the client for the request's session header where get_client() finds it."""

    def __init__(self, app, header: str):
        self.app = app
        self.header = header.lower().encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        value = next((v.decode() for k, v in scope["headers"] if k == self.header), "").strip()
        # MCP handlers run in the session manager's task group, not this task, so the
        # client travels on the request (scope state), where get_client() reads it.
        scope.setdefault("state", {})["telegram_client"] = (
            await acquire(value) if value else NO_SESSION
        )
        await self.app(scope, receive, send)
