import datetime
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.tracking.models import TrackEntry
from apps.tracking.scoring import overall_from_criteria, raw_to_band, validate_entry

pytestmark = pytest.mark.django_db

TODAY = datetime.date(2026, 12, 10)


def auth(client, email="student@example.com", password="pw-test-1234"):
    body = client.post(
        reverse("api:auth:login"),
        {"email": email, "password": password},
        content_type="application/json",
    ).json()
    return {"HTTP_AUTHORIZATION": f"Bearer {body['access']}"}


@pytest.fixture
def other_user(db):
    return get_user_model().objects.create_user(email="other@example.com", password="pw-test-1234")


def post(client, data, headers):
    return client.post(
        reverse("api:track-entries"), data, content_type="application/json", **headers
    )


def today():
    return timezone.localdate().isoformat()


# --- band conversion ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("skill", "module", "correct", "band"),
    [
        ("listening", "", 40, "9.0"),
        ("listening", "", 30, "7.0"),
        ("listening", "", 23, "6.0"),
        ("listening", "", 0, "0.0"),
        ("reading", "academic", 30, "7.0"),
        ("reading", "academic", 27, "6.5"),
        ("reading", "general", 34, "7.0"),
        ("reading", "general", 30, "6.0"),
        ("reading", "general", 40, "9.0"),
    ],
)
def test_raw_to_band_uses_the_right_table(skill, module, correct, band):
    assert raw_to_band(skill, module, correct, 40) == Decimal(band)


def test_raw_to_band_needs_a_full_paper():
    assert raw_to_band("listening", "", 13, 13) is None
    assert raw_to_band("reading", "academic", 20, 39) is None


@pytest.mark.parametrize(
    ("bands", "overall"),
    [
        (["6.0", "6.0", "6.0", "6.0"], "6.0"),
        (["6.0", "6.0", "6.5", "6.5"], "6.5"),  # 6.25 rounds up
        (["6.5", "7.0", "7.0", "7.0"], "7.0"),  # 6.875 -> 7.0
        (["6.5", "6.5", "7.0", "7.0"], "7.0"),  # 6.75 rounds up
        (["6.0", "6.0", "6.0", "6.5"], "6.0"),  # 6.125 -> 6.0
        (["5.5", "6.0", "6.0", "6.0"], "6.0"),  # 5.875 -> 6.0
        (["5.0", "5.5", "5.5", "5.5"], "5.5"),  # 5.375 -> 5.5
    ],
)
def test_overall_from_criteria_rounds_the_ielts_way(bands, overall):
    assert overall_from_criteria(bands) == Decimal(overall)


# --- validation --------------------------------------------------------------------


def errors_of(data):
    with pytest.raises(ValidationError) as caught:
        validate_entry(data, TODAY)
    return caught.value.detail


def test_listening_needs_correct_not_above_total():
    detail = errors_of({"skill": "listening", "date": "2026-12-10", "correct": 14, "total": 13})
    assert "correct" in detail


def test_reading_requires_numbers_and_a_date():
    detail = errors_of({"skill": "reading"})
    assert {"correct", "total", "date"} <= set(detail)


def test_reading_defaults_to_academic_and_estimates_band():
    fields = validate_entry(
        {"skill": "reading", "date": "2026-12-10", "correct": 30, "total": 40}, TODAY
    )
    assert fields["module"] == "academic"
    assert fields["band"] == Decimal("7.0")


def test_short_section_gets_no_band():
    fields = validate_entry(
        {"skill": "listening", "date": "2026-12-10", "correct": 10, "total": 13}, TODAY
    )
    assert fields["band"] is None
    assert fields["module"] == ""


def test_writing_band_must_be_a_half_step():
    detail = errors_of({"skill": "writing", "date": "2026-12-10", "task": "task2", "band": "6.3"})
    assert "band" in detail
    detail = errors_of({"skill": "writing", "date": "2026-12-10", "task": "task2", "band": 9.5})
    assert "band" in detail


def test_writing_needs_a_task_and_a_band_without_all_criteria():
    detail = errors_of({"skill": "writing", "date": "2026-12-10", "criteria": {"ta": 6}})
    assert {"task", "band"} <= set(detail)


def test_writing_all_four_criteria_set_the_overall():
    fields = validate_entry(
        {
            "skill": "writing",
            "date": "2026-12-10",
            "task": "task1",
            "band": "5.0",  # ignored: the criteria decide
            "criteria": {"ta": 6, "cc": "6.0", "lr": 6.5, "gra": "6.5"},
            "wordCount": 180,
            "scoredBy": "teacher",
        },
        TODAY,
    )
    assert fields["band"] == Decimal("6.5")
    assert fields["criteria"] == {"ta": "6.0", "cc": "6.0", "lr": "6.5", "gra": "6.5"}
    assert fields["module"] == "academic"
    assert fields["word_count"] == 180


