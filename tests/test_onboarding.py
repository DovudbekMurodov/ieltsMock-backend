"""Profile onboarding, usernames, the Telegram photo and merging accounts."""

from io import BytesIO, StringIO
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.accounts.tokens import issue
from apps.telegram_auth import bot
from apps.telegram_auth.models import TelegramAccount
from apps.tracking.models import TrackEntry
from apps.vocabulary.models import WordFolder

pytestmark = pytest.mark.django_db
User = get_user_model()
YEAR = timezone.now().year

COMPLETE = {
    "first_name": "Aliya",
    "last_name": "Karimova",
    "username": "aliya_k",
    "birth_year": YEAR - 19,
    "target_band": "7.0",
    "test_type": "academic",
}


@pytest.fixture
def signed_in(client, user):
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {issue(user).access_token}"
    return user


def me(client):
    return client.get(reverse("api:auth:me"))


def patch(client, **fields):
    return client.patch(reverse("api:auth:me"), fields, content_type="application/json")


# --- onboarding ------------------------------------------------------------------


def test_a_new_account_needs_onboarding(client, signed_in):
    assert me(client).json()["needs_onboarding"] is True


def test_onboarding_is_done_once_the_required_fields_are_set(client, signed_in):
    body = patch(client, **COMPLETE).json()

    assert body["needs_onboarding"] is False
    assert body["username"] == "aliya_k"
    assert body["birth_year"] == YEAR - 19
    assert body["target_band"] == "7.0"
    assert body["test_type"] == "academic"


def test_optional_fields_do_not_block_onboarding(client, signed_in):
    body = patch(client, **COMPLETE, current_band=None, exam_date=None).json()

    assert body["needs_onboarding"] is False
    assert body["current_band"] is None


def test_staff_never_get_onboarding(client, staff_user):
    client.defaults["HTTP_AUTHORIZATION"] = f"Bearer {issue(staff_user).access_token}"

    assert me(client).json()["needs_onboarding"] is False


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("birth_year", YEAR - 9),
        ("birth_year", YEAR - 81),
        ("target_band", "4.5"),
        ("target_band", "7.3"),
        ("current_band", "9.5"),
        ("test_type", "toefl"),
    ],
)
def test_profile_values_are_validated(client, signed_in, field, value):
    response = patch(client, **{field: value})

    assert response.status_code == 400
    assert field in response.json()


@pytest.mark.parametrize("value", ["ab", "a" * 21, "has space", "dash-ed", "ёж"])
def test_bad_usernames_are_refused(client, signed_in, value):
    assert patch(client, username=value).status_code == 400


def test_usernames_are_stored_lower_case_and_unique(client, signed_in):
    User.objects.create_user(email="o@example.com", password="x", username="taken_one")

    assert patch(client, username="Taken_One").status_code == 400
    assert patch(client, username="@Mine_1").json()["username"] == "mine_1"


# --- username availability --------------------------------------------------------


def check(client, value):
    return client.get(reverse("api:auth:username"), {"username": value})


def test_username_check(client, user):
    User.objects.create_user(email="o@example.com", password="x", username="taken_one")

    assert check(client, "free_one").json()["available"] is True
    taken = check(client, "TAKEN_ONE").json()
    assert taken["available"] is False
    assert taken["detail"] == "Bu username band."
    assert check(client, "no").json()["available"] is False


def test_your_own_username_counts_as_available(client, signed_in):
    patch(client, username="mine_1")

    assert check(client, "mine_1").json()["available"] is True


def test_username_check_is_throttled(client):
    codes = [check(client, f"name_{n}").status_code for n in range(31)]

    assert codes[-1] == 429


# --- the Telegram photo -------------------------------------------------------------
#
# Hermetic: the token comes from settings here (never the environment), and the
# Bot API is faked at its two network edges -- bot.call for the JSON methods and
# urllib's urlopen for the file download -- so nothing ever reaches Telegram.

TOKEN = "000:test-photo-token"


def jpeg(size=(300, 300)):
    buffer = BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(buffer, format="JPEG")
    return buffer.getvalue()


