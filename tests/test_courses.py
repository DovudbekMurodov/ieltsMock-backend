"""EnglishUp teacher course: access, stage order, marking, blocking, panel."""

import csv
import io
import json
import random

import pytest
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.urls import reverse
from rest_framework.test import APIClient

from apps.courses import grading
from apps.courses.exercises import blank_out, build_set
from apps.courses.importing import CourseImportError, import_course
from apps.courses.models import (
    BlockEvent,
    Enrollment,
    ExerciseSet,
    Level,
    Question,
    Stage,
    Unit,
    UnitProgress,
    Word,
)

pytestmark = pytest.mark.django_db
User = get_user_model()

# --- fixtures --------------------------------------------------------------------


def make_unit(order):
    return {
        "order": order,
        "topic": f"Topic {order}",
        "topic_uz": f"Mavzu {order}",
        "reading": {
            "title": f"Reading {order}",
            "paragraphs": ["Halima makes breakfast for nine people.", "She rests on Sunday."],
            "tfng": [{"prompt": f"TF {i}", "answer": ["T", "F", "NG"][i % 3]} for i in range(6)],
            "gap": [{"prompt": f"Gap {i} ___", "answers": ["nine", "9"]} for i in range(5)],
            "mc": [
                {"prompt": f"MC {i}", "options": ["alpha", "beta", "gamma"], "answer": 1}
                for i in range(5)
            ],
        },
        "words": [
            {
                "en": f"word{i}",
                "uz": f"so'z{i}",
                "ru": f"slovo{i}",
                "synonym": f"syn{i}",
                "example": f"I like word{i} a lot.",
            }
            for i in range(10)
        ],
        "listening": {
            "title": "Camp booking",
            "intro_uz": "Lager",
            "form_title": "Form",
            "lines": [
                {"speaker": "F", "text": "Hello"},
                {"speaker": "M", "text": "She is eleven."},
            ],
            "items": [{"label": f"Item {i}: ___", "answers": ["eleven", "11"]} for i in range(10)],
        },
    }


DOCUMENT = {"level": "A2", "title": "Elementary", "units": [make_unit(1), make_unit(2)]}


@pytest.fixture
def course(db):
    level, _ = import_course(json.loads(json.dumps(DOCUMENT)))
    return level


@pytest.fixture
def student(db, course):
    user = User.objects.create_user(
        email="kid@example.com", password="pw-test-1234", first_name="Ali"
    )
    Enrollment.objects.create(user=user, level=course)
    return user


@pytest.fixture
def api(student):
    client = APIClient()
    client.force_authenticate(student)
    return client


@pytest.fixture
def staff_client(client):
    staff = User.objects.create_user(
        email="teacher@example.com", password="pw-test-1234", is_staff=True, is_superuser=True
    )
    client.force_login(staff)
    return client


def url(name, order=None):
    if order is None:
        return reverse(f"api:{name}")
    return reverse(f"api:{name}", kwargs={"order": order})


def right_reading_answers(unit):
    out = {}
    for q in unit.questions.all():
        out[str(q.id)] = q.answer[0] if q.kind == "gap" else q.answer
    return out


def pass_exercises(api, order):
    body = api.get(url("course-exercises", order)).json()
    key = ExerciseSet.objects.get(pk=body["setId"]).key
    return api.post(
        url("course-exercises", order), {"setId": body["setId"], "answers": key}, format="json"
    )


def finish_unit(api, order):
    unit = Unit.objects.get(order=order)
    api.post(url("course-unit-start", order))
    api.post(url("course-reading", order), {"answers": right_reading_answers(unit)}, format="json")
    api.post(url("course-words-done", order))
    pass_exercises(api, order)
    answers = {str(i.id): "eleven" for i in unit.listening.items.all()}
    return api.post(url("course-listening", order), {"answers": answers}, format="json")


# --- grading (pure) --------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "accepted", "expected"),
    [
        ("  Nine. ", ["nine", "9"], True),
        ("9", ["nine", "9"], True),
        ("NINE!", ["nine"], True),
        ("o’clock", ["oclock"], True),
        ("$15", ["15"], True),
        ("ten", ["nine"], False),
        ("", ["nine"], False),
        (None, ["nine"], False),
    ],
)
def test_gap_matching_ignores_case_spaces_and_punctuation(given, accepted, expected):
    assert grading.gap_correct(given, accepted) is expected


