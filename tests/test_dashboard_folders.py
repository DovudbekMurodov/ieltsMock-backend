"""Managing content folders from the staff dashboard."""

import pytest
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.content.models import Pack, PackAccess, Test
from apps.speaking.models import SpeakingTopic
from apps.writing.models import WritingTask

pytestmark = pytest.mark.django_db

User = get_user_model()


def content_admin(email="teacher@example.com", sections=("content",)):
    from apps.accounts.models import StaffAccess

    user = User.objects.create_user(email=email, password="x", is_staff=True)
    StaffAccess.objects.create(user=user, sections=list(sections))
    return user


@pytest.fixture
def staff_client(client, db):
    client.force_login(content_admin())
    return client


@pytest.fixture
def reading(seeded_content):
    first = Pack.objects.create(slug="r-1", skill="reading", title="Pack 1", order=0)
    second = Pack.objects.create(slug="r-2", skill="reading", title="Pack 2", order=1)
    tests = list(Test.objects.filter(skill="reading").order_by("slug")[:3])
    for n, test in enumerate(tests, start=1):
        Test.objects.filter(pk=test.pk).update(pack=first, pack_position=n)
    return first, second, tests


LISTS = [
    "dashboard:test-list",
    "dashboard:listening-list",
    "dashboard:writing-list",
    "dashboard:speaking-list",
]


@pytest.mark.parametrize("name", LISTS)
def test_list_pages_are_folder_grids(staff_client, seeded_content, name):
    response = staff_client.get(reverse(name))
    assert response.status_code == 200
    assert b"Yangi papka" in response.content


def test_folder_cards_show_count_visibility_and_members(staff_client, reading):
    first, _second, _ = reading
    first.visibility = Pack.Visibility.PRIVATE
    first.save()
    PackAccess.objects.create(
        pack=first, user=User.objects.create_user(email="a@x.uz", password="x")
    )

    html = staff_client.get(reverse("dashboard:test-list")).content.decode()
    assert "Pack 1" in html and "Pack 2" in html
    assert "3 tests" in html
    assert "Yopiq" in html and "Ommaviy" in html
    assert "1 ta foydalanuvchi" in html
    assert "Papkasiz" in html  # the seeded tests outside any folder


def test_folder_grid_query_count_is_flat(staff_client, reading):
    def count():
        with CaptureQueriesContext(connection) as ctx:
            staff_client.get(reverse("dashboard:test-list"))
        return len(ctx.captured_queries)

    before = count()
    for i in range(5):
        Pack.objects.create(slug=f"extra-{i}", skill="reading", title=f"Extra {i}")
    assert count() == before


def test_folder_detail_lists_items_and_access(staff_client, reading):
    first, _, tests = reading
    html = staff_client.get(reverse("dashboard:test-folder", args=[first.pk])).content.decode()
    assert all(t.title in html for t in tests)
    assert "Preview &amp; export" in html
    assert "Ruxsat berilganlar" in html


def test_folder_detail_rejects_a_folder_of_another_skill(staff_client, reading):
    first, _, _ = reading
    url = reverse("dashboard:test-folder-listening", args=[first.pk])
    assert staff_client.get(url).status_code == 404


def test_loose_items_have_their_own_page(staff_client, reading):
    response = staff_client.get(reverse("dashboard:test-folder", args=["none"]))
    assert response.status_code == 200
    assert (
        Test.objects.filter(skill="reading", pack__isnull=True).first().slug
        in response.content.decode()
    )


def test_create_rename_and_reorder(staff_client, reading):
    _first, _second, _ = reading
    staff_client.post(
        reverse("dashboard:hx-folder-create", args=["reading"]), {"title": "Cambridge 18"}
    )
    made = Pack.objects.get(title="Cambridge 18")
    assert made.skill == "reading" and made.order == 2 and made.visibility == "public"

    staff_client.post(
        reverse("dashboard:hx-folder-rename", args=[made.pk]), {"title": "Cambridge 19"}
    )
    made.refresh_from_db()
    assert made.title == "Cambridge 19"

    staff_client.post(reverse("dashboard:hx-folder-reorder", args=[made.pk, "up"]))
    order = list(
        Pack.objects.filter(skill="reading").order_by("order").values_list("title", flat=True)
    )
    assert order == ["Pack 1", "Cambridge 19", "Pack 2"]


def test_a_folder_with_items_is_deleted_only_by_moving_them(staff_client, reading):
    first, second, tests = reading
    staff_client.post(reverse("dashboard:hx-folder-delete", args=[first.pk]))
    assert Pack.objects.filter(pk=first.pk).exists()

    staff_client.post(
        reverse("dashboard:hx-folder-delete", args=[first.pk]), {"move_to": second.pk}
    )
    assert not Pack.objects.filter(pk=first.pk).exists()
    assert set(Test.objects.filter(pack=second).values_list("pk", flat=True)) == {
        t.pk for t in tests
    }


def test_an_empty_folder_deletes_straight_away(staff_client, reading):
    _, second, _ = reading
    staff_client.post(reverse("dashboard:hx-folder-delete", args=[second.pk]))
    assert not Pack.objects.filter(pk=second.pk).exists()


