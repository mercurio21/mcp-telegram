"""QR login MCP tools: log a Telegram account in from the running server."""

import os
import re

from telethon import TelegramClient, errors
from telethon.sessions import StringSession

from telegram_mcp import login as _login
from telegram_mcp.runtime import *

_LABEL_RE = re.compile(r"^[a-z0-9_]{1,32}$")

_SCAN_HINT = (
    "Scan this QR code in Telegram on the phone of the account to log in: "
    "Settings -> Devices -> Link Desktop Device. The code is valid for about a minute. "
    "Then call login_qr_status. Never ask for or relay a login code: only the QR is used."
)


def _label(account: str) -> str:
    label = canonical_account_label(account or "default")
    if not _LABEL_RE.match(label):
        raise ValueError("Account label must be 1-32 characters of a-z, 0-9 and underscore.")
    return label


async def _finish(login: "_login.PendingLogin") -> str:
    """Store the new session, then serve it as a regular account."""
    session_string = login.client.session.save()
    _login.save_session(login.label, session_string)
    clients[login.label] = login.client
    _login.forget(login.label)
    try:
        await login.client.get_dialogs(limit=1)
    except Exception:  # noqa: BLE001 - cache warm-up only
        pass
    me = login.user or await login.client.get_me()
    name = sanitize_name(f"{me.first_name or ''} {me.last_name or ''}".strip() or "Unknown")
    return f"Logged in as {name} (account '{login.label}'). Use account='{login.label}' in tools."


@mcp.tool(annotations=ToolAnnotations(title="Start QR Login", destructiveHint=False))
async def login_qr_start(account: str = "default") -> list:
    """Start logging a Telegram account in by QR code and return the QR image.

    The owner scans it in Telegram (Settings -> Devices -> Link Desktop Device).
    Call login_qr_status afterwards. Calling this again for the same account
    replaces the previous QR with a fresh one. The session is saved on the server
    and the account becomes usable at once, with no restart.

    Args:
        account: Label for the new account (a-z, 0-9, underscore). Default: "default".
    """
    try:
        label = _label(account)
        if label in clients:
            return f"Account '{label}' is already logged in."
        old = _login.pending(label)
        if old is not None:
            await old.cancel()
            _login.forget(label)
        client = TelegramClient(StringSession(), TELEGRAM_API_ID, TELEGRAM_API_HASH)
        await client.connect()
        qr = await client.qr_login()
        pending = _login.PendingLogin(label, client, qr)
        pending.start_waiting()
        _login.remember(pending)
        return [_SCAN_HINT, Image(data=_login.render_qr_png(qr.url), format="png")]
    except Exception as e:
        return log_and_format_error("login_qr_start", e, account=account)


@mcp.tool(annotations=ToolAnnotations(title="QR Login Status", readOnlyHint=True))
async def login_qr_status(account: str = "default") -> list:
    """Check a QR login started with login_qr_start.

    Returns one of: logged in, waiting for the scan (a fresh QR is attached when the
    previous one expired), two-step password needed (call login_qr_password), or failed.

    Args:
        account: The label passed to login_qr_start.
    """
    try:
        label = _label(account)
        if label in clients and _login.pending(label) is None:
            return f"Account '{label}' is logged in."
        login = _login.pending(label)
        if login is None:
            return f"No login in progress for '{label}'. Call login_qr_start."
        # Let the background wait settle before reading its state.
        if login.task is not None and login.task.done():
            await login.task
        if login.state == "done":
            return await _finish(login)
        if login.state == "password_needed":
            return (
                "Scan accepted, but the account has two-step verification. "
                "Call login_qr_password with the account's password."
            )
        if login.state == "failed":
            await login.cancel()
            _login.forget(label)
            return f"Login failed ({login.error}). Call login_qr_start to try again."
        if login.task is None or login.task.done() or login.expired:
            await login.qr.recreate()
            login.start_waiting()
            return [
                "The previous QR expired; here is a fresh one. " + _SCAN_HINT,
                Image(data=_login.render_qr_png(login.qr.url), format="png"),
            ]
        return "Waiting for the QR code to be scanned."
    except Exception as e:
        return log_and_format_error("login_qr_status", e, account=account)


@mcp.tool(annotations=ToolAnnotations(title="QR Login Password", destructiveHint=False))
async def login_qr_password(password: str, account: str = "default") -> str:
    """Finish a QR login for an account with two-step verification.

    Only valid after login_qr_status reported that the password is needed.
    The password is used once and never stored or logged.

    Args:
        password: The account's two-step verification (cloud) password.
        account: The label passed to login_qr_start.
    """
    try:
        label = _label(account)
        login = _login.pending(label)
        if login is None or login.state != "password_needed":
            return f"Account '{label}' is not waiting for a password."
        try:
            await login.client.sign_in(password=password)
        except errors.PasswordHashInvalidError:
            return "Wrong password. Try login_qr_password again."
        login.user = await login.client.get_me()
        return await _finish(login)
    except Exception as e:
        return log_and_format_error("login_qr_password", e, account=account)


if os.getenv("TELEGRAM_SESSION_HEADER", "").strip():
    # The gateway holds the sessions; a session saved here would never be used.
    for _name in ("login_qr_start", "login_qr_status", "login_qr_password"):
        mcp.remove_tool(_name)

__all__ = ["login_qr_start", "login_qr_status", "login_qr_password"]