@pytest.mark.parametrize(
    ("given", "expected"), [("T", True), ("true", True), ("F", False), ("NG", False), (None, False)]
)
def test_tfng_marking(given, expected):
    assert grading.mark_question("tfng", "T", given) is expected


def test_mc_marking_uses_the_option_index():
    assert grading.mark_question("mc", 1, 1)
    assert grading.mark_question("mc", 1, "1")
    assert not grading.mark_question("mc", 1, 2)
    assert not grading.mark_question("mc", 1, True)


def test_the_exercise_gate_is_29_of_30():
    assert not grading.passed(28, 30)
    assert grading.passed(29, 30)
    assert grading.passed(30, 30)


def test_exercise_sets_have_30_questions_with_a_separate_key():
    words = [
        {"en": f"w{i}", "uz": f"u{i}", "synonym": f"s{i}", "example": f"I w{i}s it."}
        for i in range(10)
    ]
    questions, key = build_set(words, random.Random(7))  # noqa: S311
    assert len(questions) == 30
    assert {q["kind"] for q in questions} == {"translate", "synonym", "gap"}
    assert all(len(q["options"]) == 3 for q in questions)
    assert set(key) == {q["id"] for q in questions}
    assert all("answer" not in q for q in questions)


def test_blank_out_handles_simple_inflections():
    assert blank_out("A new bridge connects the two cities.", "connect") == (
        "A new bridge ___ the two cities."
    )
    assert blank_out("Nothing here.", "zebra") == "Nothing here. (___)"


# --- import ----------------------------------------------------------------------


def test_import_is_idempotent(course):
    import_course(json.loads(json.dumps(DOCUMENT)))
    assert Unit.objects.filter(level=course).count() == 2
    assert Question.objects.filter(unit__level=course).count() == 32
    assert Word.objects.filter(unit__level=course).count() == 20


def test_import_rejects_a_broken_document(db):
    broken = json.loads(json.dumps(DOCUMENT))
    broken["units"][0]["reading"]["tfng"][0]["answer"] = "yes"
    with pytest.raises(CourseImportError):
        import_course(broken)


def test_import_command(tmp_path, db):
    path = tmp_path / "content.json"
    path.write_text(json.dumps(DOCUMENT), encoding="utf-8")
    call_command("import_course_content", str(path), verbosity=0)
    assert Unit.objects.filter(level__code="A2").count() == 2


def test_levels_are_seeded_with_only_a2_active(db):
    assert dict(Level.objects.values_list("code", "is_active")) == {
        "A1": False,
        "A2": True,
        "B1": False,
    }


# --- access ----------------------------------------------------------------------


def test_users_without_enrolment_are_refused(course, user):
    client = APIClient()
    client.force_authenticate(user)
    response = client.get(url("course-overview"))
    assert response.status_code == 403
    assert response.json()["code"] == "not_enrolled"


def test_anonymous_visitors_are_refused(course):
    assert APIClient().get(url("course-overview")).status_code == 401


def test_inactive_enrolment_is_refused(api, student):
    Enrollment.objects.filter(user=student).update(is_active=False)
    assert api.get(url("course-overview")).status_code == 403


def test_user_payload_says_whether_the_course_is_on(api, student):
    body = api.get(reverse("api:auth:me")).json()
    assert body["course"] == {"level": "A2", "title": "Elementary", "focusMode": True}
    Enrollment.objects.filter(user=student).update(is_active=False)
    assert api.get(reverse("api:auth:me")).json()["course"] is None


def test_overview_lists_units_with_only_the_first_open(api):
    body = api.get(url("course-overview")).json()
    assert body["level"]["code"] == "A2"
    assert [u["state"] for u in body["units"]] == ["new", "locked"]


# --- no answers before submission ------------------------------------------------


def test_unit_payload_carries_no_answers(api, course):
    api.post(url("course-unit-start", 1))
    raw = api.get(url("course-unit", 1)).content.decode()
    body = json.loads(raw)
    assert body["readingResult"] is None
    assert body["words"] is None and body["listening"] is None
    for q in body["reading"]["questions"]:
        assert "answer" not in q and "answers" not in q
    assert '"nine"' not in raw and "rightAnswer" not in raw


