"""QR login over MCP: log a Telegram account in from a running server.

The generator script (``session_string_generator.py``) needs a terminal on the
machine that holds the session. This module lets the account owner log in
through MCP tools instead: the server shows a QR code, the owner scans it in
Telegram (Settings -> Devices -> Link Desktop Device), and the new session is
stored in ``TELEGRAM_SESSION_DIR`` and used at once. No phone code ever passes
through the model; only a two-step-verification password does, and only when
the account has one.

The session string itself is never returned by a tool or logged.
"""

import asyncio
import io
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from telethon import errors

SESSION_FILE_SUFFIX = ".session-string"
DEFAULT_SESSION_DIR = "data/sessions"


def session_dir() -> Path:
    """Directory holding one ``<label>.session-string`` file per logged-in account."""
    raw = os.getenv("TELEGRAM_SESSION_DIR")
    return Path(raw) if raw else Path(DEFAULT_SESSION_DIR)


def stored_sessions() -> dict[str, str]:
    """Label -> session string for every session saved by a QR login."""
    found: dict[str, str] = {}
    directory = session_dir()
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob(f"*{SESSION_FILE_SUFFIX}")):
        value = path.read_text(encoding="utf-8").strip()
        if value:
            found[path.name[: -len(SESSION_FILE_SUFFIX)]] = value
    return found


def save_session(label: str, session_string: str) -> Path:
    """Write the session atomically with owner-only permissions."""
    directory = session_dir()
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{label}{SESSION_FILE_SUFFIX}"
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(session_string)
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def render_qr_png(url: str) -> bytes:
    import qrcode

    image = qrcode.make(url, border=2, box_size=8)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class PendingLogin:
    """One in-progress QR login for one account label."""

    def __init__(self, label: str, client, qr):
        self.label = label
        self.client = client
        self.qr = qr
        # waiting | password_needed | done | failed
        self.state = "waiting"
        self.error: Optional[str] = None
        self.user = None
        self.task: Optional[asyncio.Task] = None

    @property
    def expired(self) -> bool:
        expires = self.qr.expires
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) >= expires

    async def _wait(self) -> None:
        # qr.wait() must be running while the code is scanned, so it lives in
        # a background task rather than inside the tool call.
        try:
            self.user = await self.qr.wait()
            self.state = "done"
        except asyncio.TimeoutError:
            self.state = "waiting"  # expired; login_qr_start issues a fresh code
        except errors.SessionPasswordNeededError:
            self.state = "password_needed"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - report, don't crash the server
            self.state = "failed"
            self.error = type(exc).__name__

    def start_waiting(self) -> None:
        self.state = "waiting"
        self.task = asyncio.create_task(self._wait())

    async def cancel(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        try:
            await self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass


_pending: dict[str, PendingLogin] = {}


def pending(label: str) -> Optional[PendingLogin]:
    return _pending.get(label)


def forget(label: str) -> None:
    _pending.pop(label, None)


def remember(login: PendingLogin) -> None:
    _pending[login.label] = login