class FakeTelegram:
    """getUserProfilePhotos / getFile / the file download, with recorded calls."""

    def __init__(self):
        self.photos = [[{"file_id": "small", "width": 160}, {"file_id": "mid", "width": 640}]]
        self.file_bytes = jpeg()
        self.error = None
        self.calls = []
        self.urls = []

    def call(self, method, payload=None, **kwargs):
        self.calls.append((method, payload))
        if self.error:
            raise bot.TelegramError(f"{method}: {self.error}")
        if method == "getUserProfilePhotos":
            return {"total_count": len(self.photos), "photos": self.photos}
        if method == "getFile":
            return {"file_id": payload["file_id"], "file_path": "photos/file_1.jpg"}
        raise AssertionError(f"unexpected Bot API call {method}")

    def urlopen(self, url, timeout=None):
        self.urls.append(url)
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = self.file_bytes
        return response


@pytest.fixture
def telegram_api(settings, monkeypatch, tmp_path):
    settings.TELEGRAM_BOT_TOKEN = TOKEN
    settings.MEDIA_ROOT = tmp_path
    fake = FakeTelegram()
    monkeypatch.setattr(bot, "call", fake.call)
    monkeypatch.setattr(bot.urllib.request, "urlopen", fake.urlopen)
    return fake


@pytest.fixture
def linked(signed_in):
    TelegramAccount.objects.create(user=signed_in, telegram_id=42)
    return signed_in


def take_photo(client):
    return client.post(reverse("api:telegram:photo"))


def test_the_telegram_photo_becomes_the_avatar(client, linked, telegram_api):
    response = take_photo(client)

    assert response.status_code == 200
    assert response.json()["avatar"].endswith(".jpg")
    assert telegram_api.calls == [
        ("getUserProfilePhotos", {"user_id": 42, "limit": 1}),
        ("getFile", {"file_id": "mid"}),
    ]
    assert telegram_api.urls == [f"https://api.telegram.org/file/bot{TOKEN}/photos/file_1.jpg"]


def test_the_largest_size_within_640px_is_chosen(client, linked, telegram_api):
    telegram_api.photos = [
        [
            {"file_id": "small", "width": 160},
            {"file_id": "mid", "width": 640},
            {"file_id": "big", "width": 1280},
        ]
    ]

    take_photo(client)

    assert telegram_api.calls[1] == ("getFile", {"file_id": "mid"})


@pytest.mark.parametrize("photos", [[], [[]]])
def test_no_telegram_photo(client, linked, telegram_api, photos):
    telegram_api.photos = photos

    response = take_photo(client)

    assert response.status_code == 404
    assert response.json()["detail"] == "Telegram'da profil rasmi topilmadi."


def test_an_oversized_photo_is_refused_before_downloading(client, linked, telegram_api):
    telegram_api.photos = [[{"file_id": "huge", "width": 640, "file_size": 50 * 1024 * 1024}]]

    assert take_photo(client).status_code == 404
    assert telegram_api.urls == []


def test_a_file_that_is_not_an_image_is_refused(client, linked, telegram_api):
    telegram_api.file_bytes = b"<html>not a photo</html>"

    response = take_photo(client)

    assert response.status_code == 400


def test_the_telegram_photo_needs_a_link(client, signed_in, telegram_api):
    assert take_photo(client).status_code == 400
    assert telegram_api.calls == []


def test_without_a_bot_token_the_photo_is_unavailable(client, linked, telegram_api, settings):
    settings.TELEGRAM_BOT_TOKEN = ""

    assert take_photo(client).status_code == 503
    assert telegram_api.calls == []


def test_telegram_unreachable_is_a_clear_503_without_the_token(
    client, linked, telegram_api, caplog
):
    telegram_api.error = "URLError"

    response = take_photo(client)

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "Telegram bilan bog'lanib bo'lmadi. Keyinroq urinib ko'ring."
    )
    assert TOKEN not in caplog.text


def test_a_failed_download_is_a_503_without_the_token(
    client, linked, telegram_api, caplog, monkeypatch
):
    def unreachable(url, timeout=None):
        raise bot.urllib.error.URLError(f"cannot reach {url}")

    monkeypatch.setattr(bot.urllib.request, "urlopen", unreachable)

    response = take_photo(client)

    assert response.status_code == 503
    assert TOKEN not in caplog.text
    assert TOKEN not in response.content.decode()


# --- public names ------------------------------------------------------------------------


def test_public_folders_show_the_username_not_the_email(client, user):
    user.username = "aliya_k"
    user.save()
    folder = WordFolder.objects.create(owner=user, name="Band 7", visibility="public")

    body = client.get(reverse("api:word-folder", args=[folder.pk])).json()

    assert body["ownerName"] == "@aliya_k"
    assert "student@example.com" not in str(body)


