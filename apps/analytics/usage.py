"""Usage numbers for reading and listening tests: views, attempts, averages.

Two audiences, two costs:

* The test list shows ``viewCount`` and ``attemptCount`` on every card. Those
  come from two GROUP BY queries over the whole table, memoised per worker
  for ``COUNTS_TTL_SECONDS`` (apps/common/listcache), so a warm list request
  pays nothing extra and a cold one pays two queries whatever the test count.
* The start screen of one test asks for the full block. That is a couple of
  aggregates filtered by an indexed ``test_id``, uncached, so a submission
  shows up the next time anyone opens the test.

An attempt counts once it is finished: submitted in time or submitted late
(``expired``). Abandoned and in-progress attempts are left out of every number.
"""

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction
from django.db.models import Avg, Count, Max, Q
from django.utils import timezone

from apps.attempts.models import AttemptStatus, TestAttempt
from apps.common import listcache

from .models import TestView
from .tracking import client_meta

FINISHED = (AttemptStatus.SUBMITTED, AttemptStatus.EXPIRED)

# With one or two attempts an "average" is just somebody's score, which tells
# a newcomer nothing and reads oddly; below this the averages are withheld.
MIN_ATTEMPTS_FOR_AVERAGE = 3

COUNTS_TTL_SECONDS = 30

# Half-open band ranges [low, high). Labels are what the start screen prints.
BAND_BUCKETS = [
    ("0-4.5", None, Decimal("5.0")),
    ("5-5.5", Decimal("5.0"), Decimal("6.0")),
    ("6-6.5", Decimal("6.0"), Decimal("7.0")),
    ("7-7.5", Decimal("7.0"), Decimal("8.0")),
    ("8-9", Decimal("8.0"), None),
]


def finished_attempts():
    return TestAttempt.objects.filter(status__in=FINISHED)


# --- views -------------------------------------------------------------------


def viewer_key(request, guest_id=None) -> str:
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        return f"u:{user.pk}"
    if guest_id is not None:
        return f"g:{guest_id}"
    ip_hash = client_meta(request)["ip_hash"]
    return f"ip:{ip_hash}" if ip_hash else "anon"


def record_view(test, viewer: str, *, today=None) -> bool:
    """Count ``viewer`` opening ``test`` today. True if it was the first time."""
    today = today or timezone.localdate()
    try:
        # The savepoint keeps a duplicate from poisoning an outer transaction.
        with transaction.atomic():
            TestView.objects.create(test=test, viewer=viewer, date=today)
    except IntegrityError:
        return False
    return True


# --- list counts ---------------------------------------------------------------


def _build_counts() -> dict[int, tuple[int, int]]:
    views = dict(
        TestView.objects.order_by()
        .values("test_id")
        .annotate(n=Count("id"))
        .values_list("test_id", "n")
    )
    attempts = dict(
        finished_attempts()
        .order_by()
        .values("test_id")
        .annotate(n=Count("id"))
        .values_list("test_id", "n")
    )
    return {pk: (views.get(pk, 0), attempts.get(pk, 0)) for pk in views.keys() | attempts.keys()}


def usage_counts() -> dict[int, tuple[int, int]]:
    """``{test_id: (views, finished attempts)}`` for every test with either."""
    # A constant fingerprint: only the TTL invalidates, which is the point --
    # counts move on every submission and the list must stay a cache hit.
    return listcache.cached_list("test-usage-counts", (), _build_counts, ttl=COUNTS_TTL_SECONDS)


def with_counts(items: list[dict], counts: dict[int, tuple[int, int]]) -> list[dict]:
    """Copies of list ``items`` (which carry ``_pk``) with the two counts added.

    The items are the per-worker memoised list, so they are copied rather than
    written to; ``_pk`` is dropped on the way out.
    """
    out = []
    for item in items:
        copy = {key: value for key, value in item.items() if key != "_pk"}
        views, attempts = counts.get(item["_pk"], (0, 0))
        copy["viewCount"] = views
        copy["attemptCount"] = attempts
        out.append(copy)
    return out


# --- one test's block ------------------------------------------------------------


def _one_decimal(value) -> float | None:
    if value is None:
        return None
    return float(Decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _bucket_q(low, high) -> Q:
    q = Q(band__isnull=False)
    if low is not None:
        q &= Q(band__gte=low)
    if high is not None:
        q &= Q(band__lt=high)
    return q


def _owner_q(user, guest_id) -> Q | None:
    if user is not None and user.is_authenticated:
        return Q(user=user)
    if guest_id is not None:
        return Q(user__isnull=True, guest_id=guest_id)
    return None


def usage_stats(test, *, user=None, guest_id=None) -> dict:
    """The start screen's statistics block for ``test``."""
    week_ago = timezone.now() - timedelta(days=7)
    attempts = finished_attempts().filter(test=test)

    aggregates = {
        "attempts": Count("id"),
        "registered": Count("user", distinct=True),
        "guests": Count("guest_id", distinct=True, filter=Q(user__isnull=True)),
        "this_week": Count("id", filter=Q(submitted_at__gte=week_ago)),
        "avg_raw": Avg("raw_score"),
        "avg_total": Avg("raw_total"),
        "avg_percent": Avg("percent"),
        "avg_band": Avg("band"),
        "best_band": Max("band"),
        "best_raw": Max("raw_score"),
        "avg_duration": Avg("duration_seconds"),
    }
    for index, (_label, low, high) in enumerate(BAND_BUCKETS):
        aggregates[f"bucket_{index}"] = Count("id", filter=_bucket_q(low, high))
    row = attempts.aggregate(**aggregates)

    # Started covers every attempt opened, finished or not: the completion
    # rate is the share of people who reached the end once they began.
    started = TestAttempt.objects.filter(test=test).count()
    views = TestView.objects.filter(test=test).count()

    count = row["attempts"]
    enough = count >= MIN_ATTEMPTS_FOR_AVERAGE
    raw_total = round(row["avg_total"]) if row["avg_total"] is not None else None

    stats = {
        "views": views,
        "attempts": count,
        "students": row["registered"] + row["guests"],
        "attemptsThisWeek": row["this_week"],
        "started": started,
        "completionRate": (round(100 * count / started) if enough and started else None),
        "rawTotal": raw_total,
        "averageScore": _one_decimal(row["avg_raw"]) if enough else None,
        "averagePercent": _one_decimal(row["avg_percent"]) if enough else None,
        "averageBand": _one_decimal(row["avg_band"]) if enough else None,
        "bestBand": _one_decimal(row["best_band"]) if enough else None,
        "bestScore": row["best_raw"] if enough else None,
        "averageDurationSeconds": (
            round(row["avg_duration"]) if enough and row["avg_duration"] is not None else None
        ),
        "bandDistribution": (
            [
                {"label": label, "count": row[f"bucket_{index}"]}
                for index, (label, _low, _high) in enumerate(BAND_BUCKETS)
            ]
            if enough
            else None
        ),
        "minAttemptsForAverage": MIN_ATTEMPTS_FOR_AVERAGE,
        "mine": None,
    }

    owner = _owner_q(user, guest_id)
    if owner is not None:
        mine = attempts.filter(owner)
        summary = mine.aggregate(n=Count("id"), best=Max("band"), best_raw=Max("raw_score"))
        if summary["n"]:
            latest = mine.order_by("-submitted_at").values("band", "raw_score").first()
            stats["mine"] = {
                "attempts": summary["n"],
                "bestBand": _one_decimal(summary["best"]),
                "bestScore": summary["best_raw"],
                "lastBand": _one_decimal(latest["band"]),
                "lastScore": latest["raw_score"],
            }
    return stats
