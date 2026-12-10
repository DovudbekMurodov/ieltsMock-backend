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


# --- the folder field on content forms -------------------------------------------


def _new_test(client, query="", **overrides):
    payload = {
        "title": "Cambridge 18 Test 1",
        "skill": "reading",
        "time_limit_minutes": 60,
        "parts": "part-1",
        "description": "",
        "difficulty": "",
        "pack": "",
    }
    return client.post(reverse("dashboard:test-create") + query, {**payload, **overrides})


def test_new_test_form_offers_only_reading_and_listening_folders(staff_client, reading):
    Pack.objects.create(slug="l-1", skill="listening", title="Volume 9")
    Pack.objects.create(slug="w-1", skill="writing", title="Focus Writing")
    html = staff_client.get(reverse("dashboard:test-create")).content.decode()
    assert 'name="pack"' in html
    assert "Pack 1" in html and "Volume 9" in html
    assert "Focus Writing" not in html
    assert "Papkasiz" in html


def test_new_test_goes_into_the_chosen_folder_last(staff_client, reading):
    first, _, tests = reading
    response = _new_test(staff_client, pack=first.pk)
    test = Test.objects.get(title="Cambridge 18 Test 1")
    assert response.status_code == 302
    assert test.pack == first
    assert test.pack_position == len(tests) + 1


def test_new_test_without_a_folder_stays_loose(staff_client, reading):
    _new_test(staff_client)
    assert Test.objects.get(title="Cambridge 18 Test 1").pack is None


def test_a_folder_of_the_other_skill_is_refused(staff_client, reading):
    listening = Pack.objects.create(slug="l-1", skill="listening", title="Volume 9")
    response = _new_test(staff_client, pack=listening.pk)
    assert response.status_code == 200
    assert "boshqa bo" in response.content.decode()
    assert not Test.objects.filter(title="Cambridge 18 Test 1").exists()


def test_a_writing_folder_is_not_a_choice_for_a_test(staff_client, reading):
    writing = Pack.objects.create(slug="w-1", skill="writing", title="Focus Writing")
    response = _new_test(staff_client, pack=writing.pk)
    assert response.status_code == 200
    assert not Test.objects.filter(title="Cambridge 18 Test 1").exists()


def test_new_test_inside_a_folder_is_prefilled(staff_client, reading):
    first, _, _ = reading
    html = staff_client.get(
        reverse("dashboard:test-create") + f"?folder={first.pk}"
    ).content.decode()
    assert f'name="pack" value="{first.pk}"' in html
    assert "Goes into" in html
    # Cancel goes back to the folder, not the grid.
    assert f'href="{reverse("dashboard:test-folder", args=[first.pk])}"' in html


def test_new_listening_test_from_its_folder(staff_client, seeded_content):
    volume = Pack.objects.create(slug="l-1", skill="listening", title="Volume 9")
    html = staff_client.get(
        reverse("dashboard:test-create") + f"?folder={volume.pk}"
    ).content.decode()
    assert '<option value="listening" selected>' in html

    _new_test(staff_client, f"?folder={volume.pk}", skill="listening", pack=volume.pk)
    test = Test.objects.get(title="Cambridge 18 Test 1")
    assert (test.skill, test.pack) == ("listening", volume)

    edit = staff_client.get(reverse("dashboard:test-edit", args=[test.pk])).content.decode()
    assert f'href="{reverse("dashboard:test-folder-listening", args=[volume.pk])}"' in edit


def test_folder_detail_has_a_new_button_for_that_folder(staff_client, reading):
    first, _, _ = reading
    html = staff_client.get(reverse("dashboard:test-folder", args=[first.pk])).content.decode()
    assert f"{reverse('dashboard:test-create')}?skill=reading&amp;folder={first.pk}" in html