def test_listening_answers_and_script_are_hidden_until_needed(api, course):
    unit = Unit.objects.get(order=1)
    api.post(url("course-unit-start", 1))
    api.post(url("course-reading", 1), {"answers": right_reading_answers(unit)}, format="json")
    api.post(url("course-words-done", 1))
    pass_exercises(api, 1)
    raw = api.get(url("course-unit", 1)).content.decode()
    body = json.loads(raw)
    assert body["listening"]["items"][0]["label"] == "Item 0: ___"
    assert "eleven" not in raw
    assert body["listening"]["playsUsed"] == 0


# --- stage and unit order --------------------------------------------------------


def test_a_locked_unit_cannot_be_opened_or_started(api):
    assert api.get(url("course-unit", 2)).json()["code"] == "unit_locked"
    assert api.post(url("course-unit-start", 2)).status_code == 403


def test_stages_must_be_done_in_order(api):
    assert api.post(url("course-words-done", 1)).json()["code"] == "not_started"
    api.post(url("course-unit-start", 1))
    assert api.post(url("course-words-done", 1)).json()["code"] == "wrong_stage"
    assert api.get(url("course-exercises", 1)).json()["code"] == "wrong_stage"
    assert api.post(url("course-listening-play", 1)).json()["code"] == "wrong_stage"


def test_reading_is_marked_on_the_server_and_accepted_once(api):
    unit = Unit.objects.get(order=1)
    api.post(url("course-unit-start", 1))
    answers = right_reading_answers(unit)
    first_gap = unit.questions.filter(kind="gap").first()
    answers[str(first_gap.id)] = "wrong"
    response = api.post(url("course-reading", 1), {"answers": answers}, format="json")
    assert response.status_code == 200
    body = response.json()
    assert (body["score"], body["max"]) == (15, 16)
    wrong = next(r for r in body["results"] if r["id"] == first_gap.id)
    assert wrong["correct"] is False and wrong["rightAnswer"] == ["nine", "9"]

    again = api.post(url("course-reading", 1), {"answers": answers}, format="json")
    assert again.json()["code"] == "already_submitted"

    detail = api.get(url("course-unit", 1)).json()
    assert detail["stage"] == "words"
    assert detail["readingResult"]["score"] == 15
    assert len(detail["words"]) == 10


def test_28_of_30_does_not_open_listening_and_29_does(api):
    unit = Unit.objects.get(order=1)
    api.post(url("course-unit-start", 1))
    api.post(url("course-reading", 1), {"answers": right_reading_answers(unit)}, format="json")
    api.post(url("course-words-done", 1))

    def submit(wrong):
        body = api.get(url("course-exercises", 1)).json()
        key = dict(ExerciseSet.objects.get(pk=body["setId"]).key)
        for qid in list(key)[:wrong]:
            key[qid] = (key[qid] + 1) % 3
        return api.post(
            url("course-exercises", 1), {"setId": body["setId"], "answers": key}, format="json"
        ).json()

    first = submit(2)
    assert (first["score"], first["passed"]) == (28, False)
    assert UnitProgress.objects.get(unit=unit).stage == Stage.EXERCISES

    second = submit(1)
    assert (second["score"], second["passed"], second["tries"], second["best"]) == (
        29,
        True,
        2,
        29,
    )
    assert UnitProgress.objects.get(unit=unit).stage == Stage.LISTENING


def test_an_exercise_set_is_single_use(api):
    unit = Unit.objects.get(order=1)
    api.post(url("course-unit-start", 1))
    api.post(url("course-reading", 1), {"answers": right_reading_answers(unit)}, format="json")
    api.post(url("course-words-done", 1))
    body = api.get(url("course-exercises", 1)).json()
    payload = {"setId": body["setId"], "answers": {}}
    api.post(url("course-exercises", 1), payload, format="json")
    again = api.post(url("course-exercises", 1), payload, format="json")
    assert again.json()["code"] == "already_submitted"


