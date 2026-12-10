"""Folder (pack) visibility across every public content endpoint.

Four readers matter: a guest, a signed-in user on the folder's access list, a
signed-in user who is not, and staff. A private folder's items must be absent
for the second kind of reader everywhere, and 404 on direct URLs.
"""

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.content.folders import build_folders, default_folder_slug
from apps.content.models import Pack, PackAccess, Test
from apps.speaking.models import SpeakingTopic
from apps.writing.models import WritingTask

pytestmark = pytest.mark.django_db

PASSWORD = "pw-test-1234"


def auth(client, email):
    body = client.post(
        reverse("api:auth:login"),
        {"email": email, "password": PASSWORD},
        content_type="application/json",
    ).json()
    return {"HTTP_AUTHORIZATION": f"Bearer {body['access']}"}


@pytest.fixture
def granted(db):
    return get_user_model().objects.create_user(email="granted@example.com", password=PASSWORD)


@pytest.fixture
def outsider(db):
    return get_user_model().objects.create_user(email="outsider@example.com", password=PASSWORD)


@pytest.fixture
def staff(db):
    return get_user_model().objects.create_user(
        email="teacher@example.com", password=PASSWORD, is_staff=True
    )


@pytest.fixture
def folders(seeded_content, granted):
    """One private and one public folder per skill, each holding one item."""
    made = {}
    for skill in ("reading", "listening", "writing", "speaking"):
        private = Pack.objects.create(
            slug=f"{skill}-private",
            skill=skill,
            title=f"{skill} private",
            order=0,
            visibility=Pack.Visibility.PRIVATE,
        )
        public = Pack.objects.create(
            slug=f"{skill}-public", skill=skill, title=f"{skill} public", order=1
        )
        PackAccess.objects.create(pack=private, user=granted)
        if skill in ("reading", "listening"):
            first, second = Test.objects.filter(skill=skill, status="published").order_by("slug")[
                :2
            ]
        elif skill == "writing":
            first, second = WritingTask.objects.filter(status="published").order_by("slug")[:2]
        else:
            first, second = SpeakingTopic.objects.filter(status="published").order_by("slug")[:2]
        type(first).objects.filter(pk=first.pk).update(pack=private, pack_position=1)
        type(second).objects.filter(pk=second.pk).update(pack=public, pack_position=1)
        made[skill] = {"private": first.slug, "public": second.slug, "pack": private}
    return made


def headers_for(client, who, users):
    return {} if who == "guest" else auth(client, users[who].email)


LISTS = {
    "reading": ("api:test-list", {"skill": "reading"}),
    "listening": ("api:test-list", {"skill": "listening"}),
    "writing": ("api:writing-list", {}),
    "speaking": ("api:speaking-list", {}),
}
DETAILS = {
    "reading": "api:test-detail",
    "listening": "api:test-detail",
    "writing": "api:writing-detail",
    "speaking": "api:speaking-detail",
}
# who -> may they see the private folder?
READERS = [("guest", False), ("outsider", False), ("granted", True), ("staff", True)]


@pytest.mark.parametrize("skill", list(LISTS))
@pytest.mark.parametrize(("who", "sees"), READERS)
def test_lists_show_private_folders_only_to_granted_users_and_staff(
    client, folders, granted, outsider, staff, skill, who, sees
):
    name, params = LISTS[skill]
    headers = headers_for(client, who, {"granted": granted, "outsider": outsider, "staff": staff})
    body = client.get(reverse(name), params, **headers).json()
    ids = {item["id"] for item in body["results"]}

    assert folders[skill]["public"] in ids
    assert (folders[skill]["private"] in ids) is sees
    if sees:
        item = next(i for i in body["results"] if i["id"] == folders[skill]["private"])
        assert item["pack"]["visibility"] == "private"
    # Nothing about the private folder leaks into what a non-member gets.
    assert (f"{skill}-private" in str(body)) is sees


@pytest.mark.parametrize("skill", list(DETAILS))
@pytest.mark.parametrize(("who", "sees"), READERS)
def test_direct_urls_404_for_readers_outside_the_folder(
    client, folders, granted, outsider, staff, skill, who, sees
):
    headers = headers_for(client, who, {"granted": granted, "outsider": outsider, "staff": staff})
    private = client.get(reverse(DETAILS[skill], args=[folders[skill]["private"]]), **headers)
    public = client.get(reverse(DETAILS[skill], args=[folders[skill]["public"]]), **headers)

    assert public.status_code == 200
    assert private.status_code == (200 if sees else 404)


START = {
    "reading": ("api:attempts:start", "testId"),
    "writing": ("api:writing-start", "taskId"),
    "speaking": ("api:speaking-session-start", "topicId"),
}


@pytest.mark.parametrize("skill", list(START))
@pytest.mark.parametrize(("who", "sees"), READERS)
def test_starting_work_on_a_hidden_item_404s(
    client, folders, granted, outsider, staff, skill, who, sees
):
    name, field = START[skill]
    headers = headers_for(client, who, {"granted": granted, "outsider": outsider, "staff": staff})
    response = client.post(
        reverse(name),
        {field: folders[skill]["private"]},
        content_type="application/json",
        **headers,
    )
    assert response.status_code == (201 if sees else 404)