def test_test_settings_move_a_test_between_folders(staff_client, reading):
    _first, second, tests = reading
    test = tests[0]
    url = reverse("dashboard:hx-test-meta", args=[test.pk])
    base = {
        "title": test.title,
        "skill": "reading",
        "time_limit_minutes": 60,
        "description": "",
        "difficulty": "",
        "version": test.version,
    }
    response = staff_client.post(url, {**base, "pack": second.pk})
    assert response.status_code == 204
    assert '"test-version"' in response["HX-Trigger"]
    test.refresh_from_db()
    assert (test.pack, test.pack_position) == (second, 1)

    # A save that doesn't send the field leaves the folder alone.
    staff_client.post(url, {**base, "version": test.version, "title": "Renamed"})
    test.refresh_from_db()
    assert (test.title, test.pack) == ("Renamed", second)

    # Papkasiz.
    staff_client.post(url, {**base, "version": test.version, "pack": ""})
    test.refresh_from_db()
    assert (test.pack, test.pack_position) == (None, None)


def test_switching_a_test_to_listening_cannot_keep_a_reading_folder(staff_client, reading):
    first, _, tests = reading
    test = tests[0]
    response = staff_client.post(
        reverse("dashboard:hx-test-meta", args=[test.pk]),
        {
            "title": test.title,
            "skill": "listening",
            "time_limit_minutes": 60,
            "version": test.version,
        },
    )
    assert response.status_code == 400
    test.refresh_from_db()
    assert (test.skill, test.pack) == ("reading", first)


WRITING = {
    "slug": "new-task",
    "task_number": 2,
    "type": "agree_disagree",
    "prompt": "Discuss.",
    "suggested_time_minutes": 40,
    "target_words": 250,
    "status": "draft",
    "reveal_policy": "always",
}


def test_new_writing_task_into_a_folder(staff_client, seeded_content):
    focus = Pack.objects.create(slug="w-1", skill="writing", title="Focus Writing")
    page = staff_client.get(reverse("dashboard:writing-create") + f"?folder={focus.pk}")
    assert f'name="pack" value="{focus.pk}"' in page.content.decode()
    assert reverse("dashboard:writing-folder", args=[focus.pk]) in page.content.decode()

    staff_client.post(reverse("dashboard:writing-create"), {**WRITING, "pack": focus.pk})
    task = WritingTask.objects.get(slug="new-task")
    assert (task.pack, task.pack_position) == (focus, 1)

    edit = staff_client.get(reverse("dashboard:writing-edit", args=[task.slug])).content.decode()
    assert reverse("dashboard:writing-folder", args=[focus.pk]) in edit


def test_writing_refuses_a_speaking_folder(staff_client, seeded_content):
    talk = Pack.objects.create(slug="s-1", skill="speaking", title="Pack 1")
    response = staff_client.post(reverse("dashboard:writing-create"), {**WRITING, "pack": talk.pk})
    assert response.status_code == 200
    assert not WritingTask.objects.filter(slug="new-task").exists()


def test_new_speaking_topic_into_a_folder_and_moved_later(staff_client, seeded_content):
    one = Pack.objects.create(slug="s-1", skill="speaking", title="Pack 1")
    two = Pack.objects.create(slug="s-2", skill="speaking", title="Pack 2")
    staff_client.post(
        reverse("dashboard:speaking-create"),
        {"title": "Music", "slug": "music", "order": 9, "status": "draft", "pack": one.pk},
    )
    topic = SpeakingTopic.objects.get(slug="music")
    assert topic.pack == one

    staff_client.post(
        reverse("dashboard:hx-speaking-meta", args=[topic.slug]),
        {"title": "Music", "slug": "music", "order": 9, "status": "draft", "pack": two.pk},
    )
    topic.refresh_from_db()
    assert (topic.pack, topic.pack_position) == (two, 1)


def test_staff_without_content_cannot_create_into_a_folder(client, reading):
    first, _, _ = reading
    client.force_login(content_admin(email="grader@example.com", sections=("grading",)))
    assert client.get(reverse("dashboard:test-create") + f"?folder={first.pk}").status_code == 403
    response = _new_test(client, pack=first.pk)
    assert response.status_code == 403
    assert not Test.objects.filter(title="Cambridge 18 Test 1").exists()


def test_picker_creates_a_folder_in_place(staff_client, seeded_content):
    response = staff_client.post(
        reverse("dashboard:hx-folder-create", args=["writing"]),
        {"title": "Cambridge 19"},
        HTTP_ACCEPT="application/json",
    )
    assert response.status_code == 201
    body = response.json()
    assert body["title"] == "Cambridge 19" and body["skill"] == "writing"
    assert Pack.objects.get(pk=body["id"]).skill == "writing"


