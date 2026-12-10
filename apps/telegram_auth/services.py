"""Telegram sign-in: the request lifecycle and the bot's side of the conversation.

Accounts are made on the site, never by the bot. Telegram only proves two
things: who is pressing the button, and (through a shared contact) which phone
number belongs to them.

    register  site form (names, email?) ─► /start reg_<token> ─► 📱 contact
              ─► site poll creates the user with the form names + verified phone
    link      signed-in user ─► /start reg_<token> ─► 📱 contact ─► linked
    login     deep link / QR ─► /start login_<token>
              known account ─► ✅/❌ (or 📱 first if it has no phone yet)
              unknown       ─► "Siz hali ro'yxatdan o'tmagansiz" (no account made)
    phone     number typed on the site ─► if it belongs to an account, the bot
              pushes ✅/❌ to that account's chat; the site cannot tell either way

The site collects a confirmed request once, with the httpOnly nonce cookie that
binds it to the browser that started it.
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

Purpose = LoginRequest.Purpose
Status = LoginRequest.Status

LOGIN_PREFIX = "login_"
CONTACT_PREFIX = "reg_"  # register and link: both end in a shared contact
START_PREFIX = LOGIN_PREFIX  # kept for callers that only ever log in
CALLBACK_CONFIRM = "tgl:ok:"
CALLBACK_DENY = "tgl:no:"
# A confirmed request must be collected by the polling browser this soon.
CONSUME_GRACE = timedelta(minutes=2)
# Rows older than this are deleted; nothing reads them after expiry.
RETENTION = timedelta(days=1)
DISPLAY_TZ = ZoneInfo("Asia/Tashkent")

# Telegram start parameters: at most 64 characters of [A-Za-z0-9_-].
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,58}$")

CONTACT_KEYBOARD = {
    "keyboard": [[{"text": "📱 Raqamni yuborish", "request_contact": True}]],
    "resize_keyboard": True,
    "one_time_keyboard": True,
}
REMOVE_KEYBOARD = {"remove_keyboard": True}


class Reason:
    CANCELLED = "cancelled"
    ALREADY_LINKED = "already_linked"
    INACTIVE = "inactive"
    NOT_REGISTERED = "not_registered"
    PHONE_TAKEN = "phone_taken"
    TELEGRAM_TAKEN = "telegram_taken"
    EMAIL_TAKEN = "email_taken"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def nonce_matches(login_request: LoginRequest, nonce: str | None) -> bool:
    if not nonce:
        return False
    return hmac.compare_digest(login_request.nonce_hash, digest(nonce))


def is_expired(login_request: LoginRequest, now=None) -> bool:
    return (now or timezone.now()) >= login_request.expires_at


def normalize_phone(raw) -> str | None:
    """E.164 from what a person types or Telegram sends ("998901234567").

    Nine bare digits are taken as an Uzbek mobile number without the code.
    """
    text = str(raw or "").strip()
    digits = re.sub(r"\D", "", text)
    if text.startswith("00"):
        digits = digits[2:]
    if len(digits) == 9:
        digits = f"998{digits}"
    if not 10 <= len(digits) <= 15:
        return None
    return f"+{digits}"


def signup_url() -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/signup"


# --- starting ----------------------------------------------------------------


def start_request(*, purpose, link_user=None, ip=None, user_agent="", data=None, phone=""):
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
        data=data or {},
        phone=phone,
        confirm_code=f"{secrets.randbelow(10_000):04d}",
        ip=ip or None,
        user_agent=(user_agent or "")[:512],
        expires_at=timezone.now() + timedelta(seconds=settings.TELEGRAM_LOGIN_TTL_SECONDS),
    )
    return login_request, token, nonce


def start_param(purpose: str, token: str) -> str:
    prefix = LOGIN_PREFIX if purpose == Purpose.LOGIN else CONTACT_PREFIX
    return f"{prefix}{token}"


def push_phone_prompt(login_request: LoginRequest) -> bool:
    """Phone login: if the number belongs to an account, prompt it in Telegram.

    Returns whether a prompt went out. The caller must not tell the browser:
    the answer is the same whether or not the number is registered.
    """
    account = (
        TelegramAccount.objects.select_related("user")
        .filter(phone=login_request.phone, user__is_active=True)
        .first()
    )
    if account is None:
        return False
    LoginRequest.objects.filter(pk=login_request.pk).update(telegram_id=account.telegram_id)
    login_request.telegram_id = account.telegram_id
    bot.send_message(
        account.telegram_id, prompt_text(login_request), confirm_buttons(login_request)
    )
    return True


def purge_old() -> int:
    deleted, _ = LoginRequest.objects.filter(created_at__lt=timezone.now() - RETENTION).delete()
    return deleted


# --- collecting --------------------------------------------------------------


def public_status(login_request: LoginRequest, now=None) -> str:
    """The state the polling browser sees; "expired" is derived, not stored."""
    now = now or timezone.now()
    status = login_request.status
    if status == Status.PENDING and is_expired(login_request, now):
        return "expired"
    if status == Status.CONFIRMED and _too_late_to_collect(login_request, now):
        return "expired"
    return status


def _too_late_to_collect(login_request, now):
    return now >= (login_request.confirmed_at or login_request.expires_at) + CONSUME_GRACE


@transaction.atomic
def consume(request_id):
    """Collect a confirmed request exactly once.

    Returns the request (with .user set) on success; None if another poll got
    there first or it is no longer valid. A registration that turns out to
    clash with an existing account comes back denied, with a reason.
    """
    login_request = LoginRequest.objects.select_for_update().filter(pk=request_id).first()
    if login_request is None or public_status(login_request) != Status.CONFIRMED:
        return None

    if login_request.purpose == Purpose.REGISTER:
        user, problem = _create_registered_user(login_request)
        if problem:
            login_request.status = Status.DENIED
            login_request.reason = problem
            login_request.save(update_fields=["status", "reason"])
            return login_request
        login_request.user = user

    login_request.status = Status.CONSUMED
    login_request.consumed_at = timezone.now()
    login_request.save(update_fields=["status", "consumed_at", "user"])
    return login_request


def _create_registered_user(login_request):
    form = login_request.data.get("form") or {}
    profile = login_request.data.get("telegram") or {}
    email = (form.get("email") or "").strip().lower() or None
    User = get_user_model()

    if TelegramAccount.objects.filter(telegram_id=login_request.telegram_id).exists():
        return None, Reason.TELEGRAM_TAKEN
    if TelegramAccount.objects.filter(phone=login_request.phone).exists():
        return None, Reason.PHONE_TAKEN
    if email and User.objects.filter(email__iexact=email).exists():
        return None, Reason.EMAIL_TAKEN

    try:
        with transaction.atomic():
            # The names come from the form when the site sent them, else from
            # Telegram; onboarding asks the student to confirm either way.
            user = User(
                email=email,
                first_name=(form.get("first_name") or profile.get("first_name") or "")[:150],
                last_name=(form.get("last_name") or profile.get("last_name") or "")[:150],
            )
            # No password: the account is entered through Telegram (or the
            # phone number) until the student sets one.
            user.set_unusable_password()
            user.save()
            TelegramAccount.objects.create(
                user=user,
                telegram_id=login_request.telegram_id,
                phone=login_request.phone,
                **_profile_fields(profile),
            )
    except IntegrityError:  # lost a race for the same phone / Telegram / email
        return None, Reason.PHONE_TAKEN
    return user, None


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
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    if chat.get("type") != "private" or not sender.get("id"):
        return

    if message.get("contact"):
        _handle_contact(chat["id"], sender, message["contact"])
        return

    text = (message.get("text") or "").strip()
    if not text.startswith("/start"):
        return
    parts = text.split(maxsplit=1)
    payload = parts[1].strip() if len(parts) > 1 else ""
    for prefix in (LOGIN_PREFIX, CONTACT_PREFIX):
        if payload.startswith(prefix):
            _handle_deep_link(chat["id"], sender, payload[len(prefix) :])
            return
    _send_welcome(chat["id"])


def _site_button(text, url):
    # Telegram refuses URL buttons that point at localhost or plain http.
    if not url.startswith("https://"):
        return None
    return {"inline_keyboard": [[{"text": text, "url": url}]]}


def _send_welcome(chat_id):
    text = (
        f"Assalomu alaykum! Bu <b>{escape(settings.SITE_NAME)}</b> boti.\n\n"
        "Ro'yxatdan o'tish va kirish saytda bo'ladi; bot faqat raqamingizni va "
        "kirishni tasdiqlaydi."
    )
    bot.send_message(chat_id, text, _site_button("Saytni ochish", settings.FRONTEND_URL))


def _send_not_registered(chat_id):
    bot.send_message(
        chat_id,
        "Siz hali ro'yxatdan o'tmagansiz. Avval saytda ro'yxatdan o'ting — "
        "u yerda raqamingizni shu bot orqali tasdiqlaysiz.",
        _site_button("Ro'yxatdan o'tish", signup_url()),
    )


def _deny(login_request, reason):
    login_request.status = Status.DENIED
    login_request.reason = reason
    login_request.save(update_fields=["status", "reason"])


def _handle_deep_link(chat_id, sender, token):
    login_request = None
    if TOKEN_RE.match(token):
        login_request = LoginRequest.objects.filter(token_hash=digest(token)).first()

    if login_request is None or login_request.purpose == Purpose.PHONE:
        bot.send_message(chat_id, "Havola noto'g'ri yoki eskirgan. Saytda qaytadan urinib ko'ring.")
        return
    if login_request.status != Status.PENDING or is_expired(login_request):
        bot.send_message(
            chat_id, "⌛ Bu so'rovning muddati tugagan. Saytda qaytadan urinib ko'ring."
        )
        return

    # Bind the request to whoever opened it first. A second Telegram account
    # opening the same link (it was forwarded, say) cannot act on it.
    bound = LoginRequest.objects.filter(
        pk=login_request.pk, telegram_id__isnull=True, status=Status.PENDING
    ).update(telegram_id=sender["id"])
    if not bound:
        login_request.refresh_from_db()
        if login_request.telegram_id != sender["id"]:
            bot.send_message(chat_id, "Bu so'rov boshqa Telegram hisobiga tegishli.")
            return
    login_request.telegram_id = sender["id"]
    login_request.data = {**login_request.data, "telegram": _profile_fields(sender)}
    login_request.save(update_fields=["data"])

    account = (
        TelegramAccount.objects.select_related("user").filter(telegram_id=sender["id"]).first()
    )

    if login_request.purpose == Purpose.LOGIN:
        if account is None:
            _deny(login_request, Reason.NOT_REGISTERED)
            _send_not_registered(chat_id)
            return
        if not account.user.is_active:
            _deny(login_request, Reason.INACTIVE)
            bot.send_message(chat_id, "Hisobingiz bloklangan. Administratorga murojaat qiling.")
            return
        if not account.phone:
            # An account from before phone verification: verify once now.
            bot.send_message(chat_id, contact_prompt_text(login_request), CONTACT_KEYBOARD)
            return
        bot.send_message(chat_id, prompt_text(login_request), confirm_buttons(login_request))
        return

    if login_request.purpose == Purpose.REGISTER and account is not None:
        _deny(login_request, Reason.TELEGRAM_TAKEN)
        bot.send_message(
            chat_id,
            "Bu Telegram hisobi allaqachon ro'yxatdan o'tgan. Saytda «Kirish» ni bosing.",
            _site_button("Saytga kirish", f"{settings.FRONTEND_URL.rstrip('/')}/login"),
        )
        return
    if (
        login_request.purpose == Purpose.LINK
        and account is not None
        and account.user_id != login_request.link_user_id
    ):
        _deny(login_request, Reason.ALREADY_LINKED)
        bot.send_message(chat_id, "Bu Telegram hisobi boshqa foydalanuvchiga ulangan.")
        return

    bot.send_message(chat_id, contact_prompt_text(login_request), CONTACT_KEYBOARD)


def _handle_contact(chat_id, sender, contact):
    # A contact card can be anyone's; only the sender's own number counts.
    if contact.get("user_id") != sender["id"]:
        bot.send_message(
            chat_id,
            "Faqat o'zingizning raqamingizni yuboring — pastdagi «📱 Raqamni yuborish» "
            "tugmasini bosing.",
            CONTACT_KEYBOARD,
        )
        return

    phone = normalize_phone(contact.get("phone_number"))
    outcome = _apply_contact(sender, phone) if phone else "bad_phone"
    texts = {
        "none": "Kutilayotgan so'rov yo'q. Avval saytda tugmani bosing.",
        "bad_phone": "Raqamni o'qib bo'lmadi. Saytda qaytadan urinib ko'ring.",
        Reason.PHONE_TAKEN: "Bu raqam boshqa akkauntga tegishli. Saytda «Kirish» orqali kiring.",
        "registered": "✅ Raqam tasdiqlandi — saytga qayting.",
        "linked": "✅ Raqam tasdiqlandi, Telegram ulandi — saytga qayting.",
        "logged_in": "✅ Raqam tasdiqlandi, kirdingiz — saytga qayting.",
    }
    bot.send_message(chat_id, texts[outcome], REMOVE_KEYBOARD)


@transaction.atomic
def _apply_contact(sender, phone) -> str:
    login_request = (
        LoginRequest.objects.select_for_update()
        .filter(
            telegram_id=sender["id"],
            status=Status.PENDING,
            purpose__in=[Purpose.REGISTER, Purpose.LINK, Purpose.LOGIN],
            expires_at__gt=timezone.now(),
        )
        .order_by("-created_at")
        .first()
    )
    if login_request is None:
        return "none"

    owner = TelegramAccount.objects.filter(phone=phone).first()
    account = TelegramAccount.objects.filter(telegram_id=sender["id"]).first()

    if login_request.purpose == Purpose.REGISTER:
        if owner is not None:
            _deny(login_request, Reason.PHONE_TAKEN)
            return Reason.PHONE_TAKEN
        login_request.user = None
        outcome = "registered"
    elif login_request.purpose == Purpose.LINK:
        user = login_request.link_user
        if owner is not None and owner.user_id != user.pk:
            _deny(login_request, Reason.PHONE_TAKEN)
            return Reason.PHONE_TAKEN
        try:
            with transaction.atomic():
                TelegramAccount.objects.update_or_create(
                    user=user,
                    defaults={
                        "telegram_id": sender["id"],
                        "phone": phone,
                        **_profile_fields(sender),
                    },
                )
        except IntegrityError:
            _deny(login_request, Reason.ALREADY_LINKED)
            return Reason.PHONE_TAKEN
        login_request.user = user
        outcome = "linked"
    else:  # login by an account that had no phone yet
        if account is None:
            _deny(login_request, Reason.NOT_REGISTERED)
            return "none"
        if owner is not None and owner.pk != account.pk:
            _deny(login_request, Reason.PHONE_TAKEN)
            return Reason.PHONE_TAKEN
        account.phone = phone
        account.save(update_fields=["phone"])
        login_request.user = account.user
        outcome = "logged_in"

    login_request.phone = phone
    login_request.status = Status.CONFIRMED
    login_request.confirmed_at = timezone.now()
    login_request.save(update_fields=["phone", "status", "user", "confirmed_at"])
    return outcome


def confirm_buttons(login_request):
    return {
        "inline_keyboard": [
            [
                {"text": "✅ Kirish", "callback_data": f"{CALLBACK_CONFIRM}{login_request.pk}"},
                {"text": "❌ Bekor qilish", "callback_data": f"{CALLBACK_DENY}{login_request.pk}"},
            ]
        ]
    }


def _when(login_request):
    return timezone.localtime(login_request.created_at, DISPLAY_TZ).strftime("%d.%m.%Y %H:%M")


def prompt_text(login_request: LoginRequest) -> str:
    site = escape(settings.SITE_NAME)
    return (
        f"🔐 <b>{site}</b>'ga kirish: {escape(describe_device(login_request.user_agent))}, "
        f"kod <b>{login_request.confirm_code}</b>. Tasdiqlaysizmi?\n\n"
        f"Vaqt: {_when(login_request)} (Toshkent)\n"
        "Kod saytdagi kod bilan bir xil ekanini tekshiring.\n"
        "⚠️ Agar hozir saytda kirish tugmasini bosmagan bo'lsangiz, bekor qiling."
    )


def contact_prompt_text(login_request: LoginRequest) -> str:
    site = escape(settings.SITE_NAME)
    titles = {
        Purpose.REGISTER: f"📝 <b>{site}</b>'da ro'yxatdan o'tish",
        Purpose.LINK: f"🔗 <b>{site}</b> hisobingizga Telegram'ni ulash",
        Purpose.LOGIN: f"🔐 <b>{site}</b>'ga kirish — raqamingizni bir marta tasdiqlang",
    }
    return (
        f"{titles[login_request.purpose]}\n\n"
        f"Qurilma: {escape(describe_device(login_request.user_agent))}\n"
        f"Vaqt: {_when(login_request)} (Toshkent)\n"
        f"Kod: <b>{login_request.confirm_code}</b>\n\n"
        "Kod saytdagi kod bilan bir xil bo'lsa, pastdagi «📱 Raqamni yuborish» tugmasini "
        "bosing.\n"
        "⚠️ Agar hozir saytda tugmani bosmagan bo'lsangiz, hech narsa yubormang."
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

    try:
        outcome = resolve(request_id, sender, confirm=confirm)
    except ValueError:  # not a UUID
        outcome = "missing"

    if outcome == "foreign":
        bot.answer_callback_query(callback["id"], "Bu so'rov sizga tegishli emas.")
        return
    if outcome == "done":
        bot.answer_callback_query(callback["id"], "Bu so'rov allaqachon ko'rib chiqilgan.")
        return

    texts = {
        "confirmed": "✅ Kirdingiz — saytga qayting.",
        "denied": "❌ Bekor qilindi.",
        "expired": "⌛ So'rov muddati tugagan. Saytda qaytadan urinib ko'ring.",
        "missing": "So'rov topilmadi. Saytda qaytadan urinib ko'ring.",
        Reason.NOT_REGISTERED: "Siz hali ro'yxatdan o'tmagansiz.",
        Reason.INACTIVE: "Hisobingiz bloklangan. Administratorga murojaat qiling.",
    }
    bot.answer_callback_query(callback["id"])
    if chat_id and message_id:
        bot.edit_message_text(chat_id, message_id, texts[outcome])


@transaction.atomic
def resolve(request_id, sender: dict, *, confirm: bool) -> str:
    """Apply a ✅ / ❌ press on a login prompt. Returns an outcome key."""
    login_request = LoginRequest.objects.select_for_update().filter(pk=request_id).first()
    if login_request is None or login_request.purpose not in (Purpose.LOGIN, Purpose.PHONE):
        return "missing"
    if login_request.telegram_id is not None and login_request.telegram_id != sender.get("id"):
        return "foreign"
    if login_request.status != Status.PENDING:
        return "done"
    if is_expired(login_request):
        return "expired"

    if not confirm:
        _deny(login_request, Reason.CANCELLED)
        return "denied"

    # Accounts are never made here: an unknown Telegram user registers on the site.
    account = (
        TelegramAccount.objects.select_related("user").filter(telegram_id=sender["id"]).first()
    )
    if account is None:
        _deny(login_request, Reason.NOT_REGISTERED)
        return Reason.NOT_REGISTERED
    if not account.user.is_active:
        _deny(login_request, Reason.INACTIVE)
        return Reason.INACTIVE

    # Keep the @username current; people change it.
    for field, value in _profile_fields(sender).items():
        if value:
            setattr(account, field, value)
    account.save(update_fields=["username", "first_name", "last_name"])

    login_request.status = Status.CONFIRMED
    login_request.user = account.user
    login_request.telegram_id = sender["id"]
    login_request.confirmed_at = timezone.now()
    login_request.save(update_fields=["status", "user", "telegram_id", "confirmed_at"])
    return "confirmed"


def _profile_fields(sender):
    return {
        "username": (sender.get("username") or "")[:64],
        "first_name": (sender.get("first_name") or "")[:128],
        "last_name": (sender.get("last_name") or "")[:128],
    }


def can_unlink(user) -> bool:
    """Only if the account can still be entered some other way.

    Students sign in through Telegram only (the SPA has no password form any
    more), so only staff, who have the dashboard's password login, may unlink.
    """
    return user.is_staff and bool(user.email) and user.has_usable_password()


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
