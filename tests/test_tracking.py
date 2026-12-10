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
