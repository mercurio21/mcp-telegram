"""send_story publishes to the account's own profile, or only checks."""

import json
from types import SimpleNamespace

import pytest
from telethon import functions, types

from telegram_mcp import runtime
from telegram_mcp.tools import media


class _Client:
    def __init__(self):
        self.requests = []
        self.uploads = []

    async def __call__(self, request):
        self.requests.append(request)
        if isinstance(request, functions.stories.CanSendStoryRequest):
            return SimpleNamespace(count_remains=3)
        return SimpleNamespace(updates=[types.UpdateStoryID(id=77, random_id=1)])

    async def upload_file(self, path):
        self.uploads.append(path)
        return "handle"


@pytest.fixture
def client(tmp_path, monkeypatch):
    root = (tmp_path / "root").resolve()
    root.mkdir()
    for name in ("s.mp4", "s.jpg", "s.txt"):
        (root / name).write_bytes(b"data")
    cl = _Client()
    cl.duration = 14.0

    async def connected(_):
        return None

    async def probe(_):
        return SimpleNamespace(
            duration=cl.duration, width=720, height=1280, has_video=True, has_audio=True
        )

    monkeypatch.setattr(runtime, "SERVER_ALLOWED_ROOTS", [root])
    monkeypatch.setattr(media, "clients", {"default": cl})
    monkeypatch.setattr(media, "get_client", lambda account=None: cl)
    monkeypatch.setattr(media, "ensure_connected", connected)
    monkeypatch.setattr(media.video_tools, "probe", probe)
    return cl


@pytest.mark.asyncio
async def test_publishes_video(client):
    result = json.loads(await media.send_story(file_path="s.mp4"))

    assert result == {"published": True, "story_id": 77}
    sent = client.requests[-1]
    assert isinstance(sent.peer, types.InputPeerSelf)
    assert isinstance(sent.privacy_rules[0], types.InputPrivacyValueAllowAll)
    assert sent.period == 86400
    assert sent.media.attributes[0].h == 1280


@pytest.mark.asyncio
async def test_publishes_photo_to_contacts(client):
    await media.send_story(file_path="s.jpg", audience="contacts")

    sent = client.requests[-1]
    assert isinstance(sent.media, types.InputMediaUploadedPhoto)
    assert isinstance(sent.privacy_rules[0], types.InputPrivacyValueAllowContacts)


@pytest.mark.asyncio
async def test_check_only_publishes_nothing(client):
    result = json.loads(await media.send_story(file_path="s.mp4", check_only=True))

    assert result == {"can_send": True, "count_remains": 3}
    assert client.uploads == []
    assert len(client.requests) == 1


@pytest.mark.asyncio
async def test_rejects_bad_input(client):
    assert "audience" in await media.send_story(file_path="s.mp4", audience="all")
    assert "period_hours" in await media.send_story(file_path="s.mp4", period_hours=5)
    await media.send_story(file_path="s.txt")
    client.duration = 61.0
    assert "60 seconds" in await media.send_story(file_path="s.mp4")
    assert client.requests == []