def test_writing_rejects_unknown_or_bad_criteria():
    assert "criteria" in errors_of(
        {
            "skill": "writing",
            "date": "2026-12-10",
            "task": "task2",
            "band": 6,
            "criteria": {"fc": 6},
        }
    )
    assert "criteria" in errors_of(
        {
            "skill": "writing",
            "date": "2026-12-10",
            "task": "task2",
            "band": 6,
            "criteria": {"ta": 6.2},
        }
    )


def test_speaking_defaults_to_full_test_and_uses_its_own_criteria():
    fields = validate_entry(
        {
            "skill": "speaking",
            "date": "2026-12-10",
            "criteria": {"fc": 7, "lr": 6.5, "gra": 6.5, "pr": 7},
            "topic": "Hometown",
        },
        TODAY,
    )
    assert fields["task"] == "full"
    assert fields["band"] == Decimal("7.0")  # 6.75 rounds up
    assert fields["topic"] == "Hometown"


def test_grammar_has_topic_and_no_band():
    fields = validate_entry(
        {"skill": "grammar", "date": "2026-12-10", "topic": "Articles", "correct": 18, "total": 20},
        TODAY,
    )
    assert fields["band"] is None
    assert fields["topic"] == "Articles"


def test_unused_fields_are_blanked_for_the_skill():
    fields = validate_entry(
        {
            "skill": "grammar",
            "date": "2026-12-10",
            "correct": 1,
            "total": 2,
            "band": "7.0",
            "task": "task2",
            "criteria": {"ta": 7},
            "scoredBy": "ai",
        },
        TODAY,
    )
    assert fields["band"] is None
    assert fields["task"] == ""
    assert fields["criteria"] == {}
    assert fields["scored_by"] == ""


def test_date_must_be_near_today():
    assert "date" in errors_of({"skill": "grammar", "date": "2026-12-13", "correct": 1, "total": 2})
    assert "date" in errors_of({"skill": "grammar", "date": "not-a-day", "correct": 1, "total": 2})


def test_bad_types_are_rejected():
    assert "skill" in errors_of({"skill": "maths", "date": "2026-12-10"})
    assert "total" in errors_of(
        {"skill": "grammar", "date": "2026-12-10", "correct": 1, "total": "ten"}
    )
    assert "minutes" in errors_of(
        {"skill": "grammar", "date": "2026-12-10", "correct": 1, "total": 2, "minutes": 9999}
    )


# --- API ---------------------------------------------------------------------------


def test_track_requires_an_account(client):
    assert client.get(reverse("api:track-entries")).status_code == 401
    assert client.get(reverse("api:track-summary")).status_code == 401
    assert post(client, {"skill": "grammar"}, {}).status_code == 401


def test_create_list_and_comment(client, user):
    headers = auth(client)
    response = post(
        client,
        {
            "skill": "listening",
            "date": today(),
            "correct": 10,
            "total": 13,
            "title": "Cambridge 18, Test 2, Part 1",
            "comment": "  Raqamlarda xato qildim  ",
            "minutes": 12,
        },
        headers,
    )
    assert response.status_code == 201
    body = response.json()
    assert body["comment"] == "Raqamlarda xato qildim"
    assert body["pct"] == pytest.approx(76.9)
    assert body["band"] is None

    listed = client.get(reverse("api:track-entries"), **headers).json()
    assert listed["count"] == 1
    assert listed["results"][0]["id"] == body["id"]
    assert listed["hasOlder"] is False


def test_many_entries_a_day_are_kept_newest_first(client, user):
    headers = auth(client)
    for correct in (20, 25, 30):
        post(
            client, {"skill": "reading", "date": today(), "correct": correct, "total": 40}, headers
        )
    results = client.get(reverse("api:track-entries"), **headers).json()["results"]
    assert [r["correct"] for r in results] == [30, 25, 20]
    assert results[0]["band"] == "7.0"


def test_validation_error_is_a_400(client, user):
    headers = auth(client)
    response = post(
        client, {"skill": "listening", "date": today(), "correct": 41, "total": 40}, headers
    )
    assert response.status_code == 400
    assert "correct" in response.json()


def test_client_id_makes_a_retry_harmless(client, user):
    headers = auth(client)
    data = {"skill": "grammar", "date": today(), "correct": 8, "total": 10, "clientId": "abc-1"}
    first = post(client, data, headers)
    again = post(client, data, headers)
    assert first.status_code == 201
    assert again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert TrackEntry.objects.count() == 1


