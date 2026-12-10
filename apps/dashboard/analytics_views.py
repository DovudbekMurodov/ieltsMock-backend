"""Analytics pages.

The overview reads the source tables through insights.py (grouped queries,
cached for a few minutes). Question quality and per-test pages read the
rollup tables.
"""


from django.db.models import Avg, Count, F, Q, Sum
from django.shortcuts import get_object_or_404, render

from apps.analytics.models import QuestionStat, TestStat
from apps.attempts.models import AttemptStatus, TestAttempt
from apps.content.models import Question, Test

from .access import staff_required
from .nav import page_context


@staff_required
def analytics_overview(request):
    from django.contrib.auth import get_user_model

    from apps.accounts.models import DashboardSection

    from . import insights
    from .permissions import sections_of

    period = insights.parse_period(request.GET)
    allowed = sections_of(request.user)
    data = insights.build(period, include_course=DashboardSection.COURSE in allowed)

    # Names for the streak leaders: one query for the handful of ids.
    ids = [uid for _, uid in data["overview"]["streaks"]]
    people = get_user_model().objects.in_bulk(ids)
    streaks = [(days, people[uid]) for days, uid in data["overview"]["streaks"] if uid in people]

    return render(
        request,
        "dashboard/analytics.html",
        page_context(
            request,
            period=period,
            presets=insights.PRESETS,
            data=data,
            streaks=streaks,
            can_students=DashboardSection.STUDENTS in allowed,
            can_course=DashboardSection.COURSE in allowed,
        ),
    )


@staff_required
def question_analysis(request):
    """Which items are broken.

    Accuracy alone is not the signal -- a hard question is legitimate. What is
    suspicious is an item nearly everyone misses (usually a wrong key or an
    ambiguous prompt) or one nobody misses (usually a giveaway).
    """
    minimum = int(request.GET.get("min", 5))

    stats = (
        Question.objects.annotate(
            seen=Sum("stats__seen"),
            correct=Sum("stats__correct"),
        )
        .filter(seen__gte=minimum)
        .select_related("test", "group")
        .annotate(accuracy=100.0 * F("correct") / F("seen"))
    )

    return render(
        request,
        "dashboard/question_analysis.html",
        page_context(
            request,
            minimum=minimum,
            too_hard=stats.filter(accuracy__lt=25).order_by("accuracy")[:20],
            too_easy=stats.filter(accuracy__gt=95).order_by("-accuracy")[:20],
            counted=stats.count(),
            by_type=(
                QuestionStat.objects.values(type=F("question__group__type"))
                .annotate(seen=Sum("seen"), correct=Sum("correct"))
                .order_by("type")
            ),
        ),
    )


@staff_required
def test_analytics(request, slug):
    test = get_object_or_404(Test, slug=slug)
    attempts = TestAttempt.objects.filter(test=test).exclude(status=AttemptStatus.IN_PROGRESS)

    questions = (
        Question.objects.filter(test=test)
        .annotate(
            seen=Count("attemptanswer"),
            correct=Count("attemptanswer", filter=Q(attemptanswer__is_correct=True)),
        )
        .select_related("group")
        .order_by("number")
    )

    return render(
        request,
        "dashboard/test_analytics.html",
        page_context(
            request,
            test=test,
            attempts=attempts.count(),
            avg_percent=attempts.aggregate(v=Avg("percent"))["v"],
            questions=questions,
            stats=TestStat.objects.filter(test=test).order_by("-date")[:30],
        ),
    )
