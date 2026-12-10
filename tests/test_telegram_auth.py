"""Telegram passwordless sign-in: start, bot confirmation, polling, linking.

The Bot API is never reached: every outbound call goes through bot.call(),
which is replaced with a recorder.
"""

from datetime import timedelta

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from apps.telegram_auth import bot, services
from apps.telegram_auth.models import LoginRequest, TelegramAccount
from apps.telegram_auth.views import NONCE_COOKIE

User = get_user_model()
pytestmark = pytest.mark.django_db

SECRET = "hook-secret-for-tests"
TG_USER = {"id": 555001, "first_name": "Ali", "last_name": "Valiyev", "username": "ali_v"}
CHROME_WINDOWS = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)


@pytest.fixture(autouse=True)
def telegram(settings, monkeypatch):
    """Bot configured, Bot API mocked. Yields the list of calls made."""
    settings.TELEGRAM_BOT_TOKEN = "000:test-token"
    settings.TELEGRAM_BOT_USERNAME = "preppath_test_bot"
    settings.TELEGRAM_WEBHOOK_SECRET = SECRET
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

_update_ids = iter(range(1, 10_000))


def start(client, purpose="login", **extra):
    return client.post(
        reverse("api:telegram:start"),
        {"purpose": purpose},
        content_type="application/json",
        HTTP_USER_AGENT=CHROME_WINDOWS,
        **extra,
    )


def poll(client, request_id):
    return client.get(reverse("api:telegram:status", args=[request_id]))


def token_of(response):
    return response.json()["deepLink"].split("start=login_")[1]


def webhook(client, update, secret=SECRET):
    headers = {"HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN": secret} if secret is not None else {}
    return client.post(
        reverse("api:telegram-webhook"), update, content_type="application/json", **headers
    )


def bot_start(client, token, sender=TG_USER, update_id=None):
    return webhook(
        client,
        {
            "update_id": update_id or next(_update_ids),
            "message": {
                "message_id": 10,
                "from": sender,
                "chat": {"id": sender["id"], "type": "private"},
                "text": f"/start login_{token}",
            },
        },
    )


