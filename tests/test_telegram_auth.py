"""Telegram sign-in: register on the site, verify the phone in the bot, log in.

The Bot API is never reached: every outbound call goes through bot.call(),
which is replaced with a recorder.
"""

from datetime import timedelta

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.telegram_auth import bot, services
from apps.telegram_auth.models import LoginRequest, TelegramAccount
from apps.telegram_auth.views import NONCE_COOKIE

User = get_user_model()
pytestmark = pytest.mark.django_db

SECRET = "hook-secret-for-tests"
TG_USER = {"id": 555001, "first_name": "Ali", "last_name": "V", "username": "ali_v"}
PHONE = "+998901234567"
CHROME_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
FORM = {"first_name": "Aliya", "last_name": "Karimova", "email": ""}
VOLATILE = ("requestId", "confirmCode", "expiresAt")


@pytest.fixture(autouse=True)
def telegram(settings, monkeypatch):
    """Bot configured, Bot API mocked. Yields the list of calls made."""
    settings.TELEGRAM_BOT_TOKEN = "000:test-token"
    settings.TELEGRAM_BOT_USERNAME = "preppath_test_bot"
    settings.TELEGRAM_WEBHOOK_SECRET = SECRET
    settings.FRONTEND_URL = "https://mock.example.uz"
    calls = []

    def fake_call(method, payload=None, **kwargs):
        calls.append((method, payload or {}))
        if method == "getMe":
            return {"id": 1, "username": "preppath_test_bot"}
        if method == "sendMessage":
            return {"message_id": len(calls)}
        return True

    monkeypatch.setattr(bot, "call", fake_call)
    return calls


# --- helpers ---------------------------------------------------------------------

_update_ids = iter(range(1, 100_000))


def start(client, purpose="login", **body):
    return client.post(
        reverse("api:telegram:start"),
        {"purpose": purpose, **body},
        content_type="application/json",
        HTTP_USER_AGENT=CHROME_WINDOWS,
    )


def phone_login(client, phone=PHONE):
    return client.post(
        reverse("api:telegram:phone"),
        {"phone": phone},
        content_type="application/json",
        HTTP_USER_AGENT=CHROME_WINDOWS,
    )


def poll(client, request_id):
    return client.get(reverse("api:telegram:status", args=[request_id]))


def token_of(body):
    return body["deepLink"].split("start=")[1].split("_", 1)[1]


def webhook(client, update, secret=SECRET):
    headers = {"HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN": secret} if secret is not None else {}
    return client.post(
        reverse("api:telegram-webhook"), update, content_type="application/json", **headers
    )


def message(client, sender=TG_USER, update_id=None, **fields):
    return webhook(
        client,
        {
            "update_id": update_id or next(_update_ids),
            "message": {
                "message_id": 10,
                "from": sender,
                "chat": {"id": sender["id"], "type": "private"},
                **fields,
            },
        },
    )


def bot_start(client, body, sender=TG_USER, update_id=None):
    param = body["deepLink"].split("start=")[1]
    return message(client, sender, update_id, text=f"/start {param}")


def share_contact(client, sender=TG_USER, phone="998901234567", owner=None):
    contact = {"phone_number": phone, "first_name": "x", "user_id": owner or sender["id"]}
    return message(client, sender, contact=contact)


def press(client, request_id, confirm=True, sender=TG_USER):
    prefix = services.CALLBACK_CONFIRM if confirm else services.CALLBACK_DENY
    return webhook(
        client,
        {
            "update_id": next(_update_ids),
            "callback_query": {
                "id": "cb1",
                "from": sender,
                "data": f"{prefix}{request_id}",
                "message": {"message_id": 77, "chat": {"id": sender["id"], "type": "private"}},
            },
        },
    )


def sent(calls, method):
    return [payload for name, payload in calls if name == method]


def registered(telegram_id=TG_USER["id"], phone=PHONE, email="ali@example.com"):
    account_user = User.objects.create_user(email=email, password="pw-test-1234")
    return TelegramAccount.objects.create(
        user=account_user, telegram_id=telegram_id, phone=phone, username="ali_v"
    )