def test_client_id_is_per_user(client, user, other_user):
    data = {"skill": "grammar", "date": today(), "correct": 8, "total": 10, "clientId": "same"}
    assert post(client, data, auth(client)).status_code == 201
    assert post(client, data, auth(client, "other@example.com")).status_code == 201
    assert TrackEntry.objects.count() == 2


def test_entries_are_private_to_their_owner(client, user, other_user):
    mine = post(
        client, {"skill": "grammar", "date": today(), "correct": 1, "total": 2}, auth(client)
    ).json()
    url = reverse("api:track-entry", args=[mine["id"]])

    other = auth(client, "other@example.com")
    assert client.get(url, **other).status_code == 404
    assert (
        client.patch(url, {"correct": 2}, content_type="application/json", **other).status_code
        == 404
    )
    assert client.delete(url, **other).status_code == 404
    assert client.get(reverse("api:track-entries"), **other).json()["count"] == 0
    assert TrackEntry.objects.filter(pk=mine["id"]).exists()


def test_patch_revalidates_the_whole_entry(client, user):
    headers = auth(client)
    created = post(
        client, {"skill": "listening", "date": today(), "correct": 30, "total": 40}, headers
    ).json()
    url = reverse("api:track-entry", args=[created["id"]])

    bad = client.patch(url, {"total": 20}, content_type="application/json", **headers)
    assert bad.status_code == 400

    good = client.patch(
        url, {"correct": 35, "comment": "yaxshi"}, content_type="application/json", **headers
    )
    assert good.status_code == 200
    assert good.json()["band"] == "8.0"
    assert good.json()["comment"] == "yaxshi"

    # Changing the skill drops the old skill's columns.
    switched = client.patch(
        url, {"skill": "speaking", "band": "6.5"}, content_type="application/json", **headers
    ).json()
    assert switched["correct"] is None
    assert switched["band"] == "6.5"
    assert switched["task"] == "full"


def test_delete(client, user):
    headers = auth(client)
    created = post(
        client, {"skill": "grammar", "date": today(), "correct": 1, "total": 2}, headers
    ).json()
    url = reverse("api:track-entry", args=[created["id"]])
    assert client.delete(url, **headers).status_code == 204
    assert client.get(url, **headers).status_code == 404


def test_list_filters_by_skill_and_range(client, user):
    headers = auth(client)
    day = timezone.localdate()
    old = (day - datetime.timedelta(days=90)).isoformat()
    post(client, {"skill": "grammar", "date": today(), "correct": 1, "total": 2}, headers)
    post(client, {"skill": "listening", "date": today(), "correct": 1, "total": 2}, headers)
    post(client, {"skill": "listening", "date": old, "correct": 1, "total": 2}, headers)

    body = client.get(reverse("api:track-entries") + "?skill=listening", **headers).json()
    assert body["count"] == 1
    assert body["hasOlder"] is True

    wide = client.get(reverse("api:track-entries") + f"?from={old}", **headers).json()
    assert wide["count"] == 3

    bad = client.get(reverse("api:track-entries") + "?from=2020-01-01", **headers)
    assert bad.status_code == 400


def test_summary_averages_and_trend(client, user, other_user):
    headers = auth(client)
    day = timezone.localdate()
    ten_days_ago = (day - datetime.timedelta(days=10)).isoformat()

    post(client, {"skill": "writing", "date": today(), "task": "task2", "band": "6.0"}, headers)
    post(client, {"skill": "writing", "date": today(), "task": "task2", "band": "7.0"}, headers)
    post(
        client, {"skill": "writing", "date": ten_days_ago, "task": "task1", "band": "5.0"}, headers
    )
    post(client, {"skill": "grammar", "date": today(), "correct": 9, "total": 10}, headers)
    post(client, {"skill": "grammar", "date": today(), "correct": 7, "total": 10}, headers)
    # Someone else's results never count.
    post(
        client,
        {"skill": "writing", "date": today(), "task": "task2", "band": "9.0"},
        auth(client, "other@example.com"),
    )

    body = client.get(reverse("api:track-summary"), **headers).json()
    skills = {s["skill"]: s for s in body["skills"]}
    assert set(skills) == {"reading", "listening", "writing", "speaking", "grammar"}

    writing = skills["writing"]
    assert writing["last7"] == {"count": 2, "avgBand": 6.5, "avgPct": None, "minutes": 0}
    assert writing["last30"]["count"] == 3
    assert writing["last30"]["avgBand"] == pytest.approx(6.0)
    assert [t["band"] for t in writing["trend"]] == ["5.0", "6.0", "7.0"]

    assert skills["grammar"]["last7"]["avgPct"] == 80.0
    assert skills["reading"]["last30"]["count"] == 0