# --- staff dashboard ---------------------------------------------------------------------


def test_the_dashboard_shows_and_filters_the_profile(client, staff_user):
    aliya = User.objects.create(
        first_name="Aliya",
        last_name="Karimova",
        username="aliya_k",
        birth_year=YEAR - 19,
        target_band="7.0",
        test_type="academic",
    )
    User.objects.create_user(
        email="g@example.com",
        password="x",
        first_name="Gulnoza",
        target_band="6.5",
        test_type="general",
    )
    client.force_login(staff_user)

    detail = client.get(reverse("dashboard:user-detail", args=[aliya.pk])).content.decode()
    assert "@aliya_k" in detail
    assert "Academic" in detail
    assert f"({YEAR - 19})" in detail

    url = reverse("dashboard:user-list")
    by_target = client.get(url, {"target": "7.0"}).content.decode()
    assert "Aliya" in by_target
    assert "Gulnoza" not in by_target
    by_type = client.get(url, {"type": "general"}).content.decode()
    assert "Gulnoza" in by_type
    assert "Aliya" not in by_type
    assert "Aliya" in client.get(url, {"q": "@aliya"}).content.decode()


# --- merging accounts ----------------------------------------------------------------------


@pytest.fixture
def pair(db):
    old = User.objects.create_user(email="old@example.com", password="pw", target_band="7.0")
    WordFolder.objects.create(owner=old, name="Old words")
    new = User(first_name="Dovud")
    new.set_unusable_password()
    new.save()
    TelegramAccount.objects.create(user=new, telegram_id=777, username="dovud")
    WordFolder.objects.create(owner=new, name="New words")
    TrackEntry.objects.create(user=new, skill="reading", date="2026-12-10", client_id="c1")
    TrackEntry.objects.create(user=old, skill="reading", date="2026-12-09", client_id="c1")
    return old, new


def merge(*args):
    out = StringIO()
    call_command("merge_users", *args, stdout=out)
    return out.getvalue()


def test_dry_run_changes_nothing(pair):
    old, new = pair

    output = merge("--from", new.pk, "--into", old.pk, "--phone", "+998916200920", "--dry-run")

    assert "vocabulary.WordFolder.owner: 1/1 moved" in output
    assert "DRY RUN" in output
    assert TelegramAccount.objects.get().user == new
    assert User.objects.get(pk=new.pk).is_active


def test_merge_moves_everything_and_deactivates_the_source(pair):
    old, new = pair

    output = merge("--from", new.pk, "--into", old.pk, "--phone", "+998916200920")

    account = TelegramAccount.objects.get()
    assert account.user == old
    assert account.phone == "+998916200920"
    assert set(old.word_folders.values_list("name", flat=True)) == {"Old words", "New words"}
    new.refresh_from_db()
    old.refresh_from_db()
    assert new.is_active is False
    assert new.username is None
    # The target keeps its own data; only gaps are filled.
    assert old.email == "old@example.com"
    assert old.has_usable_password()
    assert old.first_name == "Dovud"
    assert str(old.target_band) == "7.0"
    # The clashing track entry (same client_id) stays with the source, not deleted.
    assert "tracking.TrackEntry.user: 0/1 moved, 1 kept on source" in output
    assert TrackEntry.objects.filter(user=new).count() == 1


def test_merge_is_idempotent(pair):
    old, new = pair
    merge("--from", new.pk, "--into", old.pk)

    output = merge("--from", new.pk, "--into", old.pk)

    assert "WordFolder" not in output
    assert old.word_folders.count() == 2


def test_after_merging_the_telegram_login_lands_in_the_old_account(client, pair):
    old, new = pair
    merge("--from", new.pk, "--into", old.pk)

    assert TelegramAccount.objects.get(telegram_id=777).user_id == old.pk


def test_merge_refuses_two_different_telegrams(pair):
    old, new = pair
    TelegramAccount.objects.create(user=old, telegram_id=888)

    with pytest.raises(CommandError, match="different Telegram"):
        merge("--from", new.pk, "--into", old.pk)


def test_merge_refuses_a_phone_that_disagrees(pair):
    old, new = pair
    TelegramAccount.objects.filter(user=new).update(phone="+998901112233")

    with pytest.raises(CommandError, match="verified phone"):
        merge("--from", new.pk, "--into", old.pk, "--phone", "+998916200920")