def register_flow(client, sender=TG_USER, form=FORM, phone="998901234567"):
    body = start(client, "register", **form).json()
    bot_start(client, body, sender=sender)
    share_contact(client, sender=sender, phone=phone)
    return body, poll(client, body["requestId"])


def deep_login(client, sender=TG_USER):
    body = start(client).json()
    bot_start(client, body, sender=sender)
    press(client, body["requestId"], sender=sender)
    return body, poll(client, body["requestId"])


# --- configuration -----------------------------------------------------------------


def test_config_reports_enabled(client):
    assert client.get(reverse("api:telegram:config")).json() == {"enabled": True}


def test_without_a_token_the_feature_is_off(client, settings):
    settings.TELEGRAM_BOT_TOKEN = ""

    assert client.get(reverse("api:telegram:config")).json() == {"enabled": False}
    assert start(client).status_code == 503
    assert phone_login(client).status_code == 503
    assert not LoginRequest.objects.exists()


# --- start ------------------------------------------------------------------------


def test_start_returns_a_deep_link_code_and_sets_the_nonce_cookie(client):
    response = start(client)

    assert response.status_code == 201
    body = response.json()
    assert body["deepLink"].startswith("https://t.me/preppath_test_bot?start=login_")
    assert body["appLink"].startswith("tg://resolve?domain=preppath_test_bot&start=login_")
    assert len(body["deepLink"].split("start=")[1]) <= 64
    assert len(body["confirmCode"]) == 4 and body["confirmCode"].isdigit()

    cookie = response.cookies[NONCE_COOKIE]
    assert cookie["httponly"]
    assert cookie["samesite"] == "Lax"
    assert cookie["path"] == "/api/v1/auth/telegram/"

    row = LoginRequest.objects.get(pk=body["requestId"])
    assert row.token_hash == services.digest(token_of(body))
    assert cookie.value not in row.nonce_hash


def test_register_uses_the_reg_prefix_and_keeps_the_form_server_side(client):
    body = start(client, "register", **FORM).json()

    assert "start=reg_" in body["deepLink"]
    assert "Aliya" not in body["deepLink"]
    assert LoginRequest.objects.get().data["form"]["first_name"] == "Aliya"


def test_register_refuses_a_malformed_email(client):
    assert start(client, "register", email="not-an-email").status_code == 400


def test_register_without_a_form_takes_the_names_from_telegram(client):
    # The site now asks only for the phone; onboarding confirms the names.
    _, login = register_flow(client, form={})

    user = User.objects.get(telegram__telegram_id=TG_USER["id"])
    assert (user.first_name, user.last_name) == ("Ali", "V")
    assert login.json()["user"]["needs_onboarding"] is True


def test_register_refuses_an_email_already_in_use(client, user):
    response = start(client, "register", first_name="A", last_name="K", email=user.email)

    assert response.status_code == 400


def test_link_needs_a_signed_in_user(client):
    assert start(client, purpose="link").status_code == 401


def test_unknown_purpose_is_rejected(client):
    assert start(client, purpose="phone").status_code == 400


def test_start_is_throttled(client):
    codes = [start(client).status_code for _ in range(11)]
    assert codes[:10] == [201] * 10
    assert codes[10] == 429


def test_status_is_throttled(client):
    request_id = start(client).json()["requestId"]
    codes = {poll(client, request_id).status_code for _ in range(91)}
    assert 429 in codes


# --- webhook security --------------------------------------------------------------


@pytest.mark.parametrize("secret", [None, "", "wrong"])
def test_webhook_rejects_a_missing_or_wrong_secret(client, secret, telegram):
    response = webhook(client, {"update_id": 1, "message": {}}, secret=secret)

    assert response.status_code == 403
    assert telegram == []


def test_webhook_is_closed_when_no_secret_is_configured(client, settings):
    settings.TELEGRAM_WEBHOOK_SECRET = ""

    assert webhook(client, {"update_id": 1}, secret="").status_code == 403


