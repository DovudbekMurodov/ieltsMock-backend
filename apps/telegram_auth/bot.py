"""A thin Telegram Bot API client over the standard library.

Five or six plain HTTPS calls do not justify a bot framework, nor a new
dependency on the droplet. The token is part of every request URL, so it is
never logged: failures are reported by method name and Telegram's own
description only.
"""

import json
import logging
import urllib.error
import urllib.request

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

API_ROOT = "https://api.telegram.org"
TIMEOUT_SECONDS = 5
USERNAME_CACHE_KEY = "telegram:bot-username"


class TelegramError(Exception):
    """A Bot API call failed. The message never contains the token."""


def is_enabled() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN)


def call(method: str, payload: dict | None = None, *, timeout: float = TIMEOUT_SECONDS):
    """POST one Bot API method and return its ``result``."""
    token = settings.TELEGRAM_BOT_TOKEN
    if not token:
        raise TelegramError("TELEGRAM_BOT_TOKEN is not set.")

    request = urllib.request.Request(  # noqa: S310 -- fixed https scheme
        f"{API_ROOT}/bot{token}/{method}",
        data=json.dumps(payload or {}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            body = json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        # Telegram explains itself in the body even on a 4xx.
        try:
            body = json.loads(exc.read().decode())
        except Exception:
            raise TelegramError(f"{method}: HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise TelegramError(f"{method}: {type(exc).__name__}") from None

    if not body.get("ok"):
        raise TelegramError(f"{method}: {body.get('description', 'unknown error')}")
    return body.get("result")


def safe_call(method: str, payload: dict | None = None):
    """Like call(), but a failure is logged and swallowed.

    Used from the webhook, where a Telegram hiccup must not turn into a 500
    that Telegram would then retry.
    """
    try:
        return call(method, payload)
    except TelegramError as exc:
        logger.warning("Telegram call failed: %s", exc)
        return None


def profile_photo(telegram_id: int, *, max_bytes: int, max_side: int = 640) -> bytes | None:
    """The user's current Telegram profile photo, or None if there is none.

    Picks the largest size no wider than ``max_side`` (the avatar is cut to
    512px anyway). The download URL carries the token, so it is never logged.
    """
    photos = call("getUserProfilePhotos", {"user_id": telegram_id, "limit": 1})
    if not photos or not photos.get("photos") or not photos["photos"][0]:
        return None
    sizes = sorted(photos["photos"][0], key=lambda size: size.get("width", 0))
    fitting = [size for size in sizes if size.get("width", 0) <= max_side] or sizes[:1]
    chosen = fitting[-1]
    if chosen.get("file_size") and chosen["file_size"] > max_bytes:
        return None

    file = call("getFile", {"file_id": chosen["file_id"]})
    path = (file or {}).get("file_path")
    if not path:
        return None
    url = f"{API_ROOT}/file/bot{settings.TELEGRAM_BOT_TOKEN}/{path}"
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            data = response.read(max_bytes + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TelegramError(f"getFile download: {type(exc).__name__}") from None
    if len(data) > max_bytes:
        return None
    return data


def bot_username() -> str:
    """The bot's @username, from settings or getMe (cached for a day)."""
    if settings.TELEGRAM_BOT_USERNAME:
        return settings.TELEGRAM_BOT_USERNAME.lstrip("@")
    cached = cache.get(USERNAME_CACHE_KEY)
    if cached:
        return cached
    username = call("getMe")["username"]
    cache.set(USERNAME_CACHE_KEY, username, 60 * 60 * 24)
    return username


def send_message(chat_id: int, text: str, reply_markup: dict | None = None):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return safe_call("sendMessage", payload)


def edit_message_text(chat_id: int, message_id: int, text: str):
    return safe_call(
        "editMessageText",
        {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"},
    )


def answer_callback_query(callback_query_id: str, text: str = ""):
    payload = {"callback_query_id": callback_query_id}
    if text:
        payload["text"] = text
    return safe_call("answerCallbackQuery", payload)
