"""get_inline_bot_results / send_inline_bot_result: use an inline bot in a chat."""

from datetime import datetime, timezone

import pytest
from telethon import TelegramClient, errors, functions, types
from telethon.sessions import StringSession

from telegram_mcp.tools import inline_bots

CHAT = types.InputPeerChannel(channel_id=5, access_hash=1)
BOT = types.InputPeerUser(user_id=9, access_hash=1)


class InlineServer(TelegramClient):
    def __init__(self):
        super().__init__(StringSession(), 12345, "dummy_hash")
        self.titles = ["Ответить", "Нарисовать"]
        self.queries = []
        self.sent = []
        self.forbidden = False

    async def get_input_entity(self, peer):
        assert peer == "helper_bot"
        return BOT

    async def __call__(self, request, ordered=False, flood_sleep_threshold=None):
        if isinstance(request, functions.messages.GetInlineBotResultsRequest):
            self.queries.append(request)
            return types.messages.BotResults(
                query_id=77,
                results=[
                    types.BotInlineResult(
                        id=f"r{i}",
                        type="article",
                        title=title,
                        send_message=types.BotInlineMessageText(message="..."),
                    )
                    for i, title in enumerate(self.titles)
                ],
                cache_time=0,
                users=[],
            )
        if isinstance(request, functions.messages.SendInlineBotResultRequest):
            if self.forbidden:
                raise errors.ChatSendInlineForbiddenError(request)
            self.sent.append(request)
            return types.Updates(
                updates=[types.UpdateMessageID(id=900, random_id=request.random_id)],
                users=[],
                chats=[],
                date=datetime(2026, 12, 25, tzinfo=timezone.utc),
                seq=0,
            )
        raise AssertionError(f"unexpected request {type(request).__name__}")


@pytest.fixture
def server(monkeypatch):
    client = InlineServer()

    async def resolve(chat_id, cl=None):
        return CHAT

    monkeypatch.delenv("TELEGRAM_ALLOWED_CHAT_IDS", raising=False)
    monkeypatch.setattr(inline_bots, "get_client", lambda account=None: client)
    monkeypatch.setattr(inline_bots, "resolve_entity", resolve)
    return client


@pytest.mark.asyncio
async def test_listing_results_posts_nothing(server):
    result = await inline_bots.get_inline_bot_results(chat_id=-1005, bot="@helper_bot", query="q")

    assert "Ответить" in result and "Нарисовать" in result
    assert server.queries[0].query == "q"
    assert server.sent == []


@pytest.mark.asyncio
async def test_sends_the_titled_result_as_a_reply(server):
    result = await inline_bots.send_inline_bot_result(
        chat_id=-1005, bot="@helper_bot", query="q", result_title="ответить", reply_to=42
    )

    assert result.endswith("message_id=900")
    (sent,) = server.sent
    assert (sent.peer, sent.query_id, sent.id) == (CHAT, 77, "r0")
    assert sent.reply_to.reply_to_msg_id == 42


@pytest.mark.asyncio
async def test_sends_by_index_without_a_reply(server):
    await inline_bots.send_inline_bot_result(
        chat_id=-1005, bot="helper_bot", query="q", result_index=1
    )

    assert server.sent[0].id == "r1"
    assert server.sent[0].reply_to is None


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", [{}, {"result_title": "Нет такой"}, {"result_index": 2}])
async def test_an_unclear_choice_sends_nothing(server, choice):
    result = await inline_bots.send_inline_bot_result(
        chat_id=-1005, bot="helper_bot", query="q", **choice
    )

    assert result.startswith("Nothing was sent.")
    assert "Нарисовать" in result
    assert server.sent == []


@pytest.mark.asyncio
async def test_a_bot_without_results_sends_nothing(server):
    server.titles = []

    result = await inline_bots.send_inline_bot_result(chat_id=-1005, bot="helper_bot", query="q")

    assert "no results" in result
    assert server.sent == []


@pytest.mark.asyncio
async def test_a_chat_that_forbids_inline_bots_is_named(server):
    server.forbidden = True

    result = await inline_bots.send_inline_bot_result(
        chat_id=-1005, bot="helper_bot", query="q", result_index=0
    )

    assert "does not allow inline bots" in result