def test_webhook_ignores_unknown_updates(client, telegram):
    response = webhook(client, {"update_id": 99, "edited_message": {"text": "hi"}})

    assert response.status_code == 200
    assert telegram == []


def test_webhook_answers_200_on_garbage(client):
    response = client.post(
        reverse("api:telegram-webhook"),
        "not json",
        content_type="application/json",
        HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=SECRET,
    )
    assert response.status_code == 200


def test_a_repeated_update_is_handled_once(client, telegram):
    body = start(client, "register", **FORM).json()

    bot_start(client, body, update_id=4242)
    bot_start(client, body, update_id=4242)

    assert len(sent(telegram, "sendMessage")) == 1


def test_start_without_payload_sends_a_welcome_with_a_site_button(client, telegram):
    message(client, text="/start")

    [reply] = sent(telegram, "sendMessage")
    assert reply["reply_markup"]["inline_keyboard"][0][0]["url"] == "https://mock.example.uz"


def test_an_unknown_token_gets_a_polite_refusal(client, telegram):
    message(client, text="/start login_" + "x" * 43)

    assert "noto'g'ri" in sent(telegram, "sendMessage")[0]["text"]


# --- register ------------------------------------------------------------------------


def test_register_asks_for_the_contact_with_the_code(client, telegram):
    body = start(client, "register", **FORM).json()

    bot_start(client, body)

    [reply] = sent(telegram, "sendMessage")
    assert body["confirmCode"] in reply["text"]
    assert "Chrome · Windows" in reply["text"]
    button = reply["reply_markup"]["keyboard"][0][0]
    assert button == {"text": "📱 Raqamni yuborish", "request_contact": True}
    assert poll(client, body["requestId"]).json()["status"] == "pending"


def test_register_creates_exactly_one_user_with_the_form_names(client, telegram):
    started, response = register_flow(client)

    body = response.json()
    assert body["status"] == "confirmed"
    assert body["access"]
    assert settings.REFRESH_COOKIE_NAME in response.cookies

    user = User.objects.get()
    assert (user.first_name, user.last_name) == ("Aliya", "Karimova")
    assert user.email is None
    assert not user.has_usable_password()
    assert user.telegram.telegram_id == TG_USER["id"]
    assert user.telegram.phone == PHONE
    assert user.telegram.username == "ali_v"
    assert body["user"]["id"] == user.pk

    confirmation = sent(telegram, "sendMessage")[-1]
    assert confirmation["text"].startswith("✅ Raqam tasdiqlandi")
    assert confirmation["reply_markup"] == {"remove_keyboard": True}

    # Collecting again does not make a second account.
    assert poll(client, started["requestId"]).json()["status"] == "consumed"
    assert User.objects.count() == 1


def test_register_keeps_an_optional_email(client):
    register_flow(client, form={**FORM, "email": "Aliya@Example.com"})

    assert User.objects.get().email == "aliya@example.com"


def test_a_forwarded_contact_is_rejected(client, telegram):
    body = start(client, "register", **FORM).json()
    bot_start(client, body)

    share_contact(client, owner=999)  # someone else's contact card

    assert LoginRequest.objects.get().status == "pending"
    assert "o'zingizning raqamingizni" in sent(telegram, "sendMessage")[-1]["text"]
    assert not TelegramAccount.objects.exists()


def test_a_contact_without_a_pending_request_does_nothing(client, telegram):
    share_contact(client)

    assert "Kutilayotgan so'rov yo'q" in sent(telegram, "sendMessage")[0]["text"]
    assert not User.objects.exists()


def test_register_refuses_a_phone_that_already_has_an_account(client):
    registered(telegram_id=1, phone=PHONE)

    _, response = register_flow(client)

    assert response.json()["status"] == "denied"
    assert response.json()["reason"] == "phone_taken"
    assert User.objects.count() == 1


