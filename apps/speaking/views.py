from django.shortcuts import get_object_or_404
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from apps.common.listcache import cached_list, fingerprint
from apps.common.models import PublishStatus
from apps.content.access import cache_for_viewer, visible_payloads, visible_q
from apps.content.models import Pack

from .models import SpeakingTopic
from .publishing import build_topic_payload

MAX_AGE = 300


def _published():
    return SpeakingTopic.objects.filter(status=PublishStatus.PUBLISHED)


def _build_list():
    topics = (
        _published()
        .select_related("pack", "cue_card")
        .order_by("pack__order", "pack_position", "order", "title")
        .prefetch_related("items")
    )
    return [build_topic_payload(t) for t in topics]


@extend_schema(
    operation_id="listSpeakingTopics",
    summary="List published speaking topics",
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def topic_list(request):
    results = cached_list(
        "speaking",
        fingerprint(_published(), SpeakingTopic.objects.all(), Pack.objects.all()),
        _build_list,
    )
    results = visible_payloads(results, request.user)
    response = Response({"count": len(results), "results": results})
    return cache_for_viewer(response, request, max_age=MAX_AGE)


@extend_schema(
    operation_id="getSpeakingTopic",
    summary="Fetch one speaking topic",
    responses={200: dict},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def topic_detail(request, slug):
    topic = get_object_or_404(
        _published().filter(visible_q(request.user)).prefetch_related("items", "cue_card"),
        slug=slug,
    )
    response = Response(build_topic_payload(topic))
    return cache_for_viewer(response, request, max_age=MAX_AGE)