# --- PrepPath activity, calendar days ----------------------------------------------

TASHKENT = "Asia/Tashkent"


def _aware(day: datetime.date, hour: int, tz=TASHKENT):
    from zoneinfo import ZoneInfo

    return datetime.datetime.combine(day, datetime.time(hour), tzinfo=ZoneInfo(tz))


@pytest.fixture
def site_work(seeded_content, user):
    """One finished reading attempt, one graded essay and one speaking session."""
    from apps.attempts.models import AttemptStatus, TestAttempt
    from apps.content.models import Test
    from apps.speaking.models import SpeakingSession, SpeakingTopic
    from apps.writing.models import (
        SubmissionStatus,
        WritingFeedback,
        WritingSubmission,
        WritingTask,
    )

    day = timezone.localdate()
    # 00:30 in Tashkent is still the previous day in UTC: the day must follow the student.
    early = _aware(day, 0) + datetime.timedelta(minutes=30)
    attempt = TestAttempt.objects.create(
        user=user,
        test=Test.objects.filter(skill="reading").first(),
        status=AttemptStatus.SUBMITTED,
        submitted_at=early,
        expires_at=early,
        raw_score=9,
        raw_total=12,
        band=Decimal("6.0"),
        band_low=Decimal("5.5"),
        band_high=Decimal("6.5"),
        band_confidence="low",
        duration_seconds=900,
    )
    in_progress = TestAttempt.objects.create(
        user=user,
        test=Test.objects.filter(skill="listening").first(),
        status=AttemptStatus.IN_PROGRESS,
        expires_at=early,
    )
    essay = WritingSubmission.objects.create(
        user=user,
        task=WritingTask.objects.first(),
        body="words " * 260,
        word_count=260,
        status=SubmissionStatus.SUBMITTED,
        submitted_at=_aware(day, 10),
    )
    WritingFeedback.objects.create(
        submission=essay,
        task_achievement=Decimal("6.0"),
        coherence_cohesion=Decimal("6.0"),
        lexical_resource=Decimal("6.5"),
        grammatical_range=Decimal("6.5"),
    )
    talk = SpeakingSession.objects.create(
        user=user,
        topic=SpeakingTopic.objects.first(),
        parts_completed=[1, 2],
        speak_used_seconds=300,
        completed_at=_aware(day, 11),
    )
    draft = WritingSubmission.objects.create(
        user=user, task=WritingTask.objects.first(), status=SubmissionStatus.DRAFT
    )
    yield {"attempt": attempt, "essay": essay, "talk": talk}
    for row in (attempt, in_progress, essay, talk, draft):
        row.delete()


def test_entries_can_include_prep_path_work_with_links(client, user, site_work):
    headers = auth(client)
    post(client, {"skill": "grammar", "date": today(), "correct": 1, "total": 2}, headers)
    url = reverse("api:track-entries") + f"?date={today()}&include=prepPath&tz={TASHKENT}"

    body = client.get(url, **headers).json()

    assert body["count"] == 1
    kinds = {i["kind"]: i for i in body["prepPath"]}
    assert set(kinds) == {"attempt", "writing", "speaking"}
    attempt = kinds["attempt"]
    assert attempt["link"] == f"/attempts/{site_work['attempt'].id}"
    assert attempt["date"] == today()
    assert (attempt["correct"], attempt["total"], attempt["pct"]) == (9, 12, 75.0)
    assert attempt["band"] is None  # low confidence: only the range
    assert attempt["bandRange"] == ["5.5", "6.5"]
    assert kinds["writing"]["band"] == "6.5"
    assert kinds["writing"]["scoredBy"] == "teacher"
    assert kinds["writing"]["link"].startswith("/tests/writing/")
    assert kinds["speaking"]["parts"] == [1, 2]

    # Without include, or for another skill, the site work is left out.
    assert "prepPath" not in client.get(reverse("api:track-entries"), **headers).json()
    only = client.get(url + "&skill=writing", **headers).json()
    assert [i["kind"] for i in only["prepPath"]] == ["writing"]
    assert only["count"] == 0


