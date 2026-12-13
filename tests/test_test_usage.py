"""Views, attempt counts and the start-screen statistics for reading/listening tests."""

import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from apps.analytics.models import TestView
from apps.analytics.usage import MIN_ATTEMPTS_FOR_AVERAGE
from apps.attempts.models import AttemptStatus, TestAttempt
from apps.common import listcache
from apps.content.models import Pack, Test

pytestmark = pytest.mark.django_db

SLUG = "twilight-zone"
FINGERPRINT_QUERIES = 3


def auth(client, email="student@example.com", password="pw-test-1234"):
    body = client.post(
        reverse("api:auth:login"),
        {"email": email, "password": password},
        content_type="application/json",
    ).json()
    return {"HTTP_AUTHORIZATION": f"Bearer {body['access']}"}


def finished(test, *, user=None, guest_id=None, band="6.0", raw=25, status=None, **extra):
    now = timezone.now()
    if user is None and guest_id is None:
        guest_id = uuid.uuid4()
    return TestAttempt.objects.create(
        test=test,
        user=user,
        guest_id=guest_id if user is None else None,
        status=status or AttemptStatus.SUBMITTED,
        expires_at=now,
        submitted_at=extra.pop("submitted_at", now),
        raw_score=raw,
        raw_total=40,
        percent=Decimal(raw) * 100 / 40,
        band=Decimal(band) if band is not None else None,
        duration_seconds=extra.pop("duration_seconds", 3000),
        **extra,
    )


def view(client, slug=SLUG, **headers):
    return client.post(reverse("api:test-view", args=[slug]), **headers)


def stats(client, slug=SLUG, **headers):
    return client.get(reverse("api:test-stats", args=[slug]), **headers).json()


def listed(client, slug=SLUG):
    listcache.clear()
    rows = client.get(reverse("api:test-list")).json()["results"]
    return next(row for row in rows if row["id"] == slug)


@pytest.fixture
def reading_test(seeded_content):
    return Test.objects.get(slug=SLUG)


# --- the list --------------------------------------------------------------------


def test_list_rows_carry_zero_counts_by_default(client, reading_test):
    row = listed(client)
    assert row["viewCount"] == 0
    assert row["attemptCount"] == 0
    assert "_pk" not in row


def test_list_counts_views_and_finished_attempts_only(client, reading_test, user):
    finished(reading_test, user=user)
    finished(reading_test, status=AttemptStatus.EXPIRED)
    finished(reading_test, status=AttemptStatus.ABANDONED)
    finished(reading_test, status=AttemptStatus.IN_PROGRESS, submitted_at=None)
    TestView.objects.create(test=reading_test, viewer="g:a", date=timezone.localdate())
    TestView.objects.create(test=reading_test, viewer="g:b", date=timezone.localdate())

    row = listed(client)
    assert row["viewCount"] == 2
    assert row["attemptCount"] == 2


def test_counts_do_not_leak_between_tests(client, reading_test):
    finished(reading_test)
    other = Test.objects.exclude(pk=reading_test.pk).filter(published_payload__isnull=False).first()
    assert listed(client, other.slug)["attemptCount"] == 0


def test_cold_list_cost_does_not_grow_with_attempts(
    client, reading_test, django_assert_num_queries
):
    for _ in range(5):
        finished(reading_test)
    listcache.clear()
    # fingerprint + the rows + one GROUP BY each for views and attempts.
    with django_assert_num_queries(FINGERPRINT_QUERIES + 3):
        client.get(reverse("api:test-list"))


def test_a_submission_shows_on_the_list_once_the_memo_turns_over(client, reading_test, user):
    headers = auth(client)
    url = reverse("api:test-list")
    client.get(url)

    attempt_id = client.post(
        reverse("api:attempts:start"), {"testId": SLUG}, content_type="application/json", **headers
    ).json()["id"]
    client.post(reverse("api:attempts:submit", args=[attempt_id]), **headers)

    assert listed(client)["attemptCount"] == 1


# --- views -------------------------------------------------------------------------


def test_a_reload_the_same_day_counts_one_view(client, reading_test, user):
    headers = auth(client)
    for _ in range(3):
        assert view(client, **headers).status_code == 200
    assert TestView.objects.filter(test=reading_test).count() == 1
    assert stats(client, **headers)["views"] == 1


def test_the_next_day_counts_again(client, reading_test, user):
    headers = auth(client)
    view(client, **headers)
    with time_machine.travel(timezone.now() + timedelta(days=1)):
        headers = auth(client)
        view(client, **headers)
    assert TestView.objects.filter(test=reading_test).count() == 2


