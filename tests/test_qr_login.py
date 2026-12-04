import asyncio
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import telegram_mcp.runtime as runtime
from telegram_mcp import login
from telegram_mcp.tools import login as tools


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_SESSION_DIR", str(tmp_path / "sessions"))
    monkeypatch.setattr(runtime, "clients", {})
    monkeypatch.setattr(tools, "clients", runtime.clients)
    login._pending.clear()
    yield
    login._pending.clear()


class _Session:
    def save(self):
        return "SECRET-SESSION"


class _QR:
    url = "tg://login?token=abc"

    def __init__(self, wait_result=None, wait_exc=None):
        self.expires = datetime.now(timezone.utc) + timedelta(seconds=60)
        self._result, self._exc, self.recreated = wait_result, wait_exc, 0

    async def wait(self):
        if self._exc:
            raise self._exc
        return self._result

    async def recreate(self):
        self.recreated += 1


class _Client:
    session = _Session()

    def __init__(self):
        self.disconnected = False
        self.password = None

    async def disconnect(self):
        self.disconnected = True

    async def get_dialogs(self, limit=None):
        return []

    async def get_me(self):
        return SimpleNamespace(first_name="Ann", last_name="", phone="1")

    async def sign_in(self, password=None):
        if password != "pw":
            from telethon import errors

            raise errors.PasswordHashInvalidError(None)


def test_session_roundtrip_is_private(tmp_path):
    path = login.save_session("work", "abc")
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert login.stored_sessions() == {"work": "abc"}


def test_render_qr_png_is_a_png():
    assert login.render_qr_png("tg://login?token=x")[:8] == b"\x89PNG\r\n\x1a\n"


def test_discover_accounts_loads_saved_session_as_optional(monkeypatch):
    for k in list(os.environ):
        if k.startswith("TELEGRAM_SESSION_"):
            if k != "TELEGRAM_SESSION_DIR":
                monkeypatch.delenv(k, raising=False)
    login.save_session("ann", "saved")
    monkeypatch.setattr(runtime, "OPTIONAL_ACCOUNTS", set())
    monkeypatch.setattr(runtime, "TelegramClient", lambda *a, **k: SimpleNamespace(args=a))
    monkeypatch.setattr(runtime, "StringSession", lambda v: f"S:{v}")
    accounts = runtime._discover_accounts()
    assert list(accounts) == ["ann"] and accounts["ann"].args[0] == "S:saved"
    assert "ann" in runtime.OPTIONAL_ACCOUNTS


def test_no_accounts_allowed_only_with_qr_login(monkeypatch):
    for k in list(os.environ):
        if k.startswith("TELEGRAM_SESSION_") and k != "TELEGRAM_SESSION_DIR":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("TELEGRAM_QR_LOGIN", raising=False)
    with pytest.raises(SystemExit):
        runtime._discover_accounts()
    monkeypatch.setenv("TELEGRAM_QR_LOGIN", "1")
    assert runtime._discover_accounts() == {}


def test_get_client_without_accounts_points_at_login(monkeypatch):
    with pytest.raises(ValueError, match="login_qr_start"):
        runtime.get_client()


@pytest.mark.asyncio
async def test_status_finishes_login_and_registers_account():
    c = _Client()
    p = login.PendingLogin(
        "ann", c, _QR(wait_result=SimpleNamespace(first_name="Ann", last_name=""))
    )
    p.start_waiting()
    login.remember(p)
    await asyncio.sleep(0)
    out = await tools.login_qr_status("ann")
    assert "Logged in as Ann" in out and "SECRET" not in out
    assert tools.clients["ann"] is c
    assert login.stored_sessions() == {"ann": "SECRET-SESSION"}
    assert login.pending("ann") is None


@pytest.mark.asyncio
async def test_password_flow():
    from telethon import errors

    c = _Client()
    p = login.PendingLogin("ann", c, _QR(wait_exc=errors.SessionPasswordNeededError(None)))
    p.start_waiting()
    login.remember(p)
    await asyncio.sleep(0)
    assert "login_qr_password" in await tools.login_qr_status("ann")
    assert "Wrong password" in await tools.login_qr_password("bad", "ann")
    assert "Logged in as" in await tools.login_qr_password("pw", "ann")
    assert "ann" in tools.clients


@pytest.mark.asyncio
async def test_expired_qr_is_replaced_with_fresh_image():
    from telethon import errors  # noqa: F401

    qr = _QR(wait_exc=asyncio.TimeoutError())
    p = login.PendingLogin("ann", _Client(), qr)
    p.start_waiting()
    login.remember(p)
    await asyncio.sleep(0)
    out = await tools.login_qr_status("ann")
    assert isinstance(out, list) and qr.recreated == 1


@pytest.mark.asyncio
async def test_bad_label_rejected():
    out = await tools.login_qr_start("../x")
    assert "Account label" in out or "VALIDATION" in out or "error" in out.lower()


def test_qr_mode_ignores_unlogged_preset_session_name(monkeypatch):
    """The Docker image presets TELEGRAM_SESSION_NAME; in QR mode it must not block startup."""
    for k in list(os.environ):
        if k.startswith("TELEGRAM_SESSION_") and k != "TELEGRAM_SESSION_DIR":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TELEGRAM_QR_LOGIN", "1")
    monkeypatch.setenv("TELEGRAM_SESSION_NAME", "telegram_mcp_session")
    monkeypatch.setattr(runtime, "OPTIONAL_ACCOUNTS", set())
    monkeypatch.setattr(
        runtime, "_build_client", lambda session, label: SimpleNamespace(s=session)
    )
    accounts = runtime._discover_accounts()
    assert "default" in runtime.OPTIONAL_ACCOUNTS
    login.save_session("default", "saved")
    monkeypatch.setattr(runtime, "StringSession", lambda v: f"S:{v}")
    accounts = runtime._discover_accounts()
    assert accounts["default"].s == "S:saved"