def test_prep_path_work_uses_the_students_own_day(client, user, site_work):
    headers = auth(client)
    yesterday = (timezone.localdate() - datetime.timedelta(days=1)).isoformat()
    url = reverse("api:track-entries") + f"?date={yesterday}&include=prepPath"

    # In UTC the 00:30 Tashkent attempt falls on the day before.
    in_utc = client.get(url + "&tz=UTC", **headers).json()["prepPath"]
    in_tashkent = client.get(url + f"&tz={TASHKENT}", **headers).json()["prepPath"]
    assert [i["kind"] for i in in_utc] == ["attempt"]
    assert in_tashkent == []


def test_days_counts_manual_and_prep_path_per_skill(client, user, other_user, site_work):
    headers = auth(client)
    day = timezone.localdate()
    earlier = (day - datetime.timedelta(days=3)).isoformat()
    post(client, {"skill": "grammar", "date": today(), "correct": 1, "total": 2}, headers)
    post(client, {"skill": "reading", "date": today(), "correct": 30, "total": 40}, headers)
    post(client, {"skill": "listening", "date": earlier, "correct": 1, "total": 2}, headers)
    post(
        client,
        {"skill": "grammar", "date": today(), "correct": 1, "total": 2},
        auth(client, "other@example.com"),
    )

    from_ = (day - datetime.timedelta(days=6)).isoformat()
    body = client.get(
        reverse("api:track-days") + f"?from={from_}&to={today()}&tz={TASHKENT}", **headers
    ).json()

    days = {d["date"]: d for d in body["days"]}
    assert list(days) == [earlier, today()]
    assert days[today()] == {
        "date": today(),
        "total": 5,
        "manual": 2,
        "prepPath": 3,
        "bySkill": {"grammar": 1, "reading": 2, "writing": 1, "speaking": 1},
    }
    assert days[earlier]["bySkill"] == {"listening": 1}


def test_days_needs_an_account_and_a_sane_range(client, user):
    assert client.get(reverse("api:track-days")).status_code == 401
    headers = auth(client)
    bad = client.get(reverse("api:track-days") + "?from=2020-01-01&to=2026-12-10", **headers)
    assert bad.status_code == 400
    assert client.get(reverse("api:track-days") + "?tz=Not/AZone", **headers).status_code == 200


def test_summary_counts_prep_path_work_too(client, user, site_work):
    headers = auth(client)
    post(client, {"skill": "writing", "date": today(), "task": "task2", "band": "5.5"}, headers)
    post(client, {"skill": "reading", "date": today(), "correct": 30, "total": 40}, headers)

    body = client.get(reverse("api:track-summary") + f"?tz={TASHKENT}", **headers).json()
    skills = {s["skill"]: s for s in body["skills"]}

    writing = skills["writing"]
    assert writing["last7"]["count"] == 2
    assert writing["last7"]["avgBand"] == 6.0  # 5.5 typed in, 6.5 graded on the site
    assert {t["source"] for t in writing["trend"]} == {"manual", "prepPath"}

    reading = skills["reading"]
    assert reading["last7"]["count"] == 2
    assert reading["last7"]["avgPct"] == 75.0  # 30/40 and 9/12
    assert reading["last7"]["avgBand"] == 7.0  # only the 40-question result has a band

    speaking = skills["speaking"]
    assert speaking["last7"] == {"count": 1, "avgBand": None, "avgPct": None, "minutes": 5}


def test_prep_path_is_private(client, user, other_user, site_work):
    other = auth(client, "other@example.com")
    body = client.get(reverse("api:track-entries") + "?include=prepPath", **other).json()
    assert body["prepPath"] == []
    assert client.get(reverse("api:track-days"), **other).json()["days"] == []


def test_prep_path_reads_stay_flat_as_work_grows(
    client, user, site_work, django_assert_max_num_queries
):
    from apps.attempts.models import AttemptStatus, TestAttempt
    from apps.content.models import Test

    tests = list(Test.objects.all()[:5])
    for i, test in enumerate(tests):
        TestAttempt.objects.create(
            user=user,
            test=test,
            status=AttemptStatus.SUBMITTED,
            submitted_at=timezone.now() - datetime.timedelta(hours=i),
            expires_at=timezone.now(),
            raw_score=1,
            raw_total=2,
        )
    headers = auth(client)
    # Auth and throttling take a few queries of their own; the track adds a fixed number.
    with django_assert_max_num_queries(12):
        body = client.get(reverse("api:track-entries") + "?include=prepPath", **headers).json()
    assert len(body["prepPath"]) >= 8
    with django_assert_max_num_queries(10):
        client.get(reverse("api:track-days"), **headers)
    with django_assert_max_num_queries(30):
        client.get(reverse("api:track-summary"), **headers)
    TestAttempt.objects.filter(user=user, raw_total=2).delete()
