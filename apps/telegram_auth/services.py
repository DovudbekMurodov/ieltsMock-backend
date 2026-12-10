"""Telegram login: the request lifecycle and the bot's side of the conversation.

site  POST start  ─► LoginRequest(pending) + nonce cookie + deep link
bot   /start login_<token>  ─► bound to that Telegram user, prompt with code
bot   ✅ / ❌  ─► confirmed (user resolved) / denied
site  GET status (nonce must match)  ─► session issued once, then consumed
"""

import hashlib
import hmac
import logging
import re
import secrets
from datetime import timedelta
from html import escape
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone

from . import bot
from .models import LoginRequest, TelegramAccount

logger = logging.getLogger(__name__)

START_PREFIX = "login_"
CALLBACK_CONFIRM = "tgl:ok:"
CALLBACK_DENY = "tgl:no:"
# A confirmed request must be collected by the polling browser this soon.
CONSUME_GRACE = timedelta(minutes=2)
# Rows older than this are deleted; nothing reads them after expiry.
RETENTION = timedelta(days=1)
DISPLAY_TZ = ZoneInfo("Asia/Tashkent")

# Telegram start parameters: at most 64 characters of [A-Za-z0-9_-].
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,58}$")


class Reason:
    ALREADY_LINKED = "already_linked"
    INACTIVE = "inactive"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def nonce_matches(login_request: LoginRequest, nonce: str | None) -> bool:
    if not nonce:
        return False
    return hmac.compare_digest(login_request.nonce_hash, digest(nonce))


def is_expired(login_request: LoginRequest, now=None) -> bool:
    return (now or timezone.now()) >= login_request.expires_at


# --- starting ----------------------------------------------------------------


def start_request(*, purpose, link_user=None, ip=None, user_agent=""):
    """Create a pending request. Returns (request, token, nonce) in the clear.

    The caller hands the token to Telegram via the deep link and the nonce to
    the browser via a cookie; neither is recoverable from the row.
    """
    purge_old()
    token = secrets.token_urlsafe(32)  # 43 characters
    nonce = secrets.token_urlsafe(32)
    login_request = LoginRequest.objects.create(
        token_hash=digest(token),
        nonce_hash=digest(nonce),
        purpose=purpose,
        link_user=link_user,
        confirm_code=f"{secrets.randbelow(10_000):04d}",
        ip=ip or None,
        user_agent=(user_agent or "")[:512],
        expires_at=timezone.now() + timedelta(seconds=settings.TELEGRAM_LOGIN_TTL_SECONDS),
    )
    return login_request, token, nonce


def deep_link(token: str) -> str:
    return f"https://t.me/{bot.bot_username()}?start={START_PREFIX}{token}"


def purge_old() -> int:
    deleted, _ = LoginRequest.objects.filter(created_at__lt=timezone.now() - RETENTION).delete()
    return deleted


# --- collecting --------------------------------------------------------------


def public_status(login_request: LoginRequest, now=None) -> str:
    """The state the polling browser sees; "expired" is derived, not stored."""
    now = now or timezone.now()
    status = login_request.status
    if status == LoginRequest.Status.PENDING and is_expired(login_request, now):
        return "expired"
    if status == LoginRequest.Status.CONFIRMED and _too_late_to_collect(login_request, now):
        return "expired"
    return status


def _too_late_to_collect(login_request, now):
    return now >= (login_request.confirmed_at or login_request.expires_at) + CONSUME_GRACE


@transaction.atomic
def consume(request_id):
    """Mark a confirmed request consumed and return its user, exactly once.

    Returns None if another poll got there first or it is no longer valid.
    """
    login_request = LoginRequest.objects.select_for_update().filter(pk=request_id).first()
    if login_request is None or public_status(login_request) != LoginRequest.Status.CONFIRMED:
        return None
    login_request.status = LoginRequest.Status.CONSUMED
    login_request.consumed_at = timezone.now()
    login_request.save(update_fields=["status", "consumed_at"])
    return login_request


# --- the bot -----------------------------------------------------------------


def handle_update(update: dict) -> None:
    """Dispatch one webhook / getUpdates update. Safe to call twice."""
    update_id = update.get("update_id")
    # Telegram retries until it gets a 200, so the same update can arrive more
    # than once. The state checks below already make a repeat harmless; this
    # just saves sending the prompt twice.
    if update_id is not None and not cache.add(f"telegram:update:{update_id}", 1, 60 * 60 * 24):
        return

    if "callback_query" in update:
        _handle_callback(update["callback_query"])
        return

    message = update.get("message") or {}
    text = (message.get("text") or "").strip()
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    if not text.startswith("/start") or chat.get("type") != "private" or not sender.get("id"):
        return

    parts = text.split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    if payload.startswith(START_PREFIX):
        _handle_login_start(chat["id"], sender, payload[len(START_PREFIX) :])
    else:
        _send_welcome(chat["id"])


