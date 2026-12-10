"""The student's real PrepPath work, in the practice track's shape.

Tests taken on the site (reading/listening attempts, writing submissions,
speaking sessions) show up in the track next to the results the student
typed in, read-only and with a link back to them. Nothing here is stored:
it is read from the attempts, writing and speaking tables on each request,
one query per table, bounded by a date range.

Days are the student's own calendar days. The browser sends its IANA time
zone (``tz``); a time zone the server does not know falls back to the
server's own.
"""

import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.attempts.models import AttemptStatus, TestAttempt
from apps.speaking.models import SpeakingSession
from apps.writing.models import SubmissionStatus, WritingSubmission

from .models import TrackEntry, TrackSkill

PREP_SKILLS = (TrackSkill.READING, TrackSkill.LISTENING, TrackSkill.WRITING, TrackSkill.SPEAKING)
DONE_ATTEMPTS = (AttemptStatus.SUBMITTED, AttemptStatus.EXPIRED)
DONE_WRITING = (SubmissionStatus.SUBMITTED, SubmissionStatus.GRADED)
MAX_ITEMS = 1000


def parse_tz(raw):
    if raw:
        try:
            return ZoneInfo(str(raw)[:64])
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return timezone.get_current_timezone()


def _bounds(start: datetime.date, end: datetime.date, tz):
    """Aware datetimes covering whole local days start..end."""
    low = datetime.datetime.combine(start, datetime.time.min, tzinfo=tz)
    high = datetime.datetime.combine(end + datetime.timedelta(days=1), datetime.time.min, tzinfo=tz)
    return low, high


def _local_day(moment, tz) -> str:
    return timezone.localtime(moment, tz).date().isoformat()


def _short(text: str, limit: int = 80) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _wanted(skill, only):
    return only is None or only == skill


# --- items -------------------------------------------------------------------------


def _attempts(user, low, high, only):
    skills = [s for s in (TrackSkill.READING, TrackSkill.LISTENING) if _wanted(s, only)]
    if not skills:
        return TestAttempt.objects.none()
    return (
        TestAttempt.objects.filter(
            user=user,
            status__in=DONE_ATTEMPTS,
            submitted_at__gte=low,
            submitted_at__lt=high,
            test__skill__in=skills,
        )
        .select_related("test")
        .order_by("-submitted_at")[:MAX_ITEMS]
    )


def _writing(user, low, high, only):
    if not _wanted(TrackSkill.WRITING, only):
        return WritingSubmission.objects.none()
    return (
        WritingSubmission.objects.filter(
            user=user, status__in=DONE_WRITING, submitted_at__gte=low, submitted_at__lt=high
        )
        .select_related("task", "feedback")
        .order_by("-submitted_at")[:MAX_ITEMS]
    )


def _speaking(user, low, high, only):
    if not _wanted(TrackSkill.SPEAKING, only):
        return SpeakingSession.objects.none()
    return (
        SpeakingSession.objects.filter(
            user=user, completed_at__isnull=False, completed_at__gte=low, completed_at__lt=high
        )
        .select_related("topic")
        .order_by("-completed_at")[:MAX_ITEMS]
    )


def attempt_item(a, tz) -> dict:
    band = a.band if a.band_confidence == "high" else None
    return {
        "key": f"attempt-{a.id}",
        "kind": "attempt",
        "id": a.id,
        "skill": a.test.skill,
        "date": _local_day(a.submitted_at, tz),
        "at": a.submitted_at,
        "title": a.test.title,
        "correct": a.raw_score,
        "total": a.raw_total,
        "pct": round(a.raw_score / a.raw_total * 100, 1) if a.raw_total else None,
        "band": str(band) if band is not None else None,
        "bandRange": (
            [str(a.band_low), str(a.band_high)]
            if a.band_confidence != "high" and a.band_low is not None and a.band_high is not None
            else None
        ),
        "minutes": round(a.duration_seconds / 60) if a.duration_seconds else None,
        "link": f"/attempts/{a.id}",
    }


