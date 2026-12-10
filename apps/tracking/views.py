"""Practice track API: the student's own log of results, by day.

Signed-in students only, and every row is private to its owner. Another
student's entry is a 404, never a 403, so ids cannot be probed.
"""

import datetime

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.throttles import WriteThrottle

from .activity import day_counts, parse_tz, prep_path_items
from .models import TrackEntry, TrackSkill
from .scoring import MAX_CLIENT_ID, validate_entry

DEFAULT_DAYS = 60
MAX_DAYS = 400
MAX_PER_DAY = 100
TREND_SIZE = 30


class UnsafeWriteThrottle(WriteThrottle):
    """The write ceiling, applied only to writes so reading stays cheap."""

    def allow_request(self, request, view):
        if request.method in ("GET", "HEAD", "OPTIONS"):
            return True
        return super().allow_request(request, view)


def _server_today() -> datetime.date:
    return timezone.localdate()


def _client_today(request) -> datetime.date:
    """The student's own today, trusted within a day of the server's.

    The student's day is what they see on their phone; a time zone either side
    of the server's can be a day off, but no more.
    """
    server = _server_today()
    raw = request.query_params.get("today")
    if not raw:
        return server
    try:
        day = datetime.date.fromisoformat(raw)
    except ValueError:
        return server
    return min(max(day, server - datetime.timedelta(days=1)), server + datetime.timedelta(days=1))


def entry_payload(entry: TrackEntry) -> dict:
    return {
        "id": entry.id,
        "clientId": entry.client_id or None,
        "skill": entry.skill,
        "date": entry.date.isoformat(),
        "title": entry.title,
        "minutes": entry.minutes,
        "comment": entry.comment,
        "correct": entry.correct,
        "total": entry.total,
        "pct": entry.pct,
        "module": entry.module,
        "task": entry.task,
        "topic": entry.topic,
        "band": str(entry.band) if entry.band is not None else None,
        "criteria": entry.criteria or {},
        "wordCount": entry.word_count,
        "scoredBy": entry.scored_by,
        "createdAt": entry.created_at,
        "updatedAt": entry.updated_at,
    }


def _editable_payload(entry: TrackEntry) -> dict:
    """The entry in request shape, so a PATCH can be validated as a whole."""
    payload = entry_payload(entry)
    return {
        key: payload[key]
        for key in (
            "skill",
            "date",
            "title",
            "minutes",
            "comment",
            "correct",
            "total",
            "module",
            "task",
            "topic",
            "band",
            "criteria",
            "wordCount",
            "scoredBy",
        )
    }


def _check_day_limit(user, day, exclude_pk=None):
    entries = TrackEntry.objects.filter(user=user, date=day)
    if exclude_pk is not None:
        entries = entries.exclude(pk=exclude_pk)
    if entries.count() >= MAX_PER_DAY:
        raise ValidationError({"date": f"At most {MAX_PER_DAY} results a day."})


def _client_id(data) -> str:
    value = data.get("clientId") if isinstance(data, dict) else None
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > MAX_CLIENT_ID:
        raise ValidationError({"clientId": f"At most {MAX_CLIENT_ID} characters."})
    return value


def _parse_day(raw, field):
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError as exc:
        raise ValidationError({field: "Use YYYY-MM-DD."}) from exc


# --- entries -----------------------------------------------------------------------


@extend_schema(
    methods=["GET"],
    operation_id="listTrackEntries",
    summary="My practice results in a date range (default: the last 60 days)",
    responses={200: dict},
)
@extend_schema(
    methods=["POST"],
    operation_id="createTrackEntry",
    summary="Log a practice result",
    request=dict,
    responses={201: dict, 200: dict},
)
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([UnsafeWriteThrottle])
def entries(request):
    if request.method == "POST":
        return _create(request)

    params = request.query_params
    start, end = _range(request, default_days=DEFAULT_DAYS)
    skill = _skill_param(params)

    rows = TrackEntry.objects.filter(user=request.user, date__gte=start, date__lte=end)
    if skill:
        rows = rows.filter(skill=skill)

    results = [entry_payload(e) for e in rows]
    body = {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "count": len(results),
        # Lets the page offer "older days" only when there are any.
        "hasOlder": TrackEntry.objects.filter(user=request.user, date__lt=start).exists(),
        "results": results,
    }
    if params.get("include") == "prepPath":
        body["prepPath"] = prep_path_items(
            request.user, start, end, parse_tz(params.get("tz")), skill
        )
    return Response(body)


def _skill_param(params):
    skill = params.get("skill")
    if skill and skill not in TrackSkill.values:
        raise ValidationError({"skill": "Unknown skill."})
    return skill or None


def _range(request, *, default_days):
    """from/to (or a single date) from the query string, checked."""
    params = request.query_params
    if params.get("date"):
        day = _parse_day(params["date"], "date")
        return day, day
    today = _client_today(request)
    end = _parse_day(params["to"], "to") if params.get("to") else today
    start = (
        _parse_day(params["from"], "from")
        if params.get("from")
        else end - datetime.timedelta(days=default_days - 1)
    )
    if start > end:
        raise ValidationError({"from": "Must not be after 'to'."})
    if (end - start).days >= MAX_DAYS:
        raise ValidationError({"from": f"At most {MAX_DAYS} days at once."})
    return start, end


