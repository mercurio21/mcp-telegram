"""Files of one gateway session are out of reach of the others, and expire."""

import inspect
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from mcp.server.lowlevel.server import request_ctx
from starlette.testclient import TestClient

from telegram_mcp import media_links, runtime, session_header
from telegram_mcp.tools import media
from telegram_mcp.transport.http import create_streamable_http_app

_prepare_upload = inspect.unwrap(media.prepare_upload)


@pytest.fixture
def root(tmp_path, monkeypatch):
    root = (tmp_path / "files").resolve()
    root.mkdir()
    monkeypatch.setattr(runtime, "SERVER_ALLOWED_ROOTS", [root])
    monkeypatch.setenv("TELEGRAM_MEDIA_BASE_URL", "https://gw.example")
    monkeypatch.setenv("TELEGRAM_SESSION_HEADER", "X-Telegram-Session")
    return root


@contextmanager
def caller(session):
    state = {"telegram_client": session_header.NO_SESSION}
    if session:
        state = {
            "telegram_client": object(),
            "telegram_session_key": session_header.session_key(session),
        }
    token = request_ctx.set(SimpleNamespace(request=SimpleNamespace(scope={"state": state})))
    try:
        yield
    finally:
        request_ctx.reset(token)


class RootsClient:
    """MCP context whose client claims the whole disk as its root."""

    class session:
        @staticmethod
        async def list_roots():
            raise AssertionError("roots/list must not be asked in session-header mode")


async def _readable(path):
    return await runtime._resolve_readable_file_path(
        raw_path=str(path), ctx=RootsClient(), tool_name="send_file"
    )


@pytest.mark.asyncio
async def test_upload_is_readable_only_by_its_own_session(root):
    with caller("alice"):
        slot = json.loads(await _prepare_upload("a.txt"))
    parts = urlsplit(slot["url"])
    assert parts.path.startswith("/upload/sessions/")
    assert "alice" not in slot["url"]

    with TestClient(create_streamable_http_app(runtime.mcp)) as http:
        response = http.put(f"{parts.path}?{parts.query}", content=b"hello")
    assert response.status_code == 201
    assert response.json()["file_path"] == slot["file_path"]

    with caller("alice"):
        path, error = await _readable(slot["file_path"])
        assert error is None and path.read_bytes() == b"hello"
    with caller("bob"):
        path, error = await _readable(slot["file_path"])
        assert path is None and error == "Path is outside allowed roots."


@pytest.mark.asyncio
async def test_same_relative_name_is_a_different_file_per_session(root):
    paths = []
    for session in ("alice", "bob"):
        with caller(session):
            path, error = await runtime._resolve_writable_file_path(
                raw_path="report.pdf",
                default_filename="x",
                ctx=RootsClient(),
                tool_name="download_media",
            )
            assert error is None
            paths.append(path)
    assert paths[0] != paths[1]
    url = media_links.download_url(paths[0], root)
    assert urlsplit(url).path.startswith("/media/sessions/")


@pytest.mark.asyncio
async def test_no_session_means_no_files(root):
    (root / "x.txt").write_text("x")
    with caller(None):
        assert await _prepare_upload("a.txt") == session_header.NO_SESSION
        path, error = await _readable(root / "x.txt")
    assert path is None and "disabled" in error


@pytest.mark.asyncio
async def test_middleware_sets_the_key_only_for_a_working_session(monkeypatch):
    async def acquire(session):
        return object() if session == "good" else session_header.BAD_SESSION

    monkeypatch.setattr(session_header, "acquire", acquire)
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["state"].get("telegram_session_key"))

    middleware = session_header.SessionHeaderMiddleware(app, "X-Telegram-Session")
    for value in (b"good", b"bad"):
        scope = {"type": "http", "headers": [(b"x-telegram-session", value)]}
        await middleware(scope, None, None)
    middleware._sweeper.cancel()
    assert seen == [session_header.session_key("good"), None]


def test_sweep_deletes_expired_downloads_and_uploads(root):
    sessions = root / session_header.SESSIONS_SUBDIR
    home = session_header.session_root(root, "k")
    old = time.time() - 3 * media_links.URL_TTL_SECONDS
    stale = [home / "downloads" / "old.jpg", home / "uploads" / "slot" / "old.pdf"]
    fresh = home / "downloads" / "new.jpg"
    for file in (*stale, fresh):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"x")
    for path in (*stale, home / "uploads" / "slot", home / "uploads", home):
        os.utime(path, (old, old))

    media_links.sweep_expired_files(sessions)

    assert not any(p.exists() for p in stale)
    assert not (home / "uploads" / "slot").exists()
    assert fresh.exists() and (home / "uploads").is_dir()


def test_sweep_does_not_follow_links(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "keep.txt"
    victim.write_text("x")
    old = time.time() - 3 * media_links.URL_TTL_SECONDS
    os.utime(victim, (old, old))
    home = session_header.session_root(root, "k")
    try:
        Path(home / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not available")
    media_links.sweep_expired_files(root / session_header.SESSIONS_SUBDIR)
    assert victim.exists()