def test_listening_plays_twice_then_refuses(api):
    unit = Unit.objects.get(order=1)
    api.post(url("course-unit-start", 1))
    api.post(url("course-reading", 1), {"answers": right_reading_answers(unit)}, format="json")
    api.post(url("course-words-done", 1))
    pass_exercises(api, 1)

    first = api.post(url("course-listening-play", 1)).json()
    assert first["playsUsed"] == 1 and first["audioUrl"] is None
    assert first["lines"][1]["text"] == "She is eleven."
    assert api.post(url("course-listening-play", 1)).json()["playsUsed"] == 2
    assert api.post(url("course-listening-play", 1)).json()["code"] == "no_plays_left"


def test_finishing_a_unit_opens_the_next(api):
    response = finish_unit(api, 1)
    body = response.json()
    assert (body["score"], body["max"], body["nextUnit"]) == (10, 10, 2)
    assert body["transcript"][0] == {"speaker": "F", "text": "Hello"}

    overview = api.get(url("course-overview")).json()
    assert [u["state"] for u in overview["units"]] == ["done", "new"]
    assert overview["completed"] == 1
    assert api.get(url("course-unit", 2)).status_code == 200


# --- blocking --------------------------------------------------------------------


def test_a_blocked_student_cannot_submit_anything(api, student):
    api.post(url("course-unit-start", 1))
    response = api.post(
        url("course-block"), {"unit": 1, "stage": "reading", "reason": "tab"}, format="json"
    )
    assert response.json()["status"] == "blocked"

    unit = Unit.objects.get(order=1)
    blocked = api.post(
        url("course-reading", 1), {"answers": right_reading_answers(unit)}, format="json"
    )
    assert blocked.status_code == 423
    assert blocked.json()["code"] == "blocked"
    assert UnitProgress.objects.get(unit=unit).stage == Stage.READING

    status = api.get(url("course-status")).json()
    assert status["status"] == "blocked"
    assert status["blockedWhere"]["unit"] == 1


def test_a_second_block_signal_is_not_a_second_leave(api, student):
    api.post(url("course-block"), {"reason": "window"}, format="json")
    api.post(url("course-block"), {"reason": "tab"}, format="json")
    enrollment = Enrollment.objects.get(user=student)
    assert enrollment.leaves_count == 1
    assert BlockEvent.objects.filter(user=student).count() == 1


def test_students_cannot_unblock_themselves(api, student):
    api.post(url("course-block"), {"reason": "tab"}, format="json")
    response = api.post(reverse("dashboard:course-unblock", kwargs={"pk": student.pk}))
    # Not staff: the dashboard does not admit it exists.
    assert response.status_code in (302, 404)
    assert Enrollment.objects.get(user=student).is_blocked


def test_the_teacher_unblocks_and_the_student_carries_on(api, student, staff_client):
    api.post(url("course-unit-start", 1))
    api.post(url("course-block"), {"unit": 1, "stage": "reading"}, format="json")

    response = staff_client.post(reverse("dashboard:course-unblock", kwargs={"pk": student.pk}))
    assert response.status_code == 302
    assert api.get(url("course-status")).json() == {"status": "active", "blockedWhere": None}
    assert BlockEvent.objects.get(user=student).unblocked_at is not None

    unit = Unit.objects.get(order=1)
    ok = api.post(url("course-reading", 1), {"answers": right_reading_answers(unit)}, format="json")
    assert ok.status_code == 200


def test_status_is_a_heartbeat(api, student):
    api.get(url("course-status") + "?doing=U1%20reading")
    enrollment = Enrollment.objects.get(user=student)
    assert enrollment.last_seen is not None
    assert enrollment.doing == "U1 reading"


# --- dashboard -------------------------------------------------------------------


COURSE_PAGES = ["dashboard:course-panel", "dashboard:course-live", "dashboard:course-import"]


@pytest.mark.parametrize("name", COURSE_PAGES)
def test_course_pages_are_staff_only(client, user, name):
    client.force_login(user)
    assert client.get(reverse(name)).status_code == 404


@pytest.mark.parametrize("name", COURSE_PAGES)
def test_course_pages_render_for_staff(staff_client, student, name):
    assert staff_client.get(reverse(name)).status_code == 200