@extend_schema(
    operation_id="trackDays",
    summary="Results per day (manual and PrepPath, by skill) for a calendar",
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def days(request):
    start, end = _range(request, default_days=DEFAULT_DAYS)
    tz = parse_tz(request.query_params.get("tz"))
    return Response(
        {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "days": day_counts(request.user, start, end, tz),
        }
    )


def _create(request):
    client_id = _client_id(request.data)
    if client_id:
        existing = TrackEntry.objects.filter(user=request.user, client_id=client_id).first()
        if existing is not None:
            # A retry of an entry that already arrived: answer as if it were new.
            return Response(entry_payload(existing), status=status.HTTP_200_OK)

    fields = validate_entry(request.data, _server_today())
    _check_day_limit(request.user, fields["date"])
    try:
        with transaction.atomic():
            entry = TrackEntry.objects.create(user=request.user, client_id=client_id, **fields)
    except IntegrityError:
        # Two copies of the same offline entry raced each other.
        entry = TrackEntry.objects.get(user=request.user, client_id=client_id)
        return Response(entry_payload(entry), status=status.HTTP_200_OK)
    return Response(entry_payload(entry), status=status.HTTP_201_CREATED)


@extend_schema(
    methods=["GET"],
    operation_id="getTrackEntry",
    summary="One of my results",
    responses={200: dict},
)
@extend_schema(
    methods=["PATCH"],
    operation_id="updateTrackEntry",
    summary="Change one of my results",
    request=dict,
    responses={200: dict},
)
@extend_schema(
    methods=["DELETE"],
    operation_id="deleteTrackEntry",
    summary="Delete one of my results",
    responses={204: None},
)
@api_view(["GET", "PATCH", "DELETE"])
@permission_classes([IsAuthenticated])
@throttle_classes([UnsafeWriteThrottle])
def entry_detail(request, pk):
    entry = get_object_or_404(TrackEntry, pk=pk, user=request.user)

    if request.method == "GET":
        return Response(entry_payload(entry))

    if request.method == "DELETE":
        entry.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    if not isinstance(request.data, dict):
        raise ValidationError({"detail": "Expected an object."})
    merged = {**_editable_payload(entry), **request.data}
    fields = validate_entry(merged, _server_today())
    if fields["date"] != entry.date:
        _check_day_limit(request.user, fields["date"], exclude_pk=entry.pk)
    for name, value in fields.items():
        setattr(entry, name, value)
    entry.save()
    return Response(entry_payload(entry))


# --- summary -----------------------------------------------------------------------


def _window(points, since):
    chosen = [p for p in points if p["date"] >= since]
    bands = [p["band"] for p in chosen if p["band"] is not None]
    pcts = [p["pct"] for p in chosen if p["pct"] is not None]
    return {
        "count": len(chosen),
        "avgBand": round(sum(bands) / len(bands), 2) if bands else None,
        "avgPct": round(sum(pcts) / len(pcts), 1) if pcts else None,
        "minutes": sum(p["minutes"] or 0 for p in chosen),
    }


def _manual_point(entry):
    return {
        "key": f"entry-{entry.id}",
        "source": "manual",
        "date": entry.date,
        "at": entry.created_at,
        "band": float(entry.band) if entry.band is not None else None,
        "pct": entry.pct,
        "minutes": entry.minutes,
    }


def _prep_point(item):
    return {
        "key": item["key"],
        "source": "prepPath",
        "date": datetime.date.fromisoformat(item["date"]),
        "at": item["at"],
        "band": float(item["band"]) if item.get("band") is not None else None,
        "pct": item.get("pct"),
        "minutes": item.get("minutes"),
    }


@extend_schema(
    operation_id="trackSummary",
    summary=(
        "Per-skill averages for the last 7 and 30 days and the recent trend, "
        "counting both typed-in results and PrepPath tests"
    ),
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def summary(request):
    today = _client_today(request)
    tz = parse_tz(request.query_params.get("tz"))
    since30 = today - datetime.timedelta(days=29)
    since7 = today - datetime.timedelta(days=6)

    # PrepPath work from the last year, three queries for every skill at once.
    prep = [
        _prep_point(item) | {"skill": item["skill"]}
        for item in prep_path_items(
            request.user, today - datetime.timedelta(days=MAX_DAYS - 1), today, tz
        )
    ]

    skills = []
    for skill in TrackSkill.values:
        mine = TrackEntry.objects.filter(user=request.user, skill=skill, date__lte=today)
        recent = [_manual_point(e) for e in mine.filter(date__gte=since30)]
        latest = [
            _manual_point(e) for e in mine.order_by("-date", "-created_at", "-id")[:TREND_SIZE]
        ]
        site = [p for p in prep if p["skill"] == skill]

        window = recent + [p for p in site if p["date"] >= since30]
        trend = sorted(latest + site, key=lambda p: (p["date"], p["at"]))[-TREND_SIZE:]
        skills.append(
            {
                "skill": skill,
                "total": mine.count() + len(site),
                "last7": _window(window, since7),
                "last30": _window(window, since30),
                "trend": [
                    {
                        "key": p["key"],
                        "source": p["source"],
                        "date": p["date"].isoformat(),
                        "band": f"{p['band']:.1f}" if p["band"] is not None else None,
                        "pct": p["pct"],
                    }
                    for p in trend
                ],
            }
        )
    return Response({"today": today.isoformat(), "skills": skills})
