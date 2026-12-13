"""Writing submission API."""

from django.conf import settings
from django.core.cache import cache
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.accounts.guest import ensure_guest_id, read_guest_id, set_guest_cookie
from apps.analytics import events
from apps.analytics.tracking import record
from apps.common.models import PublishStatus
from apps.common.throttles import AnonWriteThrottle, WriteThrottle
from apps.content.access import visible_q

from . import ai_evaluation
from .models import (
    RevealPolicy,
    SubmissionStatus,
    WritingAIEvaluation,
    WritingSubmission,
    WritingTask,
    count_words,
    mark_submitted,
)
from .publishing import build_task_payload


class StartSubmissionSerializer(serializers.Serializer):
    taskId = serializers.SlugField()


class SaveSubmissionSerializer(serializers.Serializer):
    body = serializers.CharField(allow_blank=True, max_length=40000)
    timeSpentSeconds = serializers.IntegerField(required=False, min_value=0)
    selfAssessedBand = serializers.DecimalField(
        max_digits=2, decimal_places=1, required=False, allow_null=True
    )


def _serialize_ai(evaluation) -> dict | None:
    if evaluation is None:
        return None
    return {
        "taskAchievement": str(evaluation.task_achievement),
        "coherenceCohesion": str(evaluation.coherence_cohesion),
        "lexicalResource": str(evaluation.lexical_resource),
        "grammaticalRange": str(evaluation.grammatical_range),
        "overall": str(evaluation.overall),
        "summary": evaluation.summary,
        "weakPoints": evaluation.weak_points,
        "advice": evaluation.advice,
        "evaluatedAt": evaluation.created_at,
    }


def _serialize(submission) -> dict:
    feedback = getattr(submission, "feedback", None)
    return {
        "id": submission.id,
        "taskId": submission.task.slug,
        "status": submission.status,
        "body": submission.body,
        "wordCount": submission.word_count,
        "targetWords": submission.task.target_words,
        "meetsTarget": submission.meets_target,
        "timeSpentSeconds": submission.time_spent_seconds,
        "submittedAt": submission.submitted_at,
        "selfAssessedBand": (
            str(submission.self_assessed_band)
            if submission.self_assessed_band is not None
            else None
        ),
        "feedback": (
            {
                "taskAchievement": str(feedback.task_achievement),
                "coherenceCohesion": str(feedback.coherence_cohesion),
                "lexicalResource": str(feedback.lexical_resource),
                "grammaticalRange": str(feedback.grammatical_range),
                "overall": str(feedback.overall),
                "comment": feedback.comment,
                "gradedAt": feedback.created_at,
            }
            if feedback
            else None
        ),
        "taskNumber": submission.task.task_number,
        "aiEnabled": ai_evaluation.is_enabled(),
        "aiEvaluation": _serialize_ai(getattr(submission, "ai_evaluation", None)),
    }


def _owned(request, pk) -> WritingSubmission:
    from django.http import Http404

    submission = get_object_or_404(
        WritingSubmission.objects.select_related("task").prefetch_related(
            "feedback", "ai_evaluation"
        ),
        pk=pk,
    )
    user = request.user if request.user.is_authenticated else None
    if not submission.owned_by(user=user, guest_id=read_guest_id(request)) and not (
        request.user.is_authenticated and request.user.is_staff
    ):
        # 404 rather than 403 -- a 403 confirms the id is real.
        raise Http404
    return submission


@extend_schema(
    operation_id="startWritingSubmission",
    summary="Start or resume a writing submission",
    request=StartSubmissionSerializer,
    responses={201: dict},
)
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AnonWriteThrottle, WriteThrottle])
def start(request):
    serializer = StartSubmissionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    task = get_object_or_404(
        WritingTask.objects.filter(visible_q(request.user), status=PublishStatus.PUBLISHED),
        slug=serializer.validated_data["taskId"],
    )
    user = request.user if request.user.is_authenticated else None
    guest_id = None if user else ensure_guest_id(request)

    owner = {"user": user} if user else {"user__isnull": True, "guest_id": guest_id}
    submission = (
        WritingSubmission.objects.filter(
            task=task, status=SubmissionStatus.DRAFT, **owner
        ).first()
        or WritingSubmission.objects.create(task=task, user=user, guest_id=guest_id)
    )

    response = Response(_serialize(submission), status=status.HTTP_201_CREATED)
    if guest_id:
        set_guest_cookie(response, guest_id)
    return response


@extend_schema(
    operation_id="saveWritingSubmission",
    summary="Autosave a draft",
    request=SaveSubmissionSerializer,
    responses={200: dict},
)
@api_view(["PATCH"])
@permission_classes([AllowAny])
@throttle_classes([AnonWriteThrottle, WriteThrottle])
def save(request, pk):
    submission = _owned(request, pk)
    if submission.status != SubmissionStatus.DRAFT:
        return Response(
            {"detail": "This submission has already been sent for feedback."},
            status=status.HTTP_409_CONFLICT,
        )

    serializer = SaveSubmissionSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    submission.body = data["body"]
    submission.word_count = count_words(submission.body)
    submission.time_spent_seconds = data.get(
        "timeSpentSeconds", submission.time_spent_seconds
    )
    if "selfAssessedBand" in data:
        submission.self_assessed_band = data["selfAssessedBand"]
    submission.save()

    return Response(
        {"wordCount": submission.word_count, "meetsTarget": submission.meets_target}
    )