def test_staff_enrol_a_student_from_their_page(staff_client, course, user):
    page = staff_client.get(reverse("dashboard:user-detail", kwargs={"pk": user.pk}))
    assert b"Kursga ruxsat" in page.content

    response = staff_client.post(
        reverse("dashboard:course-access", kwargs={"pk": user.pk}),
        {"enabled": "on", "level": "A2", "focus_mode": "on"},
    )
    assert response.status_code == 200
    enrollment = Enrollment.objects.get(user=user)
    assert enrollment.is_active and enrollment.focus_mode and enrollment.level == course

    staff_client.post(reverse("dashboard:course-access", kwargs={"pk": user.pk}), {"level": "A2"})
    enrollment.refresh_from_db()
    assert not enrollment.is_active


def test_the_panel_lists_blocked_students(staff_client, api, student):
    api.post(
        url("course-block"), {"unit": 1, "stage": "reading", "reason": "window"}, format="json"
    )
    html = staff_client.get(reverse("dashboard:course-live")).content.decode()
    assert 'data-blocked-count="1"' in html
    assert "Ali" in html and "boshqa oynaga" in html


def test_the_journal_shows_scores(staff_client, api, student):
    finish_unit(api, 1)
    html = staff_client.get(reverse("dashboard:course-panel")).content.decode()
    assert "16/16" in html and "30/30 · 1x" in html and "10/10" in html
    page = staff_client.get(reverse("dashboard:course-student", kwargs={"pk": student.pk}))
    assert page.status_code == 200


def test_csv_export_starts_with_a_bom(staff_client, api, student):
    finish_unit(api, 1)
    response = staff_client.get(reverse("dashboard:course-export") + "?level=A2")
    text = response.content.decode("utf-8")
    assert text.startswith("﻿")
    assert "kid@example.com" in text
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    header, row = rows[0], rows[1]
    record = dict(zip(header, row, strict=True))
    # Plain numbers: Excel would turn "9/10" into a date.
    assert record["U1 reading"] == "16"
    assert record["U1 words best"] == "30"
    assert record["U1 listening"] == "10"
    assert record["Reading max"] == "16"
    assert "/" not in "".join(row[3:])


def test_csv_export_neutralises_formula_names(staff_client, student):
    student.first_name = "=HYPERLINK(1)"
    student.last_name = ""
    student.save()
    text = staff_client.get(reverse("dashboard:course-export")).content.decode("utf-8")
    assert "'=HYPERLINK(1)" in text


def test_reset_password_issues_a_new_one(staff_client, student):
    response = staff_client.post(
        reverse("dashboard:course-reset-password", kwargs={"pk": student.pk}), follow=True
    )
    student.refresh_from_db()
    assert not student.check_password("pw-test-1234")
    assert "vaqtinchalik parol" in response.content.decode()


def test_reset_progress_and_revoke(staff_client, api, student):
    finish_unit(api, 1)
    staff_client.post(reverse("dashboard:course-reset-progress", kwargs={"pk": student.pk}))
    assert not UnitProgress.objects.filter(user=student).exists()
    staff_client.post(reverse("dashboard:course-revoke", kwargs={"pk": student.pk}))
    assert not Enrollment.objects.get(user=student).is_active


def test_dashboard_import_page(staff_client, db):
    from django.core.files.uploadedfile import SimpleUploadedFile

    upload = SimpleUploadedFile("c.json", json.dumps(DOCUMENT).encode(), "application/json")
    response = staff_client.post(reverse("dashboard:course-import"), {"file": upload})
    assert response.status_code == 302
    assert Unit.objects.filter(level__code="A2").count() == 2


def test_ticking_access_defaults_to_an_open_level(staff_client, course, user):
    page = staff_client.get(reverse("dashboard:user-detail", kwargs={"pk": user.pk}))
    html = page.content.decode()
    # A1 comes first in the list but is closed; A2 must be the one preselected.
    assert '<option value="A2" selected' in " ".join(html.split())
    assert '<option value="A1" disabled' in " ".join(html.split())


def test_a_closed_level_cannot_be_granted(staff_client, course, user):
    response = staff_client.post(
        reverse("dashboard:course-access", kwargs={"pk": user.pk}),
        {"enabled": "on", "level": "A1", "focus_mode": "on"},
    )
    assert "hali yopiq" in response.content.decode()
    assert not Enrollment.objects.filter(user=user).exists()