def writing_item(s, tz) -> dict:
    feedback = getattr(s, "feedback", None)
    band = feedback.overall if feedback is not None else s.self_assessed_band
    return {
        "key": f"writing-{s.id}",
        "kind": "writing",
        "id": s.id,
        "skill": TrackSkill.WRITING,
        "date": _local_day(s.submitted_at, tz),
        "at": s.submitted_at,
        "title": _short(s.task.prompt) or f"Writing Task {s.task.task_number}",
        "task": f"task{s.task.task_number}",
        "band": str(band) if band is not None else None,
        "scoredBy": "teacher" if feedback is not None else ("self" if band is not None else ""),
        "wordCount": s.word_count,
        "minutes": round(s.time_spent_seconds / 60) if s.time_spent_seconds else None,
        "link": f"/tests/writing/{s.task.slug}",
    }


def speaking_item(s, tz) -> dict:
    used = s.prep_used_seconds + s.speak_used_seconds
    return {
        "key": f"speaking-{s.id}",
        "kind": "speaking",
        "id": s.id,
        "skill": TrackSkill.SPEAKING,
        "date": _local_day(s.completed_at, tz),
        "at": s.completed_at,
        "title": s.topic.title,
        "parts": sorted(s.parts_completed or []),
        "band": None,
        "minutes": round(used / 60) if used else None,
        "link": f"/tests/speaking/{s.topic.slug}",
    }


def prep_path_items(user, start, end, tz, skill=None) -> list[dict]:
    """Finished PrepPath work in [start, end], newest first."""
    low, high = _bounds(start, end, tz)
    items = [attempt_item(a, tz) for a in _attempts(user, low, high, skill)]
    items += [writing_item(s, tz) for s in _writing(user, low, high, skill)]
    items += [speaking_item(s, tz) for s in _speaking(user, low, high, skill)]
    items.sort(key=lambda i: i["at"], reverse=True)
    return items


# --- per-day counts ----------------------------------------------------------------


def day_counts(user, start, end, tz) -> list[dict]:
    """Results per local day and skill, manual and PrepPath, for days with any.

    Four aggregate queries in all, however long the range.
    """
    low, high = _bounds(start, end, tz)
    days: dict[str, dict] = {}

    def add(day, skill, n, source):
        key = day.isoformat()
        row = days.setdefault(
            key, {"date": key, "total": 0, "manual": 0, "prepPath": 0, "bySkill": {}}
        )
        row["total"] += n
        row[source] += n
        row["bySkill"][skill] = row["bySkill"].get(skill, 0) + n

    manual = (
        TrackEntry.objects.filter(user=user, date__gte=start, date__lte=end)
        .values("date", "skill")
        .annotate(n=Count("id"))
    )
    for row in manual:
        add(row["date"], row["skill"], row["n"], "manual")

    attempts = (
        TestAttempt.objects.filter(
            user=user, status__in=DONE_ATTEMPTS, submitted_at__gte=low, submitted_at__lt=high
        )
        .annotate(day=TruncDate("submitted_at", tzinfo=tz))
        .values("day", "test__skill")
        .annotate(n=Count("id"))
    )
    for row in attempts:
        if row["test__skill"] in PREP_SKILLS:
            add(row["day"], row["test__skill"], row["n"], "prepPath")

    writing = (
        WritingSubmission.objects.filter(
            user=user, status__in=DONE_WRITING, submitted_at__gte=low, submitted_at__lt=high
        )
        .annotate(day=TruncDate("submitted_at", tzinfo=tz))
        .values("day")
        .annotate(n=Count("id"))
    )
    for row in writing:
        add(row["day"], TrackSkill.WRITING, row["n"], "prepPath")

    speaking = (
        SpeakingSession.objects.filter(
            user=user, completed_at__isnull=False, completed_at__gte=low, completed_at__lt=high
        )
        .annotate(day=TruncDate("completed_at", tzinfo=tz))
        .values("day")
        .annotate(n=Count("id"))
    )
    for row in speaking:
        add(row["day"], TrackSkill.SPEAKING, row["n"], "prepPath")

    return sorted(days.values(), key=lambda r: r["date"])