def test_each_guest_counts_once(client, reading_test):
    one, two = str(uuid.uuid4()), str(uuid.uuid4())
    view(client, HTTP_X_GUEST_ID=one)
    view(client, HTTP_X_GUEST_ID=one)
    view(client, HTTP_X_GUEST_ID=two)
    assert sorted(TestView.objects.values_list("viewer", flat=True)) == sorted(
        [f"g:{one}", f"g:{two}"]
    )


def test_a_guest_without_an_id_is_counted_by_hashed_address(client, reading_test):
    view(client, REMOTE_ADDR="203.0.113.9")
    view(client, REMOTE_ADDR="203.0.113.9")
    viewers = list(TestView.objects.values_list("viewer", flat=True))
    assert len(viewers) == 1
    assert viewers[0].startswith("ip:")
    assert "203.0.113.9" not in viewers[0]


def test_view_answers_with_the_stats_block(client, reading_test):
    body = view(client, HTTP_X_GUEST_ID=str(uuid.uuid4())).json()
    assert body["views"] == 1
    assert body["attempts"] == 0


def test_view_is_not_cached(client, reading_test):
    response = view(client)
    assert "no-store" in response["Cache-Control"]


def test_get_does_not_record_a_view(client, reading_test):
    client.get(reverse("api:test-stats", args=[SLUG]))
    assert not TestView.objects.exists()


def test_unknown_or_hidden_tests_404(client, reading_test, user):
    assert view(client, "no-such-test").status_code == 404

    pack = Pack.objects.create(
        slug="secret", skill="reading", title="Secret", visibility=Pack.Visibility.PRIVATE
    )
    Test.objects.filter(pk=reading_test.pk).update(pack=pack)
    assert view(client).status_code == 404
    assert client.get(reverse("api:test-stats", args=[SLUG])).status_code == 404
    assert not TestView.objects.exists()


# --- the stats block ---------------------------------------------------------------------


def test_averages_are_withheld_until_enough_attempts(client, reading_test):
    for _ in range(MIN_ATTEMPTS_FOR_AVERAGE - 1):
        finished(reading_test)
    body = stats(client)
    assert body["attempts"] == MIN_ATTEMPTS_FOR_AVERAGE - 1
    assert body["averageBand"] is None
    assert body["averageScore"] is None
    assert body["bandDistribution"] is None
    assert body["minAttemptsForAverage"] == MIN_ATTEMPTS_FOR_AVERAGE


def test_stats_block_numbers(client, reading_test, user):
    finished(reading_test, user=user, band="5.0", raw=16, duration_seconds=2000)
    finished(reading_test, user=user, band="7.0", raw=30, duration_seconds=3000)
    finished(reading_test, band="6.5", raw=27, duration_seconds=4000)
    finished(reading_test, band="8.5", raw=37, duration_seconds=3000)
    # Not finished, so only in "started".
    finished(reading_test, status=AttemptStatus.ABANDONED, band=None)
    # Old enough to fall out of "this week".
    finished(reading_test, band="4.0", raw=10, submitted_at=timezone.now() - timedelta(days=10))

    body = stats(client)
    assert body["attempts"] == 5
    assert body["students"] == 4  # the user twice, three guests
    assert body["attemptsThisWeek"] == 4
    assert body["started"] == 6
    assert body["completionRate"] == 83
    assert body["rawTotal"] == 40
    assert body["averageScore"] == 24.0
    assert body["averageBand"] == 6.2
    assert body["averagePercent"] == 60.0
    assert body["bestBand"] == 8.5
    assert body["bestScore"] == 37
    assert body["averageDurationSeconds"] == 3000
    assert [b["count"] for b in body["bandDistribution"]] == [1, 1, 1, 1, 1]
    assert body["mine"] is None


def test_mine_summarises_the_readers_own_attempts(client, reading_test, user):
    finished(
        reading_test,
        user=user,
        band="5.5",
        raw=20,
        submitted_at=timezone.now() - timedelta(hours=2),
    )
    finished(
        reading_test,
        user=user,
        band="6.5",
        raw=27,
        submitted_at=timezone.now() - timedelta(hours=1),
    )
    finished(reading_test, band="8.0", raw=35)

    mine = stats(client, **auth(client))["mine"]
    assert mine == {
        "attempts": 2,
        "bestBand": 6.5,
        "bestScore": 27,
        "lastBand": 6.5,
        "lastScore": 27,
    }


def test_mine_for_a_guest(client, reading_test):
    guest = uuid.uuid4()
    finished(reading_test, guest_id=guest, band="7.0", raw=30)
    assert stats(client, HTTP_X_GUEST_ID=str(guest))["mine"]["attempts"] == 1
    assert stats(client, HTTP_X_GUEST_ID=str(uuid.uuid4()))["mine"] is None


def test_stats_query_budget(client, reading_test, django_assert_max_num_queries):
    for _ in range(6):
        finished(reading_test)
    with django_assert_max_num_queries(6):
        stats(client)