def test_an_attempt_stays_reviewable_after_its_folder_closes(client, folders, granted):
    headers = auth(client, granted.email)
    slug = folders["reading"]["private"]
    attempt_id = client.post(
        reverse("api:attempts:start"), {"testId": slug}, content_type="application/json", **headers
    ).json()["id"]
    client.post(reverse("api:attempts:submit", args=[attempt_id]), **headers)

    PackAccess.objects.filter(user=granted).delete()

    assert client.get(reverse("api:test-detail", args=[slug]), **headers).status_code == 404
    assert (
        client.get(reverse("api:attempts:review", args=[attempt_id]), **headers).status_code == 200
    )
    mine = client.get(reverse("api:attempts:mine"), **headers).json()
    assert slug in str(mine)


def test_guest_lists_are_publicly_cacheable_and_signed_in_lists_are_not(client, folders, granted):
    guest = client.get(reverse("api:test-list"), {"skill": "reading"})
    signed_in = client.get(
        reverse("api:test-list"), {"skill": "reading"}, **auth(client, granted.email)
    )

    assert guest["Cache-Control"].startswith("public")
    assert "Authorization" in guest["Vary"]
    assert "public" not in signed_in["Cache-Control"]
    assert "no-store" in signed_in["Cache-Control"]


def test_a_private_detail_is_never_publicly_cached(client, folders, granted):
    slug = folders["reading"]["private"]
    response = client.get(reverse("api:test-detail", args=[slug]), **auth(client, granted.email))
    assert response.status_code == 200
    assert "public" not in response["Cache-Control"]


@pytest.mark.parametrize("skill", list(LISTS))
def test_list_query_count_does_not_grow_with_folders_or_grants(client, folders, granted, skill):
    """The access check is a subquery inside the list query, not a query per item."""
    name, params = LISTS[skill]
    headers = auth(client, granted.email)
    client.get(reverse(name), params, **headers)  # warm up auth lookups

    def count():
        with CaptureQueriesContext(connection) as ctx:
            assert client.get(reverse(name), params, **headers).status_code == 200
        return len(ctx.captured_queries)

    count()
    before = count()
    for i in range(5):
        pack = Pack.objects.create(
            slug=f"extra-{skill}-{i}",
            skill=skill,
            title=f"Extra {i}",
            visibility=Pack.Visibility.PRIVATE,
        )
        PackAccess.objects.create(pack=pack, user=granted)
    count()  # new packs change the list memo's fingerprint: one cold rebuild
    assert count() == before
    # Warm: auth, the memo fingerprint (3 aggregates), the grants. No query per item.
    assert before <= 6


# --- building folders ---------------------------------------------------------------


def test_build_folders_files_loose_items_once(seeded_content):
    Pack.objects.create(slug="ix-r-pack-1", skill="reading", title="Pack 1", order=3)
    loose = Test.objects.filter(skill="reading", pack__isnull=True).count()
    assert loose

    dry = {r.skill: r for r in build_folders(Pack, Test, WritingTask, SpeakingTopic, dry_run=True)}
    assert dry["reading"].moved == loose
    assert not Pack.objects.filter(slug=default_folder_slug("reading")).exists()

    real = {r.skill: r for r in build_folders(Pack, Test, WritingTask, SpeakingTopic)}
    folder = Pack.objects.get(slug=default_folder_slug("reading"))
    assert real["reading"].created_default
    assert folder.order == 4  # after the existing packs
    assert folder.visibility == Pack.Visibility.PUBLIC
    assert not Test.objects.filter(pack__isnull=True).exists()
    assert not WritingTask.objects.filter(pack__isnull=True).exists()
    assert not SpeakingTopic.objects.filter(pack__isnull=True).exists()
    positions = list(Test.objects.filter(pack=folder).values_list("pack_position", flat=True))
    assert sorted(positions) == list(range(1, loose + 1))

    again = {r.skill: r for r in build_folders(Pack, Test, WritingTask, SpeakingTopic)}
    assert all(r.moved == 0 and not r.created_default for r in again.values())


def test_build_folders_command_dry_run_changes_nothing(seeded_content, capsys):
    from django.core.management import call_command

    call_command("build_content_folders", "--dry-run")
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "reading" in out
    assert Test.objects.filter(pack__isnull=True).exists()


@pytest.mark.parametrize("skill", list(LISTS))
def test_the_shared_list_memo_never_leaks_a_private_folder(
    client, folders, granted, outsider, staff, skill
):
    """The list is memoised once per worker for everyone and filtered per reader."""
    name, params = LISTS[skill]
    private = folders[skill]["private"]

    def ids(headers):
        return {i["id"] for i in client.get(reverse(name), params, **headers).json()["results"]}

    assert private in ids(auth(client, staff.email))  # builds the memo, private included
    assert private not in ids({})
    assert private not in ids(auth(client, outsider.email))
    assert private in ids(auth(client, granted.email))


def test_opening_a_folder_shows_up_on_the_next_request(client, folders):
    pack = folders["reading"]["pack"]
    slug = folders["reading"]["private"]
    url, params = LISTS["reading"]
    assert slug not in str(client.get(reverse(url), params).json())

    pack.visibility = Pack.Visibility.PUBLIC
    pack.save(update_fields=["visibility", "updated_at"])
    assert slug in str(client.get(reverse(url), params).json())
