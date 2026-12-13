"""A test's usage block: record a view, read the statistics.

The start screen POSTs ``view`` when it opens. That records at most one view
per viewer per test per day and answers with the same block ``stats`` serves,
so the screen needs one request. Both 404 for a test the reader may not see,
exactly like the test itself.
"""

from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.accounts.guest import read_guest_id
from apps.common.models import PublishStatus
from apps.content.access import visible_q
from apps.content.models import Test

from .usage import record_view, usage_stats, viewer_key
from .views import EventThrottle


def _visible_test(request, slug):
    return get_object_or_404(
        Test.objects.filter(
            visible_q(request.user),
            status=PublishStatus.PUBLISHED,
            published_payload__isnull=False,
        ).only("pk", "slug"),
        slug=slug,
    )


def _stats_response(request, test, guest_id):
    response = Response(usage_stats(test, user=request.user, guest_id=guest_id))
    # Holds the reader's own results, and moves on every submission.
    response["Cache-Control"] = "private, no-store"
    return response


@extend_schema(
    operation_id="getTestStats",
    summary="Usage statistics for one test",
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def test_stats(request, slug):
    test = _visible_test(request, slug)
    return _stats_response(request, test, read_guest_id(request))


@extend_schema(
    operation_id="recordTestView",
    summary="Count a view of one test and return its statistics",
    description="At most one view per user or guest per test per day is counted.",
    request=None,
    responses={200: dict},
)
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([EventThrottle])
def test_view(request, slug):
    test = _visible_test(request, slug)
    guest_id = read_guest_id(request)
    record_view(test, viewer_key(request, guest_id))
    return _stats_response(request, test, guest_id)
