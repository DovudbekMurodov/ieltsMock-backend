"""Aggregates behind the staff Analytics page.

Everything here is a grouped query over the source tables (attempts, card
results, track entries, sign-ups), never a query per student. The few things
that need per-student logic -- streaks and "last active" -- fetch one compact
row per (student, day) or per student and finish in Python. The page caches the
result for a few minutes, so a busy dashboard does not re-run them.

"Activity" means any of: starting a test, answering a vocabulary card, or
logging a track entry. Staff accounts are left out everywhere.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db.models import (
    Avg,
    Case,
    CharField,
    Count,
    Exists,
    F,
    FloatField,
    Max,
    OuterRef,
    Q,
    Value,
    When,
)
from django.db.models.functions import Cast, Coalesce, Lower, TruncDate
from django.utils import timezone

from apps.attempts.models import AttemptAnswer, AttemptStatus, TestAttempt
from apps.common.caching import versioned_key
from apps.courses.models import Enrollment, EnrollmentStatus, Level, UnitProgress
from apps.tracking.models import TrackEntry, TrackSkill
from apps.vocabulary.models import (
    FolderVisibility,
    VocabularyCardResult,
    VocabularyMistake,
    WordFolder,
)

CACHE_SECONDS = 300
PRESETS = (7, 30, 90)
MAX_DAYS = 366
STREAK_WINDOW = 120  # days looked back for current streaks
INACTIVE_AFTER = 7  # days without activity before a student is listed

FINISHED = (AttemptStatus.SUBMITTED, AttemptStatus.EXPIRED)

# Student profile fields worth a distribution. Fields that do not exist on the
# User model yet (the onboarding rework) are skipped, so they appear on the page
# the day the migration lands. ``buckets`` maps a numeric field to labelled ranges.
PROFILE_FIELDS = [
    {"field": "target_band", "label": "Target band"},
    {"field": "exam_type", "label": "Academic / General"},
    {
        "field": "age",
        "label": "Age group",
        "buckets": [("Under 16", 0, 15), ("16-18", 16, 18), ("19-24", 19, 24), ("25+", 25, 200)],
    },
]


# --- period ---------------------------------------------------------------------


@dataclass(frozen=True)
class Period:
    start: date
    end: date  # inclusive
    preset: int | None = None

    @property
    def days(self):
        return (self.end - self.start).days + 1

    @property
    def since(self):
        return timezone.make_aware(datetime.combine(self.start, time.min))

    @property
    def until(self):
        return timezone.make_aware(datetime.combine(self.end + timedelta(days=1), time.min))

    @property
    def key(self):
        return f"{self.start.isoformat()}:{self.end.isoformat()}"

    def dates(self):
        return [self.start + timedelta(days=i) for i in range(self.days)]


def parse_period(params, today=None):
    """7/30/90-day presets, or ?start=YYYY-MM-DD&end=YYYY-MM-DD (max a year)."""
    today = today or timezone.localdate()
    start, end = params.get("start"), params.get("end")
    if start or end:
        try:
            start = date.fromisoformat(start) if start else None
            end = date.fromisoformat(end) if end else today
        except ValueError:
            start = None
        if start:
            end = min(end, today)
            start = min(start, end)
            start = max(start, end - timedelta(days=MAX_DAYS - 1))
            return Period(start, end)
    try:
        days = int(params.get("days", 30))
    except (TypeError, ValueError):
        days = 30
    days = days if days in PRESETS else 30
    return Period(today - timedelta(days=days - 1), today, preset=days)


# --- building blocks ----------------------------------------------------------------


def students():
    return get_user_model().objects.filter(is_staff=False)


def _attempts(period):
    return TestAttempt.objects.filter(
        started_at__gte=period.since, started_at__lt=period.until
    ).exclude(user__is_staff=True)


def _finished(period):
    return TestAttempt.objects.filter(
        status__in=FINISHED, submitted_at__gte=period.since, submitted_at__lt=period.until
    ).exclude(user__is_staff=True)


def _cards(period):
    return VocabularyCardResult.objects.filter(
        day__gte=period.start, day__lte=period.end, user__is_staff=False
    )


def _track(period):
    return TrackEntry.objects.filter(
        created_at__gte=period.since, created_at__lt=period.until, user__is_staff=False
    )


def activity_rows(start, end):
    """Distinct (user_id, day) pairs with any activity between two dates."""
    window = Period(start, end)
    attempts = (
        _attempts(window)
        .filter(user__isnull=False)
        .annotate(day=TruncDate("started_at"))
        .values_list("user_id", "day")
    )
    cards = _cards(window).values_list("user_id", "day")
    track = _track(window).annotate(day=TruncDate("created_at")).values_list("user_id", "day")
    return set(attempts.union(cards, track))


def current_streak(days, today):
    """Consecutive active days ending today or yesterday."""
    if not days:
        return 0
    cursor = today if today in days else today - timedelta(days=1)
    streak = 0
    while cursor in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _pct(part, whole):
    return round(100 * part / whole) if whole else None


# --- sections --------------------------------------------------------------------------


def overview(period, today):
    # One activity fetch covers the period, DAU/WAU/MAU and current streaks.
    first = min(period.start, period.end - timedelta(days=29), today - timedelta(STREAK_WINDOW))
    rows = activity_rows(first, max(period.end, today))

    in_period = {u for u, d in rows if period.start <= d <= period.end}

    def active_since(days):
        floor = period.end - timedelta(days=days - 1)
        return len({u for u, d in rows if floor <= d <= period.end})

    signups = (
        students()
        .filter(date_joined__gte=period.since, date_joined__lt=period.until)
        .aggregate(
            total=Count("id"),
            # Telegram sign-in creates accounts without an email.
            telegram=Count("id", filter=Q(email__isnull=True) | Q(email="")),
        )
    )
    attempts = _attempts(period).aggregate(
        started=Count("id"),
        finished=Count("id", filter=Q(status__in=FINISHED)),
        overtime=Count("id", filter=Q(status__in=FINISHED, overtime_seconds__gt=0)),
    )
    bands = list(
        _finished(period)
        .filter(band__isnull=False)
        .values(skill=F("test__skill"))
        .annotate(avg=Avg("band"), n=Count("id"))
        .order_by("skill")
    )
    cards = _cards(period).aggregate(
        total=Count("id"),
        known=Count("id", filter=Q(known=True)),
        students=Count("user", distinct=True),
    )
    track = _track(period).aggregate(total=Count("id"), students=Count("user", distinct=True))

    by_user = defaultdict(set)
    for user_id, day in rows:
        by_user[user_id].add(day)
    streaks = sorted(
        ((current_streak(days, today), uid) for uid, days in by_user.items()),
        reverse=True,
    )
    streaks = [(s, uid) for s, uid in streaks if s >= 2][:8]

    return {
        "active": len(in_period),
        "dau": active_since(1),
        "wau": active_since(7),
        "mau": active_since(30),
        "signups": {**signups, "email": signups["total"] - signups["telegram"]},
        "attempts": {**attempts, "completion": _pct(attempts["finished"], attempts["started"])},
        "bands": [{"skill": b["skill"], "avg": round(b["avg"], 1), "n": b["n"]} for b in bands],
        "cards": {**cards, "known_pct": _pct(cards["known"], cards["total"])},
        "track": track,
        "streaks": streaks,
    }


def activity_series(period):
    """Per-day counts of each kind of activity, dense over the period."""

    def per_day(queryset, field):
        return {
            row["d"]: row["n"]
            for row in queryset.annotate(d=field).values("d").annotate(n=Count("id")).order_by()
        }

    tests = per_day(_attempts(period), TruncDate("started_at"))
    cards = per_day(_cards(period), F("day"))
    track = per_day(_track(period), TruncDate("created_at"))
    days = period.dates()
    return {
        "days": days,
        "series": [
            ("Tests", [tests.get(d, 0) for d in days]),
            ("Vocabulary cards", [cards.get(d, 0) for d in days]),
            ("Track entries", [track.get(d, 0) for d in days]),
        ],
    }


def tests_section(period):
    started = _attempts(period)
    top = list(
        started.values(
            "test_id", title=F("test__title"), slug=F("test__slug"), skill=F("test__skill")
        )
        .annotate(
            started=Count("id"),
            finished=Count("id", filter=Q(status__in=FINISHED)),
            avg=Avg("percent", filter=Q(status__in=FINISHED)),
            overtime=Count("id", filter=Q(status__in=FINISHED, overtime_seconds__gt=0)),
        )
        .order_by("-started", "title")[:10]
    )
    for row in top:
        row["completion"] = _pct(row["finished"], row["started"])
        row["overtime_pct"] = _pct(row["overtime"], row["finished"])
    packs = list(
        started.filter(test__pack__isnull=False)
        .values(title=F("test__pack__title"), skill=F("test__pack__skill"))
        .annotate(started=Count("id"), finished=Count("id", filter=Q(status__in=FINISHED)))
        .order_by("-started", "title")[:6]
    )
    hardest = list(
        AttemptAnswer.objects.filter(attempt__in=_finished(period), is_correct__isnull=False)
        .values(
            "question_id",
            "question_number",
            test=F("attempt__test__title"),
            slug=F("attempt__test__slug"),
        )
        .annotate(seen=Count("id"), correct=Count("id", filter=Q(is_correct=True)))
        .filter(seen__gte=5)
        .annotate(accuracy=Cast(F("correct"), FloatField()) * 100 / F("seen"))
        .order_by("accuracy", "-seen")[:5]
    )
    return {"top": top, "packs": packs, "hardest": hardest}


def vocabulary_section(period):
    cards = _cards(period)
    word = Coalesce(
        Lower("section_word__headword"), Lower("user_word__term"), output_field=CharField()
    )
    missed = list(
        cards.filter(known=False)
        .annotate(word=word)
        .exclude(word__isnull=True)
        .values("word")
        .annotate(misses=Count("id"), students=Count("user", distinct=True))
        .order_by("-misses", "word")[:10]
    )
    mistakes = VocabularyMistake.objects.filter(in_folder=True, user__is_staff=False).aggregate(
        students=Count("user", distinct=True), words=Count("id")
    )
    sets = list(
        cards.filter(section_word__isnull=False)
        .values(title=F("section_word__section__title"))
        .annotate(cards=Count("id"), students=Count("user", distinct=True))
        .order_by("-cards", "title")[:6]
    )
    folders = list(
        WordFolder.objects.filter(visibility=FolderVisibility.PUBLIC, is_hidden=False)
        .annotate(
            copy_count=Count("copies", distinct=True),
            practised=Count(
                "words__card_results",
                filter=Q(
                    words__card_results__day__gte=period.start,
                    words__card_results__day__lte=period.end,
                ),
                distinct=True,
            ),
        )
        .values("pk", "name", "practised", "copy_count", owner_email=F("owner__email"))
        .order_by("-copy_count", "-practised", "name")[:6]
    )
    return {"missed": missed, "mistakes": mistakes, "sets": sets, "folders": folders}


REAL_SKILLS = ("reading", "listening")  # the only skills with auto-scored attempts


def track_section(period):
    """What students say they scored next to what the platform measured."""
    reported = {
        row["skill"]: row
        for row in _track(period)
        .values("skill")
        .annotate(
            entries=Count("id"),
            students=Count("user", distinct=True),
            band=Avg("band"),
            accuracy=Avg(
                Case(
                    When(total__gt=0, then=Cast(F("correct"), FloatField()) * 100 / F("total")),
                    output_field=FloatField(),
                )
            ),
        )
        .order_by()
    }
    # Real attempts by the same students in the same skill and period.
    same_student = _track(period).filter(user=OuterRef("user"), skill=OuterRef("test__skill"))
    real = {
        row["skill"]: row
        for row in _finished(period)
        .filter(test__skill__in=REAL_SKILLS)
        .annotate(tracked=Exists(same_student))
        .filter(tracked=True)
        .values(skill=F("test__skill"))
        .annotate(band=Avg("band"), accuracy=Avg("percent"), attempts=Count("id"))
        .order_by()
    }
    rows = []
    for value, label in TrackSkill.choices:
        mine, theirs = reported.get(value), real.get(value)
        if not mine and not theirs:
            continue
        rows.append(
            {
                "skill": label,
                "entries": mine["entries"] if mine else 0,
                "students": mine["students"] if mine else 0,
                "self_band": _round(mine and mine["band"]),
                "self_accuracy": _round(mine and mine["accuracy"], 0),
                "real_band": _round(theirs and theirs["band"]),
                "real_accuracy": _round(theirs and theirs["accuracy"], 0),
                "real_attempts": theirs["attempts"] if theirs else 0,
                "has_real": value in REAL_SKILLS,
            }
        )
    return rows


def _round(value, digits=1):
    return None if value in (None, False) else round(float(value), digits)


def _has_field(model, name):
    return any(f.name == name for f in model._meta.get_fields())


def students_section(today):
    User = get_user_model()
    base = students().filter(is_active=True)
    distributions = []
    for spec in PROFILE_FIELDS:
        if not _has_field(User, spec["field"]):
            continue
        field = spec["field"]
        if spec.get("buckets"):
            bucket = Case(
                *[
                    When(**{f"{field}__gte": lo, f"{field}__lte": hi}, then=Value(name))
                    for name, lo, hi in spec["buckets"]
                ],
                default=Value("Not set"),
                output_field=CharField(),
            )
            rows = base.annotate(b=bucket).values("b").annotate(n=Count("id")).order_by("b")
            order = [name for name, _, _ in spec["buckets"]] + ["Not set"]
            counts = {r["b"]: r["n"] for r in rows}
            data = [(name, counts[name]) for name in order if counts.get(name)]
        else:
            rows = base.values(field).annotate(n=Count("id")).order_by(field)
            data = [(r[field] if r[field] not in (None, "") else "Not set", r["n"]) for r in rows]
        distributions.append({"label": spec["label"], "data": data})

    exam_soon = (
        base.filter(exam_date__gte=today, exam_date__lte=today + timedelta(days=30)).count()
        if _has_field(User, "exam_date")
        else None
    )

    # Last activity per student: three grouped queries, merged here.
    last = {}
    for queryset, field in (
        (TestAttempt.objects.filter(user__isnull=False), "started_at"),
        (VocabularyCardResult.objects.all(), "answered_at"),
        (TrackEntry.objects.all(), "created_at"),
    ):
        for row in queryset.values("user_id").annotate(at=Max(field)).order_by():
            if row["at"] and (row["user_id"] not in last or row["at"] > last[row["user_id"]]):
                last[row["user_id"]] = row["at"]
    cutoff = timezone.now() - timedelta(days=INACTIVE_AFTER)
    joined_before = base.filter(date_joined__lt=cutoff)
    people = list(joined_before.values("pk", "email", "first_name", "last_name", "date_joined"))
    lapsed = [
        p | {"last": last.get(p["pk"])} for p in people if (last.get(p["pk"]) or cutoff) <= cutoff
    ]
    # Recently lapsed first: they are the easiest to bring back.
    lapsed.sort(key=lambda p: (p["last"] is not None, p["last"] or p["date_joined"]), reverse=True)
    return {
        "distributions": distributions,
        "exam_soon": exam_soon,
        "inactive_total": len(lapsed),
        "inactive": lapsed[:15],
        "total": base.count(),
    }


def course_section():
    week_ago = timezone.now() - timedelta(days=7)
    counts = Enrollment.objects.filter(is_active=True).aggregate(
        enrolled=Count("id"),
        active=Count("id", filter=Q(last_seen__gte=week_ago)),
        blocked=Count("id", filter=Q(status=EnrollmentStatus.BLOCKED)),
    )
    progress = {
        row["unit_id"]: row
        for row in UnitProgress.objects.filter(user__course_enrollment__is_active=True)
        .values("unit_id")
        .annotate(started=Count("id"), done=Count("id", filter=Q(done_at__isnull=False)))
        .order_by()
    }
    per_level = dict(
        Enrollment.objects.filter(is_active=True)
        .values_list("level_id")
        .annotate(n=Count("id"))
        .order_by()
    )
    levels = []
    for level in Level.objects.filter(is_active=True).prefetch_related("units").order_by("order"):
        enrolled = per_level.get(level.pk, 0)
        units = []
        for unit in sorted(level.units.all(), key=lambda u: u.order):
            row = progress.get(unit.pk, {})
            started, done = row.get("started", 0), row.get("done", 0)
            units.append(
                {
                    "order": unit.order,
                    "topic": unit.topic,
                    "started": started,
                    "done": done,
                    "in_progress": started - done,
                }
            )
        levels.append(
            {"code": level.code, "title": level.title, "enrolled": enrolled, "units": units}
        )
    return {**counts, "levels": levels}


# --- entry point ---------------------------------------------------------------------------


def build(period, *, include_course, today=None):
    today = today or timezone.localdate()
    key = versioned_key("analytics", period.key, today.isoformat())
    data = cache.get(key)
    if data is None:
        data = {
            "overview": overview(period, today),
            "activity": activity_series(period),
            "tests": tests_section(period),
            "vocabulary": vocabulary_section(period),
            "track": track_section(period),
            "students": students_section(today),
        }
        cache.set(key, data, CACHE_SECONDS)
    data = dict(data)
    if include_course:
        course_key = versioned_key("analytics-course", today.isoformat())
        course = cache.get(course_key)
        if course is None:
            course = course_section()
            cache.set(course_key, course, CACHE_SECONDS)
        data["course"] = course
    return data