def test_register_refuses_a_telegram_that_already_has_an_account(client, telegram):
    registered(phone="+998935555555")

    body = start(client, "register", **FORM).json()
    bot_start(client, body)

    assert poll(client, body["requestId"]).json()["reason"] == "telegram_taken"
    assert "allaqachon ro'yxatdan o'tgan" in sent(telegram, "sendMessage")[-1]["text"]
    assert User.objects.count() == 1


def test_a_forwarded_register_link_cannot_be_used_by_someone_else(client):
    body = start(client, "register", **FORM).json()
    bot_start(client, body)
    stranger = {"id": 999, "first_name": "Eve"}

    bot_start(client, body, sender=stranger)
    share_contact(client, sender=stranger, phone="998935555555")

    assert LoginRequest.objects.get().status == "pending"
    assert not User.objects.exists()


# --- login by deep link / QR ------------------------------------------------------


def test_an_unknown_telegram_user_gets_no_account(client, telegram):
    body = start(client).json()

    bot_start(client, body)

    assert not User.objects.exists()
    assert not TelegramAccount.objects.exists()
    reply = sent(telegram, "sendMessage")[0]
    assert "Siz hali ro'yxatdan o'tmagansiz" in reply["text"]
    button = reply["reply_markup"]["inline_keyboard"][0][0]
    assert button["url"] == "https://mock.example.uz/signup"
    status = poll(client, body["requestId"]).json()
    assert (status["status"], status["reason"]) == ("denied", "not_registered")


def test_a_known_account_confirms_with_buttons_and_logs_in(client, telegram):
    account = registered()

    body = start(client).json()
    bot_start(client, body)
    prompt = sent(telegram, "sendMessage")[0]
    buttons = prompt["reply_markup"]["inline_keyboard"][0]
    assert [b["text"] for b in buttons] == ["✅ Kirish", "❌ Bekor qilish"]
    assert body["confirmCode"] in prompt["text"]
    warning = "Agar hozir saytda kirish tugmasini bosmagan bo'lsangiz, bekor qiling"
    assert warning in prompt["text"]

    press(client, body["requestId"])
    response = poll(client, body["requestId"])

    assert response.json()["status"] == "confirmed"
    assert response.json()["user"]["id"] == account.user_id
    assert sent(telegram, "editMessageText")[0]["text"].startswith("✅ Kirdingiz")
    assert User.objects.count() == 1


def test_an_account_without_a_phone_verifies_it_on_login(client, telegram):
    account = registered(phone=None)

    body = start(client).json()
    bot_start(client, body)
    assert "keyboard" in sent(telegram, "sendMessage")[0]["reply_markup"]

    share_contact(client)
    response = poll(client, body["requestId"])

    assert response.json()["status"] == "confirmed"
    account.refresh_from_db()
    assert account.phone == PHONE


def test_a_forwarded_login_link_cannot_be_confirmed_by_someone_else(client, telegram):
    registered()
    body = start(client).json()
    bot_start(client, body)

    press(client, body["requestId"], sender={"id": 999, "first_name": "Eve"})

    assert LoginRequest.objects.get().status == "pending"
    assert not sent(telegram, "editMessageText")


def test_an_inactive_user_is_refused(client):
    account = registered()
    User.objects.filter(pk=account.user_id).update(is_active=False)

    body = start(client).json()
    bot_start(client, body)

    assert poll(client, body["requestId"]).json()["reason"] == "inactive"


def test_the_session_is_issued_exactly_once(client):
    registered()
    body, first = deep_login(client)

    second = poll(client, body["requestId"])

    assert first.json()["status"] == "confirmed"
    assert second.json()["status"] == "consumed"
    assert "access" not in second.json()


def test_another_browser_gets_nothing(client):
    registered()
    body = start(client).json()
    bot_start(client, body)
    press(client, body["requestId"])

    response = poll(Client(), body["requestId"])

    assert response.status_code == 404
    assert "access" not in response.json()
    assert poll(client, body["requestId"]).json()["status"] == "confirmed"


