"""Session-in-header mode and the browser QR login page."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from telegram_mcp import login_page, runtime, session_header


def test_get_client_uses_the_request_client(monkeypatch):
    from mcp.server.lowlevel.server import request_ctx

    client = object()
    request = SimpleNamespace(scope={"state": {"telegram_client": client}})
    token = request_ctx.set(SimpleNamespace(request=request))
    try:
        assert runtime.get_client(None) is client
    finally:
        request_ctx.reset(token)


def test_get_client_without_session_tells_the_agent_to_connect():
    from mcp.server.lowlevel.server import request_ctx

    request = SimpleNamespace(scope={"state": {"telegram_client": session_header.NO_SESSION}})
    token = request_ctx.set(SimpleNamespace(request=request))
    try:
        with pytest.raises(runtime.SessionNotConnected) as exc:
            runtime.get_client(None)
    finally:
        request_ctx.reset(token)
    assert "mcp_connect" in runtime.log_and_format_error("get_me", exc.value)


class FakeClient:
    def __init__(self, authorized=True):
        self.authorized = authorized
        self.connects = 0
        self.disconnected = False

    async def connect(self):
        self.connects += 1

    async def is_user_authorized(self):
        return self.authorized

    async def disconnect(self):
        self.disconnected = True


def test_one_client_per_session_and_idle_eviction(monkeypatch):
    built = []

    def build(session, label):
        built.append(FakeClient())
        return built[-1]

    monkeypatch.setattr(runtime, "_build_client", build)
    monkeypatch.setattr(session_header, "StringSession", lambda s: s)
    monkeypatch.setattr(session_header, "_cache", {})

    async def run():
        a = await session_header.acquire("s1")
        assert await session_header.acquire("s1") is a  # reused, not reconnected
        b = await session_header.acquire("s2")
        assert b is not a
        monkeypatch.setenv("TELEGRAM_SESSION_IDLE_SECONDS", "-1")
        await session_header.acquire("s3")
        return a, b

    a, b = asyncio.run(run())
    assert a.connects == 1 and a.disconnected and b.disconnected


def test_unauthorized_session_is_rejected(monkeypatch):
    monkeypatch.setattr(runtime, "_build_client", lambda s, l: FakeClient(authorized=False))
    monkeypatch.setattr(session_header, "StringSession", lambda s: s)
    monkeypatch.setattr(session_header, "_cache", {})
    assert asyncio.run(session_header.acquire("x")) == session_header.BAD_SESSION


def test_password_hint_is_fetched_once(monkeypatch):
    calls = []

    class Client:
        async def __call__(self, request):
            calls.append(request)
            return SimpleNamespace(hint="my cat")

    login = SimpleNamespace(client=Client())
    assert asyncio.run(login_page._hint(login)) == "my cat"
    assert asyncio.run(login_page._hint(login)) == "my cat"
    assert len(calls) == 1


def test_page_needs_a_gateway_ticket():
    result = asyncio.run(login_page._step("not-a-ticket", "srv"))
    assert result["state"] == "failed"


def test_page_escapes_parameters():
    request = SimpleNamespace(query_params={"ticket": "</script><b>", "server_id": "s"})
    body = login_page._page(request).body.decode()
    assert "</script><b>" not in body
    assert "\\u003c/script>\\u003cb>" in body


def test_finished_login_is_posted_to_the_gateway_and_forgotten(monkeypatch):
    posted = {}

    class Response:
        status_code = 200

    class Http:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, data):
            posted.update(url=url, data=data)
            return Response()

    class Login:
        client = SimpleNamespace(session=SimpleNamespace(save=lambda: "SESSION"))

        async def cancel(self):
            pass

    key = login_page._key("llm_cticket_t")
    monkeypatch.setattr(login_page.httpx, "AsyncClient", Http)
    monkeypatch.setattr(login_page, "ROUTER_URL", "https://gw.example")
    monkeypatch.setattr(login_page._login, "pending", lambda k: Login() if k == key else None)
    forgotten = []
    monkeypatch.setattr(login_page._login, "forget", forgotten.append)

    result = asyncio.run(login_page._hand_over(key, "llm_cticket_t", "srv"))
    assert result["state"] == "done"
    assert posted["url"] == "https://gw.example/v1/mcp/oauth/authorize"
    assert posted["data"] == {
        "ticket": "llm_cticket_t",
        "server_id": "srv",
        f"field:{login_page.FIELD}": "SESSION",
    }
    assert forgotten == [key]
    assert "SESSION" not in json.dumps(result)