def _send_welcome(chat_id):
    text = (
        f"Assalomu alaykum! Bu <b>{escape(settings.SITE_NAME)}</b> boti.\n\n"
        "Saytga kirish uchun saytdagi «Telegram orqali kirish» tugmasini bosing, "
        "so'ng shu yerda kirishni tasdiqlang."
    )
    markup = None
    if settings.FRONTEND_URL.startswith("https://"):
        # Telegram refuses URL buttons that point at localhost or plain http.
        markup = {"inline_keyboard": [[{"text": "Saytni ochish", "url": settings.FRONTEND_URL}]]}
    bot.send_message(chat_id, text, markup)


def _handle_login_start(chat_id, sender, token):
    login_request = None
    if TOKEN_RE.match(token):
        login_request = LoginRequest.objects.filter(token_hash=digest(token)).first()

    if login_request is None:
        bot.send_message(chat_id, "Havola noto'g'ri yoki eskirgan. Saytda qaytadan urinib ko'ring.")
        return
    if login_request.status != LoginRequest.Status.PENDING or is_expired(login_request):
        bot.send_message(
            chat_id,
            "⌛ Bu kirish so'rovining muddati tugagan. Saytda qaytadan urinib ko'ring.",
        )
        return

    # Bind the request to whoever opened it first. A second Telegram account
    # opening the same link (it was forwarded, say) cannot confirm it.
    bound = LoginRequest.objects.filter(
        pk=login_request.pk, telegram_id__isnull=True, status=LoginRequest.Status.PENDING
    ).update(telegram_id=sender["id"])
    if not bound:
        login_request.refresh_from_db()
        if login_request.telegram_id != sender["id"]:
            bot.send_message(chat_id, "Bu kirish so'rovi boshqa Telegram hisobiga tegishli.")
            return

    bot.send_message(
        chat_id,
        prompt_text(login_request),
        {
            "inline_keyboard": [
                [
                    {"text": "✅ Kirish", "callback_data": f"{CALLBACK_CONFIRM}{login_request.pk}"},
                    {
                        "text": "❌ Bekor qilish",
                        "callback_data": f"{CALLBACK_DENY}{login_request.pk}",
                    },
                ]
            ]
        },
    )


def prompt_text(login_request: LoginRequest) -> str:
    when = timezone.localtime(login_request.created_at, DISPLAY_TZ).strftime("%d.%m.%Y %H:%M")
    if login_request.purpose == LoginRequest.Purpose.LINK:
        title = f"🔗 <b>{escape(settings.SITE_NAME)}</b> hisobingizga Telegram'ni ulash so'rovi"
    else:
        title = f"🔐 <b>{escape(settings.SITE_NAME)}</b> saytiga kirish so'rovi"
    return (
        f"{title}\n\n"
        f"Qurilma: {escape(describe_device(login_request.user_agent))}\n"
        f"Vaqt: {when} (Toshkent)\n"
        f"Kod: <b>{login_request.confirm_code}</b>\n\n"
        "Kod saytdagi kod bilan bir xil ekanini tekshiring.\n"
        "⚠️ Agar hozir saytda kirish tugmasini bosmagan bo'lsangiz, bekor qiling."
    )


def _handle_callback(callback):
    data = callback.get("data") or ""
    sender = callback.get("from") or {}
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    message_id = message.get("message_id")

    if data.startswith(CALLBACK_CONFIRM):
        confirm = True
        request_id = data[len(CALLBACK_CONFIRM) :]
    elif data.startswith(CALLBACK_DENY):
        confirm = False
        request_id = data[len(CALLBACK_DENY) :]
    else:
        bot.answer_callback_query(callback["id"])
        return

    def finish(text, toast=""):
        bot.answer_callback_query(callback["id"], toast)
        if chat_id and message_id:
            bot.edit_message_text(chat_id, message_id, text)

    try:
        outcome = resolve(request_id, sender, confirm=confirm)
    except ValueError:  # not a UUID
        outcome = "missing"

    texts = {
        "confirmed_login": "✅ Kirdingiz — saytga qayting.",
        "confirmed_link": "✅ Telegram ulandi — saytga qayting.",
        "denied": "❌ Bekor qilindi.",
        "expired": "⌛ So'rov muddati tugagan. Saytda qaytadan urinib ko'ring.",
        "missing": "So'rov topilmadi. Saytda qaytadan urinib ko'ring.",
        "already_linked": "Bu Telegram hisobi boshqa foydalanuvchiga ulangan.",
        "inactive": "Hisobingiz bloklangan. Administratorga murojaat qiling.",
    }
    if outcome == "foreign":
        bot.answer_callback_query(callback["id"], "Bu so'rov sizga tegishli emas.")
        return
    if outcome == "done":
        bot.answer_callback_query(callback["id"], "Bu so'rov allaqachon ko'rib chiqilgan.")
        return
    finish(texts[outcome])