def test_deny_is_reported_to_the_browser(client):
    registered()
    body = start(client).json()
    bot_start(client, body)

    press(client, body["requestId"], confirm=False)

    status = poll(client, body["requestId"]).json()
    assert (status["status"], status["reason"]) == ("denied", "cancelled")
    press(client, body["requestId"])
    assert LoginRequest.objects.get().status == "denied"


def test_expiry(client, telegram):
    registered()
    body = start(client).json()
    LoginRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    assert poll(client, body["requestId"]).json()["status"] == "expired"
    bot_start(client, body)
    assert "muddati" in sent(telegram, "sendMessage")[0]["text"]


def test_a_confirmation_not_collected_in_time_expires(client):
    registered()
    body = start(client).json()
    bot_start(client, body)
    press(client, body["requestId"])
    LoginRequest.objects.update(confirmed_at=timezone.now() - timedelta(minutes=3))

    assert poll(client, body["requestId"]).json()["status"] == "expired"


def test_old_requests_are_purged(client):
    start(client)
    LoginRequest.objects.update(created_at=timezone.now() - timedelta(days=2))

    call_command("telegram_cleanup", verbosity=0)

    assert not LoginRequest.objects.exists()


# --- login by phone ----------------------------------------------------------------


def test_phone_login_pushes_a_prompt_to_the_accounts_telegram(client, telegram):
    account = registered()

    response = phone_login(client, "+998 90 123-45-67")

    assert response.status_code == 201
    body = response.json()
    [prompt] = sent(telegram, "sendMessage")
    assert prompt["chat_id"] == account.telegram_id
    assert body["confirmCode"] in prompt["text"]
    assert "Tasdiqlaysizmi?" in prompt["text"]

    press(client, body["requestId"])
    result = poll(client, body["requestId"]).json()
    assert result["status"] == "confirmed"
    assert result["user"]["id"] == account.user_id


def test_phone_login_can_be_denied(client):
    registered()
    body = phone_login(client).json()

    press(client, body["requestId"], confirm=False)

    assert poll(client, body["requestId"]).json()["status"] == "denied"


def test_phone_login_only_answers_the_accounts_own_telegram(client):
    registered()
    body = phone_login(client).json()

    press(client, body["requestId"], sender={"id": 999, "first_name": "Eve"})

    assert poll(client, body["requestId"]).json()["status"] == "pending"


def test_phone_login_does_not_reveal_whether_a_number_is_registered(client, telegram):
    registered()
    other = Client()

    known = phone_login(client, PHONE)
    unknown = phone_login(other, "+998935555555")

    def stable(response):
        return {k: v for k, v in response.json().items() if k not in VOLATILE}

    assert known.status_code == unknown.status_code == 201
    assert stable(known) == stable(unknown)
    assert "Agar bu raqam ro'yxatdan o'tgan bo'lsa" in stable(unknown)["detail"]
    assert len(sent(telegram, "sendMessage")) == 1  # only the real account was prompted
    assert poll(other, unknown.json()["requestId"]).json()["status"] == "pending"


def test_phone_login_rejects_garbage(client):
    assert phone_login(client, "12").status_code == 400


def test_phone_login_is_limited_per_number():
    codes = [phone_login(Client(REMOTE_ADDR=f"10.0.0.{i}"), PHONE).status_code for i in range(4)]

    assert codes == [201, 201, 201, 429]


def test_phone_login_is_limited_per_address(client):
    codes = [phone_login(client, f"+99890000000{i}").status_code for i in range(6)]

    assert codes[:5] == [201] * 5
    assert codes[5] == 429


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+998 90 123 45 67", PHONE),
        ("998901234567", PHONE),
        ("901234567", PHONE),
        ("00998901234567", PHONE),
        ("+1 (415) 555-0100", "+14155550100"),
        ("123", None),
        ("", None),
    ],
)
def test_phone_normalisation(raw, expected):
    assert services.normalize_phone(raw) == expected


# --- linking -------------------------------------------------------------------------