def press(client, request_id, confirm=True, sender=TG_USER, update_id=None):
    prefix = services.CALLBACK_CONFIRM if confirm else services.CALLBACK_DENY
    return webhook(
        client,
        {
            "update_id": update_id or next(_update_ids),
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


def full_login(client, sender=TG_USER):
    started = start(client).json()
    bot_start(client, started["deepLink"].split("start=login_")[1], sender=sender)
    press(client, started["requestId"], sender=sender)
    return started, poll(client, started["requestId"])


# --- configuration -----------------------------------------------------------------


def test_config_reports_enabled(client):
    assert client.get(reverse("api:telegram:config")).json() == {"enabled": True}


def test_without_a_token_the_feature_is_off(client, settings):
    settings.TELEGRAM_BOT_TOKEN = ""

    assert client.get(reverse("api:telegram:config")).json() == {"enabled": False}
    assert start(client).status_code == 503
    assert not LoginRequest.objects.exists()


# --- start -------------------------------------------------------------------------------


def test_start_returns_a_deep_link_code_and_sets_the_nonce_cookie(client):
    response = start(client)

    assert response.status_code == 201
    body = response.json()
    assert body["deepLink"].startswith("https://t.me/preppath_test_bot?start=login_")
    assert body["appLink"].startswith("tg://resolve?domain=preppath_test_bot&start=login_")
    start_param = body["deepLink"].split("start=")[1]
    assert len(start_param) <= 64
    assert len(body["confirmCode"]) == 4 and body["confirmCode"].isdigit()

    cookie = response.cookies[NONCE_COOKIE]
    assert cookie["httponly"]
    assert cookie["samesite"] == "Lax"
    assert cookie["path"] == "/api/v1/auth/telegram/"

    row = LoginRequest.objects.get(pk=body["requestId"])
    # Neither secret is stored in the clear.
    assert token_of(response) not in row.token_hash
    assert cookie.value not in row.nonce_hash
    assert row.token_hash == services.digest(token_of(response))
    assert row.status == "pending"
    assert row.user_agent == CHROME_WINDOWS


def test_link_needs_a_signed_in_user(client):
    assert start(client, purpose="link").status_code == 401


def test_unknown_purpose_is_rejected(client):
    assert start(client, purpose="hack").status_code == 400


def test_start_is_throttled(client):
    codes = [start(client).status_code for _ in range(11)]
    assert codes[:10] == [201] * 10
    assert codes[10] == 429


def test_status_is_throttled(client):
    request_id = start(client).json()["requestId"]
    codes = {poll(client, request_id).status_code for _ in range(91)}
    assert 429 in codes


def test_bot_username_comes_from_getme_when_not_configured(client, settings, telegram):
    settings.TELEGRAM_BOT_USERNAME = ""

    body = start(client).json()

    assert "preppath_test_bot" in body["deepLink"]
    assert sent(telegram, "getMe")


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


# --- the bot conversation ------------------------------------------------------------


def test_start_without_payload_sends_a_welcome_with_a_site_button(client, telegram, settings):
    settings.FRONTEND_URL = "https://mock.example.uz"
    webhook(
        client,
        {
            "update_id": next(_update_ids),
            "message": {
                "from": TG_USER,
                "chat": {"id": TG_USER["id"], "type": "private"},
                "text": "/start",
            },
        },
    )

    [message] = sent(telegram, "sendMessage")
    button = message["reply_markup"]["inline_keyboard"][0][0]
    assert button["url"] == "https://mock.example.uz"


def test_login_link_prompts_with_device_time_code_and_warning(client, telegram):
    started = start(client)

    bot_start(client, token_of(started))

    [message] = sent(telegram, "sendMessage")
    text = message["text"]
    assert "PrepPath" in text
    assert "Chrome · Windows" in text
    assert started.json()["confirmCode"] in text
    assert "Agar hozir saytda kirish tugmasini bosmagan bo'lsangiz, bekor qiling" in text
    buttons = message["reply_markup"]["inline_keyboard"][0]
    assert [b["text"] for b in buttons] == ["✅ Kirish", "❌ Bekor qilish"]
    assert LoginRequest.objects.get().telegram_id == TG_USER["id"]


def test_a_repeated_update_is_handled_once(client, telegram):
    token = token_of(start(client))

    bot_start(client, token, update_id=4242)
    bot_start(client, token, update_id=4242)

    assert len(sent(telegram, "sendMessage")) == 1


def test_an_unknown_token_gets_a_polite_refusal(client, telegram):
    bot_start(client, "x" * 43)

    [message] = sent(telegram, "sendMessage")
    assert "noto'g'ri" in message["text"]


def test_a_forwarded_link_cannot_be_confirmed_by_someone_else(client, telegram):
    started = start(client).json()
    bot_start(client, started["deepLink"].split("start=login_")[1])
    stranger = {"id": 999, "first_name": "Eve"}

    press(client, started["requestId"], sender=stranger)

    assert LoginRequest.objects.get().status == "pending"
    assert not sent(telegram, "editMessageText")


# --- confirm, poll, consume --------------------------------------------------------


def test_confirm_creates_a_user_without_email_and_logs_the_browser_in(client, telegram):
    _, response = full_login(client)

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "confirmed"
    assert body["access"]
    assert settings.REFRESH_COOKIE_NAME in response.cookies

    user = User.objects.get(telegram__telegram_id=TG_USER["id"])
    assert user.email is None
    assert user.first_name == "Ali" and user.last_name == "Valiyev"
    assert not user.has_usable_password()
    assert body["user"]["id"] == user.pk
    assert user.telegram.username == "ali_v"

    [edit] = sent(telegram, "editMessageText")
    assert edit["text"].startswith("✅ Kirdingiz")


def test_two_telegram_users_get_two_accounts_despite_no_email(client):
    full_login(client)
    full_login(client, sender={"id": 777, "first_name": "Vali"})

    assert User.objects.filter(email__isnull=True).count() == 2


def test_an_existing_linked_user_is_logged_in_not_duplicated(client):
    existing = User.objects.create_user(email="ali@example.com", password="pw-test-1234")
    TelegramAccount.objects.create(user=existing, telegram_id=TG_USER["id"], username="old")

    _, response = full_login(client)

    assert response.json()["user"]["id"] == existing.pk
    assert User.objects.count() == 1
    existing.telegram.refresh_from_db()
    assert existing.telegram.username == "ali_v"


def test_an_inactive_user_is_refused(client):
    blocked = User.objects.create_user(email="b@example.com", password="x", is_active=False)
    TelegramAccount.objects.create(user=blocked, telegram_id=TG_USER["id"])

    _, response = full_login(client)

    assert response.json() == {
        "status": "denied",
        "reason": "inactive",
        "expiresAt": response.json()["expiresAt"],
    }


def test_the_session_is_issued_exactly_once(client):
    started, first = full_login(client)

    second = poll(client, started["requestId"])

    assert first.json()["status"] == "confirmed"
    assert second.json()["status"] == "consumed"
    assert "access" not in second.json()


def test_another_browser_gets_nothing(client):
    started = start(client).json()
    bot_start(client, started["deepLink"].split("start=login_")[1])
    press(client, started["requestId"])

    from django.test import Client

    other = Client()
    response = poll(other, started["requestId"])

    assert response.status_code == 404
    assert "access" not in response.json()
    # ...and the real browser can still collect it.
    assert poll(client, started["requestId"]).json()["status"] == "confirmed"


def test_a_stolen_nonce_for_another_request_does_not_open_this_one(client):
    from django.test import Client

    victim = Client()
    victim_request = start(victim).json()["requestId"]
    start(client)  # attacker has their own, valid, nonce

    assert poll(client, victim_request).status_code == 404


def test_pending_until_confirmed(client):
    started = start(client).json()

    assert poll(client, started["requestId"]).json()["status"] == "pending"


def test_deny_is_reported_to_the_browser(client, telegram):
    started = start(client).json()
    bot_start(client, started["deepLink"].split("start=login_")[1])

    press(client, started["requestId"], confirm=False)

    body = poll(client, started["requestId"]).json()
    assert body["status"] == "denied"
    assert body["reason"] == "cancelled"
    assert "access" not in body
    [edit] = sent(telegram, "editMessageText")
    assert "Bekor" in edit["text"]
    # A later "✅" on the same message changes nothing.
    press(client, started["requestId"])
    assert LoginRequest.objects.get().status == "denied"


def test_expiry(client, telegram):
    started = start(client).json()
    LoginRequest.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    assert poll(client, started["requestId"]).json()["status"] == "expired"

    bot_start(client, started["deepLink"].split("start=login_")[1])
    press(client, started["requestId"])
    assert LoginRequest.objects.get().status == "pending"
    assert "muddati" in sent(telegram, "sendMessage")[0]["text"]


def test_a_confirmation_not_collected_in_time_expires(client):
    started = start(client).json()
    bot_start(client, started["deepLink"].split("start=login_")[1])
    press(client, started["requestId"])
    LoginRequest.objects.update(confirmed_at=timezone.now() - timedelta(minutes=3))

    body = poll(client, started["requestId"]).json()

    assert body["status"] == "expired"
    assert "access" not in body


def test_old_requests_are_purged(client):
    start(client)
    LoginRequest.objects.update(created_at=timezone.now() - timedelta(days=2))

    call_command("telegram_cleanup", verbosity=0)

    assert not LoginRequest.objects.exists()


# --- linking -----------------------------------------------------------------------


@pytest.fixture
def signed_in(client, user):
    from apps.accounts.tokens import issue

    access = str(issue(user).access_token)
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {access}"
    return user


def link_flow(client, sender=TG_USER):
    started = start(client, purpose="link").json()
    bot_start(client, started["deepLink"].split("start=login_")[1], sender=sender)
    press(client, started["requestId"], sender=sender)
    return poll(client, started["requestId"])


def test_linking_attaches_telegram_to_the_signed_in_user(client, signed_in, telegram):
    response = link_flow(client)

    body = response.json()
    assert body["status"] == "confirmed"
    assert "access" not in body  # linking does not issue a new session
    assert body["telegram"]["username"] == "ali_v"
    assert TelegramAccount.objects.get().user == signed_in
    assert "Telegram ulandi" in sent(telegram, "editMessageText")[0]["text"]

    state = client.get(reverse("api:telegram:link")).json()
    assert state["linked"] is True
    assert state["canUnlink"] is True

    # From now on the same Telegram signs into this account.
    client.defaults.pop("HTTP_AUTHORIZATION")
    _, login = full_login(client)
    assert login.json()["user"]["id"] == signed_in.pk


def test_one_telegram_maps_to_one_user(client, signed_in):
    other = User.objects.create_user(email="other@example.com", password="pw-test-1234")
    TelegramAccount.objects.create(user=other, telegram_id=TG_USER["id"])

    body = link_flow(client).json()

    assert body["status"] == "denied"
    assert body["reason"] == "already_linked"
    assert TelegramAccount.objects.get().user == other


def test_unlink_with_a_password(client, signed_in):
    TelegramAccount.objects.create(user=signed_in, telegram_id=TG_USER["id"])

    response = client.delete(reverse("api:telegram:link"))

    assert response.status_code == 200
    assert response.json()["linked"] is False
    assert not TelegramAccount.objects.exists()


def test_unlink_is_refused_when_telegram_is_the_only_way_in(client):
    _, login = full_login(client)
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {login.json()['access']}"

    assert client.get(reverse("api:telegram:link")).json()["canUnlink"] is False
    response = client.delete(reverse("api:telegram:link"))

    assert response.status_code == 400
    assert TelegramAccount.objects.exists()


# --- odds and ends ---------------------------------------------------------------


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
        (
            "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0 Mobile Safari/537.36",
            "Chrome · Android",
        ),
        ("", "Noma'lum qurilma"),
    ],
)
def test_device_summary(ua, expected):
    assert services.describe_device(ua) == expected


def test_dashboard_shows_the_linked_telegram(client, staff_user):
    student = User.objects.create_user(email="s@example.com", password="pw-test-1234")
    TelegramAccount.objects.create(user=student, telegram_id=1, username="student_tg")
    client.force_login(staff_user)

    detail = client.get(reverse("dashboard:user-detail", args=[student.pk]))
    listing = client.get(reverse("dashboard:user-list"))

    assert "@student_tg" in detail.content.decode()
    assert "@student_tg" in listing.content.decode()


def test_dashboard_lists_a_telegram_only_student(client, staff_user):
    student = User(first_name="Ali")
    student.set_unusable_password()
    student.save()
    client.force_login(staff_user)

    detail = client.get(reverse("dashboard:user-detail", args=[student.pk]))

    assert detail.status_code == 200
    assert "None" not in detail.content.decode().split("<h1", 1)[-1][:200]


def test_email_signup_still_requires_an_email(client):
    response = client.post(
        reverse("api:auth:register"),
        {"password": "pw-test-abcd-1234", "first_name": "No mail"},
        content_type="application/json",
    )

    assert response.status_code == 400
    assert not User.objects.exists()
