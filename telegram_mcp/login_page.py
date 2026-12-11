"""Browser QR login that hands the session to the MCP gateway, not to the agent.

Enabled by TELEGRAM_LOGIN_ROUTER_URL (the gateway's public base URL, e.g.
https://llm.example.com). The gateway's connect page links the user to
``TELEGRAM_LOGIN_PATH?ticket=...&server_id=...``; this page shows a QR code that
refreshes itself, asks for the two-step password when the account has one, and
then posts the session straight to the gateway's BYOK form with the same ticket
(field ``TELEGRAM_SESSION_HEADER``). The session never reaches the browser.
"""

import base64
import hashlib
import json
import os
import time

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from telethon import TelegramClient, errors, functions
from telethon.sessions import StringSession

from telegram_mcp import login as _login
from telegram_mcp.runtime import TELEGRAM_API_HASH, TELEGRAM_API_ID, logger, mcp

ROUTER_URL = os.getenv("TELEGRAM_LOGIN_ROUTER_URL", "").rstrip("/")
LOGIN_PATH = os.getenv("TELEGRAM_LOGIN_PATH", "/telegram/login").rstrip("/")
FIELD = os.getenv("TELEGRAM_SESSION_HEADER", "X-Telegram-Session").strip()
MAX_PENDING = 20
TICKET_PREFIX = "llm_cticket_"

_started: dict[str, float] = {}  # login key -> start time


def _key(ticket: str) -> str:
    return "web_" + hashlib.sha256(ticket.encode()).hexdigest()[:24]


async def _drop(key: str) -> None:
    login = _login.pending(key)
    _login.forget(key)
    _started.pop(key, None)
    if login is not None:
        await login.cancel()


async def _expire_old() -> None:
    for key, started in list(_started.items()):
        if time.time() - started > 900:
            await _drop(key)


def _qr(login) -> str:
    return "data:image/png;base64," + base64.b64encode(_login.render_qr_png(login.qr.url)).decode()


async def _hand_over(key: str, ticket: str, server_id: str) -> dict:
    """Post the finished session to the gateway under the ticket's owner."""
    login = _login.pending(key)
    session = login.client.session.save()
    try:
        async with httpx.AsyncClient(timeout=20) as http:
            response = await http.post(
                f"{ROUTER_URL}/v1/mcp/oauth/authorize",
                data={"ticket": ticket, "server_id": server_id, f"field:{FIELD}": session},
            )
    except httpx.HTTPError as exc:
        logger.warning("Handing the session to the gateway failed: %s", type(exc).__name__)
        return {"state": "failed", "message": "The gateway is unreachable. Try again later."}
    finally:
        await _drop(key)  # this server keeps nothing; the gateway now holds the session
    if response.status_code != 200:
        return {
            "state": "failed",
            "message": "The connect link is invalid or expired. Ask the agent for a new one.",
        }
    return {
        "state": "done",
        "message": "Telegram is connected. You can close this page and return to the agent.",
    }


async def _hint(login) -> str:
    """The account's own password hint, shown in the field like Telegram apps do."""
    if not hasattr(login, "hint"):
        try:
            login.hint = (await login.client(functions.account.GetPasswordRequest())).hint or ""
        except Exception:  # noqa: BLE001 - the hint is cosmetic
            login.hint = ""
    return login.hint


async def _step(ticket: str, server_id: str, password: str = "") -> dict:
    if not ticket.startswith(TICKET_PREFIX) or not server_id:
        return {
            "state": "failed",
            "message": "This page must be opened from the gateway's connect link.",
        }
    await _expire_old()
    key = _key(ticket)
    login = _login.pending(key)
    if login is None:
        if len(_started) >= MAX_PENDING:
            return {
                "state": "failed",
                "message": "Too many logins in progress. Try again in a few minutes.",
            }
        client = TelegramClient(StringSession(), TELEGRAM_API_ID, TELEGRAM_API_HASH)
        await client.connect()
        login = _login.PendingLogin(key, client, await client.qr_login())
        login.start_waiting()
        _login.remember(login)
        _started[key] = time.time()
        return {"state": "waiting", "qr": _qr(login)}
    if login.task is not None and login.task.done():
        await login.task
    if login.state == "password_needed" and password:
        try:
            await login.client.sign_in(password=password)
        except errors.PasswordHashInvalidError:
            return {
                "state": "password_needed",
                "message": "Wrong password, try again.",
                "hint": await _hint(login),
            }
        login.state = "done"
    if login.state == "done":
        return await _hand_over(key, ticket, server_id)
    if login.state == "password_needed":
        return {"state": "password_needed", "hint": await _hint(login)}
    if login.state == "failed":
        await _drop(key)
        return {"state": "failed", "message": "Login failed. Reload the page to try again."}
    if login.task is None or login.task.done() or login.expired:
        await login.qr.recreate()
        login.start_waiting()
    return {"state": "waiting", "qr": _qr(login)}


_PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0"><title>Connect Telegram</title>
<style>body{font-family:-apple-system,Segoe UI,Roboto,sans-serif;background:#0f172a;min-height:100vh;display:flex;
align-items:center;justify-content:center;margin:0;padding:24px}.box{background:#fff;border-radius:20px;padding:32px;
max-width:380px;text-align:center}img{width:240px;height:240px}input{width:100%;padding:10px;margin:12px 0;
box-sizing:border-box}button{padding:10px 24px}</style></head><body><div class="box"><h2>Connect Telegram</h2>
<p id="msg">In Telegram on your phone open Settings &rarr; Devices &rarr; Link Desktop Device and scan this code.</p>
<img id="qr" alt="QR code"><form id="pw" hidden><input type="password" id="password" autocomplete="current-password"
placeholder="Two-step verification password"><button>Continue</button></form></div><script>
const p=__PARAMS__,msg=document.getElementById('msg'),qr=document.getElementById('qr'),pw=document.getElementById('pw');
let busy=false,over=false;
async function step(password){if(busy||over)return;busy=true;try{const r=await fetch(location.pathname+'/step',
{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...p,password:password||''})});
const s=await r.json();if(s.qr)qr.src=s.qr;if(s.state==='password_needed'){qr.hidden=true;pw.hidden=false;
if(s.hint)document.getElementById('password').placeholder=s.hint;
msg.textContent=s.message||'This account has two-step verification. Enter its password.';}
if(s.state==='done'||s.state==='failed'){over=true;qr.hidden=true;pw.hidden=true;msg.textContent=s.message;}}
finally{busy=false;}}
pw.onsubmit=e=>{e.preventDefault();step(document.getElementById('password').value);};
step();setInterval(()=>{if(pw.hidden)step();},3000);</script></body></html>"""


def _page(request: Request) -> HTMLResponse:
    params = {k: request.query_params.get(k, "") for k in ("ticket", "server_id")}
    # json.dumps + escaping "<" keeps the values inert inside the script tag.
    body = _PAGE.replace(
        "__PARAMS__", json.dumps(params, ensure_ascii=False).replace("<", "\\u003c")
    )
    return HTMLResponse(
        body, headers={"Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
    )


async def _step_route(request: Request) -> JSONResponse:
    data = await request.json()
    result = await _step(
        str(data.get("ticket", "")), str(data.get("server_id", "")), str(data.get("password", ""))
    )
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


if ROUTER_URL:
    mcp.custom_route(LOGIN_PATH, methods=["GET"])(_page)
    mcp.custom_route(LOGIN_PATH + "/step", methods=["POST"])(_step_route)

__all__: list = []