@pytest.fixture
def signed_in(client, user):
    from apps.accounts.tokens import issue

    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {issue(user).access_token}"
    return user


def link_flow(client, sender=TG_USER, phone="998901234567"):
    body = start(client, purpose="link").json()
    bot_start(client, body, sender=sender)
    share_contact(client, sender=sender, phone=phone)
    return poll(client, body["requestId"])


def test_linking_adds_telegram_and_a_verified_phone(client, signed_in, telegram):
    body = link_flow(client).json()

    assert body["status"] == "confirmed"
    assert "access" not in body
    assert body["telegram"]["username"] == "ali_v"
    assert body["telegram"]["phone"] == PHONE
    account = TelegramAccount.objects.get()
    assert (account.user, account.phone) == (signed_in, PHONE)
    assert "Telegram ulandi" in sent(telegram, "sendMessage")[-1]["text"]

    # From now on the same Telegram signs into this account.
    client.defaults.pop("HTTP_AUTHORIZATION")
    _, login = deep_login(client)
    assert login.json()["user"]["id"] == signed_in.pk


def test_one_telegram_maps_to_one_user(client, signed_in):
    registered(email="other@example.com", phone="+998935555555")

    body = link_flow(client).json()

    assert (body["status"], body["reason"]) == ("denied", "already_linked")


def test_linking_refuses_someone_elses_phone(client, signed_in):
    registered(telegram_id=1, email="other@example.com")

    body = link_flow(client).json()

    assert (body["status"], body["reason"]) == ("denied", "phone_taken")


def test_staff_with_a_password_can_unlink(client, signed_in):
    signed_in.is_staff = True
    signed_in.save()
    TelegramAccount.objects.create(user=signed_in, telegram_id=TG_USER["id"])

    response = client.delete(reverse("api:telegram:link"))

    assert response.status_code == 200
    assert response.json()["linked"] is False


def test_students_cannot_unlink_even_with_a_password(client, signed_in):
    # The SPA has no password login any more: Telegram is the student's way in.
    TelegramAccount.objects.create(user=signed_in, telegram_id=TG_USER["id"])

    assert client.get(reverse("api:telegram:link")).json()["canUnlink"] is False
    assert client.delete(reverse("api:telegram:link")).status_code == 400


def test_unlink_is_refused_when_telegram_is_the_only_way_in(client):
    _, login = register_flow(client)
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {login.json()['access']}"

    assert client.get(reverse("api:telegram:link")).json()["canUnlink"] is False
    assert client.delete(reverse("api:telegram:link")).status_code == 400
    assert TelegramAccount.objects.exists()


# --- odds and ends -----------------------------------------------------------------


def test_blank_emails_do_not_collide(db):
    a = User(first_name="A", email="")
    a.set_unusable_password()
    a.save()
    b = User(first_name="B", email="")
    b.set_unusable_password()
    b.save()

    assert a.email is None and b.email is None
    assert str(a) == "A"


@pytest.mark.parametrize(
    ("ua", "expected"),
    [
        (CHROME_WINDOWS, "Chrome · Windows"),
        (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            "Safari · iPhone",
        ),
        ("", "Noma'lum qurilma"),
    ],
)
def test_device_summary(ua, expected):
    assert services.describe_device(ua) == expected


def test_dashboard_shows_telegram_and_phone_and_finds_by_phone(client, staff_user):
    account = registered()
    client.force_login(staff_user)

    detail = client.get(reverse("dashboard:user-detail", args=[account.user_id])).content
    by_phone = client.get(reverse("dashboard:user-list"), {"q": "90 123 45"}).content
    by_other = client.get(reverse("dashboard:user-list"), {"q": "93 999"}).content

    assert b"@ali_v" in detail and PHONE.encode() in detail
    assert b"ali@example.com" in by_phone
    assert b"ali@example.com" not in by_other


def test_email_signup_still_requires_an_email(client):
    response = client.post(
        reverse("api:auth:register"),
        {"password": "pw-test-abcd-1234", "first_name": "No mail"},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert not User.objects.exists()
