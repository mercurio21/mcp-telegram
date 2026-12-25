"""Import tool modules so their MCP decorators register with the shared server."""

from telegram_mcp.tools.accounts import *
from telegram_mcp.tools.login import *
from telegram_mcp.tools.contacts import *
from telegram_mcp.tools.chats import *
from telegram_mcp.tools.messages import *
from telegram_mcp.tools.inline_bots import *
from telegram_mcp.tools.groups import *
from telegram_mcp.tools.media import *
from telegram_mcp.tools.profile import *
from telegram_mcp.tools.folders import *
from telegram_mcp.tools.events import *
from telegram_mcp.tools.custom_emoji import *
from telegram_mcp.tools.stats import *
import telegram_mcp.login_page  # noqa: F401,E402 - browser QR login routes (TELEGRAM_LOGIN_ROUTER_URL)

__all__ = [name for name in globals() if not name.startswith("_")]