def test_bulk_move_appends_to_the_target(staff_client, reading):
    _first, second, tests = reading
    staff_client.post(
        reverse("dashboard:hx-folder-items-move", args=["reading"]),
        {"items": [tests[0].pk, tests[2].pk], "target": second.pk},
    )
    moved = Test.objects.filter(pack=second).order_by("pack_position")
    assert [t.pk for t in moved] == [tests[0].pk, tests[2].pk]
    assert [t.pack_position for t in moved] == [1, 2]

    staff_client.post(
        reverse("dashboard:hx-folder-items-move", args=["reading"]),
        {"items": [tests[1].pk], "target": "none"},
    )
    assert Test.objects.get(pk=tests[1].pk).pack is None


def test_move_cannot_cross_skills(staff_client, reading):
    first, _, tests = reading
    writing = Pack.objects.create(slug="w-x", skill="writing", title="W")
    response = staff_client.post(
        reverse("dashboard:hx-folder-items-move", args=["reading"]),
        {"items": [tests[0].pk], "target": writing.pk},
    )
    assert response.status_code == 404
    assert Test.objects.get(pk=tests[0].pk).pack == first


def test_writing_and_speaking_items_move_too(staff_client, seeded_content):
    w = Pack.objects.create(slug="w-1", skill="writing", title="W")
    s = Pack.objects.create(slug="s-1", skill="speaking", title="S")
    task, topic = WritingTask.objects.first(), SpeakingTopic.objects.first()
    staff_client.post(
        reverse("dashboard:hx-folder-items-move", args=["writing"]),
        {"items": [task.pk], "target": w.pk},
    )
    staff_client.post(
        reverse("dashboard:hx-folder-items-move", args=["speaking"]),
        {"items": [topic.pk], "target": s.pk},
    )
    assert WritingTask.objects.get(pk=task.pk).pack == w
    assert SpeakingTopic.objects.get(pk=topic.pk).pack == s
    assert staff_client.get(reverse("dashboard:writing-folder", args=[w.pk])).status_code == 200
    assert staff_client.get(reverse("dashboard:speaking-folder", args=[s.pk])).status_code == 200


def test_search_finds_items_across_folders(staff_client, reading):
    _, _, tests = reading
    html = staff_client.get(
        reverse("dashboard:test-list"), {"q": tests[0].title[:6]}
    ).content.decode()
    assert tests[0].title in html
    assert "natija" in html


def test_access_panel_toggle_add_bulk_and_remove(staff_client, reading):
    first, _, _ = reading
    ali = User.objects.create_user(email="ali@example.com", password="x", first_name="Ali")
    vali = User.objects.create_user(email="Vali@Example.com", password="x")

    staff_client.post(
        reverse("dashboard:hx-folder-visibility", args=[first.pk]), {"visibility": "private"}
    )
    first.refresh_from_db()
    assert first.visibility == "private"

    results = staff_client.get(
        reverse("dashboard:hx-folder-user-search", args=[first.pk]), {"q": "ali"}
    )
    assert b"ali@example.com" in results.content

    staff_client.post(reverse("dashboard:hx-folder-access-add", args=[first.pk]), {"user": ali.pk})
    response = staff_client.post(
        reverse("dashboard:hx-folder-access-add", args=[first.pk]),
        {"emails": "vali@example.com, ali@example.com\nnobody@example.com"},
        follow=True,
    )
    assert set(first.members.values_list("email", flat=True)) == {ali.email, vali.email}
    assert "nobody@example.com" in response.content.decode()
    assert PackAccess.objects.get(pack=first, user=vali).granted_by.email == "teacher@example.com"

    # Already granted users drop out of the search.
    results = staff_client.get(
        reverse("dashboard:hx-folder-user-search", args=[first.pk]), {"q": "ali"}
    )
    assert b"ali@example.com" not in results.content

    staff_client.post(reverse("dashboard:hx-folder-access-remove", args=[first.pk, ali.pk]))
    assert list(first.members.values_list("email", flat=True)) == [vali.email]


@pytest.mark.parametrize("who", ["guest", "student"])
def test_only_staff_manage_folders(client, reading, who):
    first, _, _ = reading
    if who == "student":
        client.force_login(User.objects.create_user(email="s@x.uz", password="x"))
    url = reverse("dashboard:hx-folder-visibility", args=[first.pk])
    response = client.post(url, {"visibility": "private"})
    assert response.status_code in (302, 404)
    first.refresh_from_db()
    assert first.visibility == "public"
    assert client.get(reverse("dashboard:test-folder", args=[first.pk])).status_code in (302, 404)


def test_staff_without_the_content_section_cannot_manage_folders(client, reading):
    first, _, _ = reading
    client.force_login(content_admin(email="grader@example.com", sections=("grading",)))
    assert client.get(reverse("dashboard:test-list")).status_code == 403
    assert client.get(reverse("dashboard:test-folder", args=[first.pk])).status_code == 403
    client.post(
        reverse("dashboard:hx-folder-visibility", args=[first.pk]), {"visibility": "private"}
    )
    first.refresh_from_db()
    assert first.visibility == "public"