@transaction.atomic
def resolve(request_id, sender: dict, *, confirm: bool) -> str:
    """Apply a button press. Returns an outcome key for the bot's reply."""
    login_request = LoginRequest.objects.select_for_update().filter(pk=request_id).first()
    if login_request is None:
        return "missing"
    if login_request.telegram_id is not None and login_request.telegram_id != sender.get("id"):
        return "foreign"
    if login_request.status != LoginRequest.Status.PENDING:
        return "done"
    if is_expired(login_request):
        return "expired"

    if not confirm:
        login_request.status = LoginRequest.Status.DENIED
        login_request.save(update_fields=["status"])
        return "denied"

    if login_request.purpose == LoginRequest.Purpose.LINK:
        user, problem = _link(login_request.link_user, sender)
    else:
        user, problem = _find_or_create_user(sender)

    if problem:
        login_request.status = LoginRequest.Status.DENIED
        login_request.reason = problem
        login_request.save(update_fields=["status", "reason"])
        return problem

    login_request.status = LoginRequest.Status.CONFIRMED
    login_request.user = user
    login_request.telegram_id = sender["id"]
    login_request.confirmed_at = timezone.now()
    login_request.save(update_fields=["status", "user", "telegram_id", "confirmed_at"])
    return f"confirmed_{login_request.purpose}"


def _profile_fields(sender):
    return {
        "username": (sender.get("username") or "")[:64],
        "first_name": (sender.get("first_name") or "")[:128],
        "last_name": (sender.get("last_name") or "")[:128],
    }


def _find_or_create_user(sender):
    account = (
        TelegramAccount.objects.select_related("user").filter(telegram_id=sender["id"]).first()
    )
    if account:
        if not account.user.is_active:
            return None, Reason.INACTIVE
        # Keep the @username current; people change it.
        for field, value in _profile_fields(sender).items():
            setattr(account, field, value)
        account.save(update_fields=["username", "first_name", "last_name"])
        return account.user, None

    fields = _profile_fields(sender)
    User = get_user_model()
    # No email: the field is optional for exactly this case. No password
    # either, so the account can only be entered through Telegram until the
    # student sets one.
    user = User(first_name=fields["first_name"][:150], last_name=fields["last_name"][:150])
    user.set_unusable_password()
    user.save()
    TelegramAccount.objects.create(user=user, telegram_id=sender["id"], **fields)
    return user, None


def _link(user, sender):
    if user is None or not user.is_active:
        return None, Reason.INACTIVE
    existing = TelegramAccount.objects.filter(telegram_id=sender["id"]).first()
    if existing and existing.user_id != user.pk:
        return None, Reason.ALREADY_LINKED
    fields = _profile_fields(sender)
    try:
        with transaction.atomic():
            TelegramAccount.objects.update_or_create(
                user=user, defaults={"telegram_id": sender["id"], **fields}
            )
    except IntegrityError:  # lost a race for the same telegram_id
        return None, Reason.ALREADY_LINKED
    return user, None


def can_unlink(user) -> bool:
    """Only if the account can still be entered some other way."""
    return bool(user.email) and user.has_usable_password()


# --- device summary ----------------------------------------------------------

_BROWSERS = [
    ("YaBrowser/", "Yandex Browser"),
    ("SamsungBrowser/", "Samsung Internet"),
    ("Edg", "Edge"),
    ("OPR/", "Opera"),
    ("Firefox/", "Firefox"),
    ("FxiOS/", "Firefox"),
    ("CriOS/", "Chrome"),
    ("Chrome/", "Chrome"),
    ("Safari/", "Safari"),
]
_SYSTEMS = [
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Android", "Android"),
    ("Windows", "Windows"),
    ("Mac OS X", "macOS"),
    ("Macintosh", "macOS"),
    ("CrOS", "ChromeOS"),
    ("Linux", "Linux"),
]


def describe_device(user_agent: str) -> str:
    """A coarse "Chrome · Windows" from a user-agent string, on purpose."""
    ua = user_agent or ""
    browser = next((name for needle, name in _BROWSERS if needle in ua), "")
    system = next((name for needle, name in _SYSTEMS if needle in ua), "")
    summary = " · ".join(part for part in (browser, system) if part)
    return summary or "Noma'lum qurilma"
