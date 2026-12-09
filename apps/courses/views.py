"""Student-facing course API.

Every rule is enforced here, not in the SPA: enrolment, unit order, stage
order, one submission for reading and listening, the 29/30 exercise gate, the
listening play limit, and the block. Answers are only ever sent back after the
stage they belong to has been submitted.
"""

import random
import secrets
from functools import wraps

from django.db import transaction
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.throttles import WriteThrottle

from . import grading
from .exercises import build_set
from .models import (
    BlockReason,
    ExerciseSet,
    Stage,
    StageAttempt,
    Unit,
    UnitProgress,
)
from .services import active_enrollment, block, stage_reached, unit_states

PLAYS_MAX = 2
TAGS = ["course"]


def error(code: str, detail: str, http_status: int):
    return Response({"detail": detail, "code": code}, status=http_status)


def enrolled(view):
    """Load the enrolment; refuse non-students, and writes from a blocked one."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        enrollment = active_enrollment(request.user)
        if enrollment is None:
            return error(
                "not_enrolled", "You do not have access to this course.", status.HTTP_403_FORBIDDEN
            )
        if request.method == "POST" and enrollment.is_blocked:
            return error(
                "blocked",
                "The test is blocked. Wait for the teacher to unblock it.",
                status.HTTP_423_LOCKED,
            )
        return view(request, enrollment, *args, **kwargs)

    return wrapper


def open_unit(enrollment, order):
    """(unit, progress, state) or an error Response for a locked unit."""
    for unit, progress, state in unit_states(enrollment.user, enrollment.level):
        if unit.order == order:
            if state == "locked":
                return None, error(
                    "unit_locked", "Finish the previous unit first.", status.HTTP_403_FORBIDDEN
                )
            return (unit, progress, state), None
    return None, error("not_found", "No such unit.", status.HTTP_404_NOT_FOUND)


def locked_progress(user, unit):
    return UnitProgress.objects.select_for_update().filter(user=user, unit=unit).first()


def stage_error(progress, expected):
    """Error Response when the student is not at ``expected``, else None."""
    if progress is None:
        return error("not_started", "Start the unit first.", status.HTTP_409_CONFLICT)
    if progress.stage == expected:
        return None
    if stage_reached(progress, expected):
        return error("already_submitted", "This stage is finished.", status.HTTP_409_CONFLICT)
    return error("wrong_stage", "Finish the current stage first.", status.HTTP_409_CONFLICT)


# --- payloads --------------------------------------------------------------------


def unit_row(unit, progress, state):
    p = progress
    return {
        "order": unit.order,
        "topic": unit.topic,
        "topicUz": unit.topic_uz,
        "state": state,
        "stage": p.stage if p else None,
        "readingScore": p.reading_score if p else None,
        "readingMax": (p.reading_max if p and p.reading_max else None),
        "vocabBest": p.vocab_best if p else None,
        "vocabMax": (p.vocab_max if p and p.vocab_max else None),
        "vocabTries": p.vocab_tries if p else 0,
        "listeningScore": p.listening_score if p else None,
        "listeningMax": (p.listening_max if p and p.listening_max else None),
    }


def latest_attempt(user, unit, stage):
    return StageAttempt.objects.filter(user=user, unit=unit, stage=stage).first()


def transcript(listening):
    return [{"speaker": line.get("speaker"), "text": line.get("text")} for line in listening.lines]


def unit_detail(request, enrollment, unit, progress, state):
    user = enrollment.user
    reading = getattr(unit, "reading", None)
    payload = {
        "order": unit.order,
        "topic": unit.topic,
        "topicUz": unit.topic_uz,
        "state": state,
        "stage": progress.stage if progress else None,
        "reading": {
            "title": reading.title if reading else "",
            "paragraphs": reading.paragraphs if reading else [],
            "questions": [
                {
                    "id": q.id,
                    "kind": q.kind,
                    "order": q.order,
                    "prompt": q.prompt,
                    "options": q.options or None,
                }
                for q in unit.questions.all()
            ],
        },
        "readingResult": None,
        "words": None,
        "exercises": {
            "best": progress.vocab_best if progress else None,
            "last": progress.vocab_last if progress else None,
            "max": 30,
            "tries": progress.vocab_tries if progress else 0,
            "passMark": grading.PASS_MARK,
        },
        "listening": None,
        "listeningResult": None,
    }

    if stage_reached(progress, Stage.WORDS):
        attempt = latest_attempt(user, unit, Stage.READING)
        if attempt:
            payload["readingResult"] = {
                "score": attempt.score,
                "max": attempt.max_score,
                "results": attempt.results,
            }
        payload["words"] = [
            {
                "id": w.id,
                "en": w.en,
                "synonym": w.synonym,
                "example": w.example,
                "uz": w.uz,
                "ru": w.ru,
            }
            for w in unit.words.all()
        ]

    listening = getattr(unit, "listening", None)
    if listening and stage_reached(progress, Stage.LISTENING):
        payload["listening"] = {
            "title": listening.title,
            "introUz": listening.intro_uz,
            "formTitle": listening.form_title,
            "items": [
                {"id": i.id, "order": i.order, "label": i.label} for i in listening.items.all()
            ],
            "hasAudio": listening.audio_id is not None,
            "playsUsed": progress.listening_plays,
            "playsMax": PLAYS_MAX,
        }
        if progress.stage == Stage.DONE:
            attempt = latest_attempt(user, unit, Stage.LISTENING)
            if attempt:
                payload["listeningResult"] = {
                    "score": attempt.score,
                    "max": attempt.max_score,
                    "results": attempt.results,
                    "transcript": transcript(listening),
                }
    return payload


def status_payload(enrollment):
    return {"status": enrollment.status, "blockedWhere": enrollment.blocked_where}


# --- endpoints -------------------------------------------------------------------


@extend_schema(operation_id="courseOverview", tags=TAGS, responses={200: dict})
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@enrolled
def overview(request, enrollment):
    rows = unit_states(enrollment.user, enrollment.level)
    return Response(
        {
            "level": {"code": enrollment.level.code, "title": enrollment.level.title},
            **status_payload(enrollment),
            "focusMode": enrollment.focus_mode,
            "completed": sum(1 for _, _, state in rows if state == "done"),
            "total": len(rows),
            "units": [unit_row(*row) for row in rows],
        }
    )


@extend_schema(operation_id="courseUnit", tags=TAGS, responses={200: dict})
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@enrolled
def unit_view(request, enrollment, order):
    found, failure = open_unit(enrollment, order)
    if failure:
        return failure
    return Response(unit_detail(request, enrollment, *found))


@extend_schema(operation_id="courseUnitStart", tags=TAGS, request=None, responses={200: dict})
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@enrolled
def start(request, enrollment, order):
    found, failure = open_unit(enrollment, order)
    if failure:
        return failure
    unit, progress, state = found
    if progress is None:
        progress, _ = UnitProgress.objects.get_or_create(user=enrollment.user, unit=unit)
        state = "in_progress"
    return Response(unit_detail(request, enrollment, unit, progress, state))


class AnswersSerializer(serializers.Serializer):
    answers = serializers.DictField()


@extend_schema(
    operation_id="courseReadingSubmit", tags=TAGS, request=AnswersSerializer, responses={200: dict}
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
@enrolled
def reading_submit(request, enrollment, order):
    found, failure = open_unit(enrollment, order)
    if failure:
        return failure
    unit = found[0]
    body = AnswersSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    answers = body.validated_data["answers"]

    with transaction.atomic():
        progress = locked_progress(enrollment.user, unit)
        failure = stage_error(progress, Stage.READING)
        if failure:
            return failure
        marked = grading.mark_reading(unit.questions.all(), answers)
        StageAttempt.objects.create(
            user=enrollment.user,
            unit=unit,
            stage=Stage.READING,
            payload=answers,
            results=marked["results"],
            score=marked["score"],
            max_score=marked["max"],
        )
        progress.reading_score = marked["score"]
        progress.reading_max = marked["max"]
        progress.stage = Stage.WORDS
        progress.save(update_fields=["reading_score", "reading_max", "stage"])
    return Response(marked)


@extend_schema(operation_id="courseWordsDone", tags=TAGS, request=None, responses={200: dict})
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@enrolled
def words_done(request, enrollment, order):
    found, failure = open_unit(enrollment, order)
    if failure:
        return failure
    with transaction.atomic():
        progress = locked_progress(enrollment.user, found[0])
        failure = stage_error(progress, Stage.WORDS)
        if failure:
            return failure
        progress.stage = Stage.EXERCISES
        progress.save(update_fields=["stage"])
    return Response({"stage": progress.stage})


class ExerciseSubmitSerializer(serializers.Serializer):
    setId = serializers.IntegerField()
    answers = serializers.DictField()


@extend_schema(
    methods=["GET"], operation_id="courseExercisesNewSet", tags=TAGS, responses={200: dict}
)
@extend_schema(
    methods=["POST"],
    operation_id="courseExercisesSubmit",
    tags=TAGS,
    request=ExerciseSubmitSerializer,
    responses={200: dict},
)
@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
@enrolled
def exercises(request, enrollment, order):
    found, failure = open_unit(enrollment, order)
    if failure:
        return failure
    unit, progress, _ = found
    if request.method == "GET":
        failure = stage_error(progress, Stage.EXERCISES)
        if failure:
            return failure
        seed = secrets.randbits(48)
        words = list(unit.words.values("en", "uz", "synonym", "example"))
        # Shuffling only; the key is secret because it never leaves the server.
        questions, key = build_set(words, random.Random(seed))  # noqa: S311
        exercise_set = ExerciseSet.objects.create(
            user=enrollment.user, unit=unit, seed=seed, questions=questions, key=key
        )
        return Response({"setId": exercise_set.id, "questions": questions})

    body = ExerciseSubmitSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    with transaction.atomic():
        progress = locked_progress(enrollment.user, unit)
        failure = stage_error(progress, Stage.EXERCISES)
        if failure:
            return failure
        exercise_set = (
            ExerciseSet.objects.select_for_update()
            .filter(pk=body.validated_data["setId"], user=enrollment.user, unit=unit)
            .first()
        )
        if exercise_set is None:
            return error("not_found", "No such exercise set.", status.HTTP_404_NOT_FOUND)
        if exercise_set.used:
            return error(
                "already_submitted", "This set was already submitted.", status.HTTP_409_CONFLICT
            )
        answers = body.validated_data["answers"]
        marked = grading.mark_exercises(exercise_set.key, answers)
        exercise_set.used = True
        exercise_set.save(update_fields=["used"])
        StageAttempt.objects.create(
            user=enrollment.user,
            unit=unit,
            stage=Stage.EXERCISES,
            payload={"setId": exercise_set.id, "answers": answers},
            results=marked["results"],
            score=marked["score"],
            max_score=marked["max"],
        )
        progress.vocab_tries += 1
        progress.vocab_last = marked["score"]
        progress.vocab_max = marked["max"]
        progress.vocab_best = max(progress.vocab_best or 0, marked["score"])
        if marked["passed"]:
            progress.stage = Stage.LISTENING
        progress.save()
    return Response(
        {
            **marked,
            "best": progress.vocab_best,
            "tries": progress.vocab_tries,
            "passMark": grading.PASS_MARK,
        }
    )


@extend_schema(operation_id="courseListeningPlay", tags=TAGS, request=None, responses={200: dict})
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@enrolled
def listening_play(request, enrollment, order):
    found, failure = open_unit(enrollment, order)
    if failure:
        return failure
    unit = found[0]
    listening = getattr(unit, "listening", None)
    if listening is None:
        return error("not_found", "This unit has no listening.", status.HTTP_404_NOT_FOUND)
    with transaction.atomic():
        progress = locked_progress(enrollment.user, unit)
        failure = stage_error(progress, Stage.LISTENING)
        if failure:
            return failure
        if progress.listening_plays >= PLAYS_MAX:
            return error(
                "no_plays_left", "The recording can be played twice.", status.HTTP_409_CONFLICT
            )
        progress.listening_plays += 1
        progress.save(update_fields=["listening_plays"])

    audio_url = None
    lines = None
    if listening.audio_id and listening.audio.file:
        audio_url = request.build_absolute_uri(listening.audio.file.url)
    else:
        lines = transcript(listening)
    return Response(
        {
            "playsUsed": progress.listening_plays,
            "playsMax": PLAYS_MAX,
            "audioUrl": audio_url,
            "lines": lines,
        }
    )


@extend_schema(
    operation_id="courseListeningSubmit",
    tags=TAGS,
    request=AnswersSerializer,
    responses={200: dict},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
@enrolled
def listening_submit(request, enrollment, order):
    found, failure = open_unit(enrollment, order)
    if failure:
        return failure
    unit = found[0]
    listening = getattr(unit, "listening", None)
    if listening is None:
        return error("not_found", "This unit has no listening.", status.HTTP_404_NOT_FOUND)
    body = AnswersSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    answers = body.validated_data["answers"]

    with transaction.atomic():
        progress = locked_progress(enrollment.user, unit)
        failure = stage_error(progress, Stage.LISTENING)
        if failure:
            return failure
        marked = grading.mark_listening(listening.items.all(), answers)
        StageAttempt.objects.create(
            user=enrollment.user,
            unit=unit,
            stage=Stage.LISTENING,
            payload=answers,
            results=marked["results"],
            score=marked["score"],
            max_score=marked["max"],
        )
        progress.listening_score = marked["score"]
        progress.listening_max = marked["max"]
        progress.stage = Stage.DONE
        progress.done_at = timezone.now()
        progress.save(update_fields=["listening_score", "listening_max", "stage", "done_at"])

    next_unit = (
        Unit.objects.filter(level=unit.level, order__gt=unit.order)
        .order_by("order")
        .values_list("order", flat=True)
        .first()
    )
    return Response({**marked, "transcript": transcript(listening), "nextUnit": next_unit})


class BlockSerializer(serializers.Serializer):
    unit = serializers.IntegerField(required=False, allow_null=True)
    stage = serializers.ChoiceField(choices=Stage.choices, required=False, allow_blank=True)
    reason = serializers.ChoiceField(choices=BlockReason.choices, default=BlockReason.TAB)


@extend_schema(
    operation_id="courseBlock", tags=TAGS, request=BlockSerializer, responses={200: dict}
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
def block_view(request):
    # Not behind @enrolled's 423: a blocked student's second report is a no-op,
    # not an error.
    enrollment = active_enrollment(request.user)
    if enrollment is None:
        return error(
            "not_enrolled", "You do not have access to this course.", status.HTTP_403_FORBIDDEN
        )
    body = BlockSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    unit = None
    if body.validated_data.get("unit"):
        unit = Unit.objects.filter(
            level=enrollment.level, order=body.validated_data["unit"]
        ).first()
    enrollment = block(
        enrollment,
        unit=unit,
        stage=body.validated_data.get("stage", ""),
        reason=body.validated_data["reason"],
    )
    return Response(status_payload(enrollment))


@extend_schema(operation_id="courseStatus", tags=TAGS, responses={200: dict})
@api_view(["GET"])
@permission_classes([IsAuthenticated])
@enrolled
def status_view(request, enrollment):
    """Polled every few seconds; doubles as the heartbeat for the live panel."""
    doing = (request.query_params.get("doing") or "")[:80]
    type(enrollment).objects.filter(pk=enrollment.pk).update(last_seen=timezone.now(), doing=doing)
    return Response(status_payload(enrollment))