@extend_schema(
    operation_id="submitWriting",
    summary="Send a submission for feedback",
    request=None,
    responses={200: dict},
)
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([AnonWriteThrottle, WriteThrottle])
def submit(request, pk):
    submission = _owned(request, pk)
    if not submission.body.strip():
        return Response({"detail": "Write something first."}, status=400)

    mark_submitted(submission)
    record(
        events.WRITING_SUBMITTED,
        user=submission.user,
        anon_id=submission.guest_id,
        obj=submission.task,
        object_type="writingtask",
        skill="writing",
        props={"wordCount": submission.word_count, "submissionId": submission.id},
        request=request,
    )
    return Response(_serialize(submission))


@extend_schema(
    operation_id="getWritingModelAnswer",
    summary="Reveal the model answer",
    description=(
        "A task set to reveal after submission returns 409 until the student has "
        "submitted their own attempt. The check is server-side so it cannot be "
        "skipped by the client."
    ),
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def model_answer(request, pk):
    submission = _owned(request, pk)
    task = submission.task

    if (
        task.reveal_policy == RevealPolicy.AFTER_SUBMISSION
        and submission.status == SubmissionStatus.DRAFT
    ):
        return Response(
            {"detail": "Submit your own answer first."}, status=status.HTTP_409_CONFLICT
        )

    if submission.model_answer_revealed_at is None:
        submission.model_answer_revealed_at = timezone.now()
        submission.save(update_fields=["model_answer_revealed_at", "updated_at"])

    payload = build_task_payload(task, include_model_answers=True)
    return Response({"modelAnswers": payload["modelAnswers"]})


@extend_schema(
    operation_id="listMyWritingSubmissions",
    summary="This user's writing history",
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def mine(request):
    submissions = (
        WritingSubmission.objects.filter(user=request.user)
        .exclude(status=SubmissionStatus.DRAFT)
        .select_related("task")
        .prefetch_related("feedback", "ai_evaluation")
        .order_by("-submitted_at")[:100]
    )
    results = [_serialize(s) for s in submissions]
    return Response({"count": len(results), "results": results})


# Too short to say anything useful about, and not worth paying for.
AI_MIN_WORDS = 50
_AI_LOCK_SECONDS = 90


def _start_of_today():
    return timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)


def _ai_error(code: str, detail: str, http_status: int, **extra) -> Response:
    return Response({"code": code, "detail": detail, **extra}, status=http_status)


@extend_schema(
    operation_id="evaluateWritingWithAI",
    summary="Estimate the band of a submitted answer with Claude",
    description=(
        "Signed-in students only. The first call for a submission asks Claude and "
        "stores the result; later calls return the stored result without calling "
        "the API. Errors carry a `code`: ai_disabled (503), not_submitted (409), "
        "too_short (400), daily_limit or site_limit (429), in_progress (409), "
        "failed (502)."
    ),
    request=None,
    responses={200: dict, 201: dict},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
def evaluate(request, pk):
    if not ai_evaluation.is_enabled():
        return _ai_error(
            "ai_disabled", "AI evaluation is not available right now.", 503
        )

    submission = _owned(request, pk)
    existing = getattr(submission, "ai_evaluation", None)
    if existing is not None:
        return Response(_serialize_ai(existing))

    if submission.status == SubmissionStatus.DRAFT:
        return _ai_error("not_submitted", "Submit your answer first.", 409)
    if submission.word_count < AI_MIN_WORDS:
        return _ai_error(
            "too_short",
            f"Write at least {AI_MIN_WORDS} words to get an AI estimate.",
            400,
            minWords=AI_MIN_WORDS,
        )

    today = WritingAIEvaluation.objects.filter(created_at__gte=_start_of_today())
    limit = settings.WRITING_AI_DAILY_LIMIT
    used = today.filter(requested_by=request.user).count()
    if used >= limit and not request.user.is_staff:
        return _ai_error(
            "daily_limit",
            f"You have used all {limit} AI evaluations for today. Try again tomorrow.",
            429,
            limit=limit,
        )
    if today.count() >= settings.WRITING_AI_SITE_DAILY_LIMIT:
        return _ai_error(
            "site_limit", "AI evaluation is busy today. Try again tomorrow.", 429
        )

    # A double click must not pay twice.
    lock = f"writing-ai-eval:{submission.pk}"
    if not cache.add(lock, 1, timeout=_AI_LOCK_SECONDS):
        return _ai_error("in_progress", "This answer is already being evaluated.", 409)
    try:
        try:
            result = ai_evaluation.evaluate(submission)
        except ai_evaluation.EvaluationFailed:
            return _ai_error(
                "failed", "The AI could not evaluate this answer. Try again later.", 502
            )
        evaluation, _ = WritingAIEvaluation.objects.get_or_create(
            submission=submission,
            defaults={
                "requested_by": request.user,
                "task_achievement": result.task_achievement,
                "coherence_cohesion": result.coherence_cohesion,
                "lexical_resource": result.lexical_resource,
                "grammatical_range": result.grammatical_range,
                "overall": result.overall,
                "summary": result.summary,
                "weak_points": result.weak_points,
                "advice": result.advice,
                "model": result.model,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
            },
        )
    finally:
        cache.delete(lock)

    payload = _serialize_ai(evaluation)
    payload["remainingToday"] = max(limit - used - 1, 0)
    return Response(payload, status=status.HTTP_201_CREATED)
