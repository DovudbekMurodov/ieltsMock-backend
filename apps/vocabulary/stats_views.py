"""Flashcard results, practice stats and the mistakes folder.

The client records every card a student answers ("knew it" / "didn't") and
sends them here in batches. Each result carries a client-generated id, so a
batch that is retried after a dropped connection is recognised and ignored.

A word ref is ``{"kind": "folder", "id": <UserWord.id>}`` or
``{"kind": "section", "id": <VocabularyWord.id>}``. A result for a word the
caller may not see (someone else's private or hidden folder, an unpublished
section, a deleted word) is skipped rather than rejected, because the client
may hold results for words that disappeared since they were answered.

Missing a word twice puts it into the student's mistakes folder; marking it
learned takes it out and starts its count again.
"""

from collections import Counter, defaultdict
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.models import PublishStatus
from apps.common.throttles import WriteThrottle

from .models import (
    FolderVisibility,
    UserWord,
    VocabularyCardResult,
    VocabularyMistake,
    VocabularySection,
    VocabularyWord,
    WordFolder,
)

MAX_RESULTS_PER_BATCH = 500
# Accepted client dates: [today - PAST_DAYS, today + FUTURE_DAYS]. The slack
# ahead covers clients whose local date is already tomorrow.
PAST_DAYS = 400
FUTURE_DAYS = 2
DEFAULT_STATS_DAYS = 371
MAX_STATS_DAYS = 400
MISTAKE_THRESHOLD = 2
MISTAKES_FOLDER_ID = "mistakes"
MISTAKES_FOLDER_NAME = "Xato so'zlar"

FOLDER = "folder"
SECTION = "section"
WORD_FIELD = {FOLDER: "user_word_id", SECTION: "section_word_id"}


# --- serializers -------------------------------------------------------------------


class StrictBooleanField(serializers.BooleanField):
    """Only a JSON true/false: "yes", 1 or "maybe" are a bad shape, not a guess."""

    def to_internal_value(self, data):
        if not isinstance(data, bool):
            self.fail("invalid", input=data)
        return data


class VocabWordRefSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=[FOLDER, SECTION])
    id = serializers.IntegerField(min_value=1)


class VocabCardResultSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=64, trim_whitespace=False)
    word = VocabWordRefSerializer()
    known = StrictBooleanField()
    day = serializers.DateField()
    at = serializers.DateTimeField(required=False, allow_null=True)


class VocabCardResultsInSerializer(serializers.Serializer):
    results = serializers.ListField(
        child=VocabCardResultSerializer(),
        min_length=1,
        max_length=MAX_RESULTS_PER_BATCH,
    )


class VocabMistakeLearnedInSerializer(serializers.Serializer):
    word = VocabWordRefSerializer()


# --- visibility --------------------------------------------------------------------


def _visible_folder_q(user, prefix: str = "") -> Q:
    """Folders the user may see: their own, or public and not hidden by staff."""
    return Q(**{f"{prefix}owner": user}) | Q(
        **{f"{prefix}visibility": FolderVisibility.PUBLIC, f"{prefix}is_hidden": False}
    )


def _visible_user_words(user):
    return UserWord.objects.filter(_visible_folder_q(user, "folder__"))


def _visible_section_words():
    return VocabularyWord.objects.filter(section__status=PublishStatus.PUBLISHED)


def _mistakes_in_folder(user):
    """The words in the user's mistakes folder that they can still see."""
    return VocabularyMistake.objects.filter(user=user, in_folder=True).filter(
        _visible_folder_q(user, "user_word__folder__")
        | Q(section_word__section__status=PublishStatus.PUBLISHED)
    )


def _ref_of(obj) -> tuple[str, int]:
    if obj.user_word_id is not None:
        return FOLDER, obj.user_word_id
    return SECTION, obj.section_word_id


# --- card results ------------------------------------------------------------------


def _count_misses(user, misses: Counter, now):
    """Add new misses to each word's count and file the ones that reach the threshold.

    The caller holds the per-user lock, so the read-modify-write below cannot
    interleave with another batch from the same user.
    """
    folder_ids = [pk for kind, pk in misses if kind == FOLDER]
    section_ids = [pk for kind, pk in misses if kind == SECTION]
    existing = {
        _ref_of(m): m
        for m in VocabularyMistake.objects.select_for_update().filter(
            Q(user_word_id__in=folder_ids) | Q(section_word_id__in=section_ids), user=user
        )
    }

    created, changed = [], []
    for (kind, pk), count in misses.items():
        mistake = existing.get((kind, pk))
        if mistake is None:
            mistake = VocabularyMistake(user=user, **{WORD_FIELD[kind]: pk})
            created.append(mistake)
        else:
            changed.append(mistake)
        mistake.misses += count
        if mistake.misses >= MISTAKE_THRESHOLD and not mistake.in_folder:
            mistake.in_folder = True
            mistake.added_at = now

    VocabularyMistake.objects.bulk_create(created)
    VocabularyMistake.objects.bulk_update(changed, ["misses", "in_folder", "added_at"])