def test_bulk_move_and_delete_use_the_searchable_picker(staff_client, reading):
    first, _, _ = reading
    html = staff_client.get(reverse("dashboard:test-folder", args=[first.pk])).content.decode()
    assert html.count("folderPicker(") == 2  # move bar + delete
    assert 'name="target"' in html and 'name="move_to"' in html
    assert "<select" not in html.split("move-form")[1].split("</form>")[0]


# --- the picker's own filter (static/dashboard/folder-picker.js) -------------------

PICKER_JS = (
    __import__("pathlib").Path(__file__).resolve().parent.parent
    / "static/dashboard/folder-picker.js"
)


def _run_filter(options, query):
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    script = (
        "const vm=require('vm');const fs=require('fs');"
        "const ctx={window:{},document:{addEventListener(){}}};vm.createContext(ctx);"
        f"vm.runInContext(fs.readFileSync({json.dumps(str(PICKER_JS))},'utf8'),ctx);"
        f"const out=ctx.window.filterFolders({json.dumps(options)},{json.dumps(query)});"
        "process.stdout.write(JSON.stringify(out.map(o=>o.title)))"
    )
    # Our own file and a script built here: nothing untrusted reaches node.
    result = subprocess.run(  # noqa: S603
        [node, "-e", script], capture_output=True, text=True, check=True
    )
    return json.loads(result.stdout)


FOLDERS = [
    {"id": "1", "title": "Focus Writing 01.06 - 08.06", "skill": "writing"},
    {"id": "2", "title": "Boshqa topshiriqlar", "skill": "writing"},
    {"id": "3", "title": "O‘zbekcha to'plam", "skill": "writing"},
    {"id": "4", "title": "IELTS Prediction", "skill": "writing"},
    {"id": "5", "title": "Prediction Focus", "skill": "writing"},
]


def test_picker_filter_is_case_and_apostrophe_blind():
    assert _run_filter(FOLDERS, "BOSHQA") == ["Boshqa topshiriqlar"]
    assert _run_filter(FOLDERS, "o'zbekcha") == ["O‘zbekcha to'plam"]
    assert _run_filter(FOLDERS, "ozbekcha toplam") == ["O‘zbekcha to'plam"]
    assert _run_filter(FOLDERS, "oʻzbek") == ["O‘zbekcha to'plam"]


def test_picker_filter_needs_every_word_and_ranks_prefixes_first():
    assert _run_filter(FOLDERS, "01.06") == ["Focus Writing 01.06 - 08.06"]
    assert _run_filter(FOLDERS, "prediction") == ["Prediction Focus", "IELTS Prediction"]
    assert _run_filter(FOLDERS, "focus prediction") == ["Prediction Focus"]
    assert _run_filter(FOLDERS, "nothing here") == []
    assert len(_run_filter(FOLDERS, "  ")) == len(FOLDERS)


def test_choosing_a_folder_shows_in_the_activity_log(staff_client, reading):
    from apps.accounts.models import StaffAuditAction, StaffAuditEvent

    first, second, tests = reading
    _new_test(staff_client, pack=second.pk)
    created = Test.objects.get(title="Cambridge 18 Test 1")
    entry = StaffAuditEvent.objects.get(
        action=StaffAuditAction.CREATED, object_type="content.Test", object_id=str(created.pk)
    )
    assert entry.actor.email == "teacher@example.com"

    test = tests[0]
    staff_client.post(
        reverse("dashboard:hx-test-meta", args=[test.pk]),
        {
            "title": test.title,
            "skill": "reading",
            "time_limit_minutes": 60,
            "version": test.version,
            "pack": second.pk,
        },
    )
    moved = StaffAuditEvent.objects.get(
        action=StaffAuditAction.UPDATED, object_type="content.Test", object_id=str(test.pk)
    )
    assert moved.changes["fields"]["pack"] == [
        f"Pack 1 (#{first.pk})",
        f"Pack 2 (#{second.pk})",
    ]