@extend_schema(
    operation_id="recordVocabularyCardResults",
    summary="Record a batch of flashcard results",
    description=(
        "Idempotent on each result's client id. Results for words the caller may not "
        "see, or with a day outside the accepted range, are skipped. A word missed "
        f"{MISTAKE_THRESHOLD} times enters the mistakes folder."
    ),
    request=VocabCardResultsInSerializer,
    responses={200: dict},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
@transaction.atomic
def card_results(request):
    serializer = VocabCardResultsInSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    items = serializer.validated_data["results"]
    user = request.user

    # One batch per user at a time: a retry racing the original then finds the
    # original's rows and cannot count the same miss twice.
    list(get_user_model().objects.select_for_update().filter(pk=user.pk).values_list("pk"))

    seen = set(
        VocabularyCardResult.objects.filter(
            user=user, client_id__in={item["id"] for item in items}
        ).values_list("client_id", flat=True)
    )
    wanted = defaultdict(set)
    for item in items:
        wanted[item["word"]["kind"]].add(item["word"]["id"])
    allowed = {
        (FOLDER, pk)
        for pk in _visible_user_words(user)
        .filter(id__in=wanted[FOLDER])
        .values_list("id", flat=True)
    } | {
        (SECTION, pk)
        for pk in _visible_section_words()
        .filter(id__in=wanted[SECTION])
        .values_list("id", flat=True)
    }

    now = timezone.now()
    today = timezone.localdate()
    earliest, latest = today - timedelta(days=PAST_DAYS), today + timedelta(days=FUTURE_DAYS)

    rows, misses = [], Counter()
    duplicates = skipped = 0
    for item in items:
        if item["id"] in seen:
            duplicates += 1
            continue
        ref = (item["word"]["kind"], item["word"]["id"])
        if ref not in allowed or not earliest <= item["day"] <= latest:
            skipped += 1
            continue
        seen.add(item["id"])
        rows.append(
            VocabularyCardResult(
                user=user,
                client_id=item["id"],
                known=item["known"],
                day=item["day"],
                answered_at=item.get("at") or now,
                **{WORD_FIELD[ref[0]]: ref[1]},
            )
        )
        if not item["known"]:
            misses[ref] += 1

    VocabularyCardResult.objects.bulk_create(rows)
    if misses:
        _count_misses(user, misses, now)
    return Response({"accepted": len(rows), "duplicates": duplicates, "skipped": skipped})


# --- stats -------------------------------------------------------------------------


def _stats_days(request) -> int:
    raw = request.query_params.get("days")
    if raw in (None, ""):
        return DEFAULT_STATS_DAYS
    try:
        days = int(raw)
    except ValueError:
        raise ValidationError({"days": "Give a whole number of days."}) from None
    return min(max(days, 1), MAX_STATS_DAYS)


def _latest_per_word(results, kind: str) -> list[tuple[int, int, bool]]:
    """(word id, lesson pk, known) from each word's most recent result."""
    field = WORD_FIELD[kind]
    lesson = "user_word__folder_id" if kind == FOLDER else "section_word__section_id"
    return list(
        results.filter(**{f"{field}__isnull": False})
        .order_by(field, "-answered_at", "-id")
        .distinct(field)
        .values_list(field, lesson, "known")
    )


def _lesson_tallies(latest) -> dict[int, list[int]]:
    tallies = defaultdict(lambda: [0, 0])
    for _word, lesson, known in latest:
        tallies[lesson][0] += 1
        tallies[lesson][1] += known
    return tallies


@extend_schema(
    operation_id="getVocabularyStats",
    summary="My flashcard practice: results per day, totals and per-lesson progress",
    parameters=[
        OpenApiParameter(
            "days",
            OpenApiTypes.INT,
            description=(
                f"Window for `days`, counted back from today "
                f"(default {DEFAULT_STATS_DAYS}, max {MAX_STATS_DAYS})."
            ),
        )
    ],
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def stats(request):
    user = request.user
    window = _stats_days(request)
    since = timezone.localdate() - timedelta(days=window - 1)
    results = VocabularyCardResult.objects.filter(user=user)

    days = [
        {"date": row["day"], "total": row["total"], "known": row["known"]}
        for row in results.filter(day__gte=since)
        .values("day")
        .annotate(total=Count("id"), known=Count("id", filter=Q(known=True)))
        .order_by("day")
    ]

    counts = results.aggregate(total=Count("id"), known=Count("id", filter=Q(known=True)))
    latest_folder = _latest_per_word(results, FOLDER)
    latest_section = _latest_per_word(results, SECTION)
    latest = latest_folder + latest_section

    folder_tallies = _lesson_tallies(latest_folder)
    section_tallies = _lesson_tallies(latest_section)
    lessons = []
    folders = (
        WordFolder.objects.filter(id__in=folder_tallies.keys())
        .filter(_visible_folder_q(user))
        .annotate(word_count=Count("words"))
    )
    for folder in folders:
        practised, known = folder_tallies[folder.id]
        lessons.append(
            {
                "kind": FOLDER,
                "id": folder.id,
                "name": folder.name,
                "wordCount": folder.word_count,
                "practised": practised,
                "known": known,
            }
        )
    sections = VocabularySection.objects.filter(
        id__in=section_tallies.keys(), status=PublishStatus.PUBLISHED
    ).only("id", "slug", "title", "published_payload")
    for section in sections:
        practised, known = section_tallies[section.id]
        lessons.append(
            {
                "kind": SECTION,
                "id": section.slug,
                "name": section.title,
                # What the student sees is the published payload, not the draft.
                "wordCount": (section.published_payload or {}).get("wordCount", 0),
                "practised": practised,
                "known": known,
            }
        )
    lessons.sort(key=lambda lesson: (lesson["name"].casefold(), lesson["kind"], str(lesson["id"])))

    return Response(
        {
            "days": days,
            "totals": {
                "results": counts["total"],
                "known": counts["known"],
                "unknown": counts["total"] - counts["known"],
                "wordsPractised": len(latest),
                "wordsKnown": sum(1 for _word, _lesson, known in latest if known),
                "mistakes": _mistakes_in_folder(user).count(),
            },
            "lessons": lessons,
        }
    )


# --- mistakes folder ---------------------------------------------------------------


def _mistake_word(mistake) -> dict:
    if mistake.user_word_id is not None:
        word, folder = mistake.user_word, mistake.user_word.folder
        return {
            "id": f"{FOLDER}:{word.id}",
            "word": {"kind": FOLDER, "id": word.id},
            "term": word.term,
            "translation": word.translation,
            "definition": word.definition,
            "example": word.example,
            "pos": word.pos,
            "misses": mistake.misses,
            "addedAt": mistake.added_at,
            "source": {"kind": FOLDER, "id": folder.id, "name": folder.name},
        }
    word, section = mistake.section_word, mistake.section_word.section
    return {
        "id": f"{SECTION}:{word.id}",
        "word": {"kind": SECTION, "id": word.id},
        "term": word.headword,
        "translation": "",
        "definition": word.definition,
        "example": word.example,
        "pos": word.pos,
        "misses": mistake.misses,
        "addedAt": mistake.added_at,
        "source": {"kind": SECTION, "id": section.slug, "name": section.title},
    }


@extend_schema(
    operation_id="getVocabularyMistakes",
    summary="My mistakes folder: words I have missed repeatedly, newest first",
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mistakes(request):
    rows = (
        _mistakes_in_folder(request.user)
        .select_related("user_word__folder", "section_word__section")
        .order_by("-added_at", "-id")
    )
    words = [_mistake_word(m) for m in rows]
    return Response(
        {
            "id": MISTAKES_FOLDER_ID,
            "name": MISTAKES_FOLDER_NAME,
            "wordCount": len(words),
            "words": words,
        }
    )


@extend_schema(
    operation_id="markVocabularyMistakeLearned",
    summary="Take a word out of my mistakes folder and reset its miss count",
    request=VocabMistakeLearnedInSerializer,
    responses={200: dict},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
@transaction.atomic
def mistake_learned(request):
    serializer = VocabMistakeLearnedInSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    ref = serializer.validated_data["word"]

    mistake = (
        VocabularyMistake.objects.select_for_update()
        .filter(user=request.user, **{WORD_FIELD[ref["kind"]]: ref["id"]})
        .first()
    )
    removed = False
    if mistake is not None:
        removed = mistake.in_folder
        if mistake.misses or mistake.in_folder or mistake.added_at:
            mistake.misses = 0
            mistake.in_folder = False
            mistake.added_at = None
            mistake.save(update_fields=["misses", "in_folder", "added_at"])
    return Response({"removed": removed})
