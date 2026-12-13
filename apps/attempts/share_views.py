"""Share links for finished attempts.

The owner turns a link on, sends it to anyone, and sees who opened it. Only
signed-in users can open a link, so every visit has a name the owner can
block. A blocked user, a link that was turned off and a token that never
existed all look the same to a stranger except for the block, which says so:
the person blocked already knows the link is real.
"""

from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.throttles import WriteThrottle

from .models import AttemptShare, AttemptShareViewer, AttemptStatus, TestAttempt
from .views import review_payload


def _display_name(user) -> str:
    """A name the owner can recognise, without handing out the full email."""
    name = user.get_full_name().strip()
    if name:
        return name
    if user.username:
        return f"@{user.username}"
    if user.email:
        local, _, domain = user.email.partition("@")
        return f"{local[:2]}***@{domain}"
    return f"Foydalanuvchi #{user.pk}"


def _avatar(user, request):
    avatar = getattr(user, "avatar", None)
    return request.build_absolute_uri(avatar.url) if avatar else None


def _own_attempt(request, pk) -> TestAttempt:
    """The signed-in user's own finished attempt. Guests have nothing to share."""
    return get_object_or_404(
        TestAttempt.objects.select_related("test"),
        pk=pk,
        user=request.user,
    )


def _state(share, request) -> dict:
    if share is None:
        return {"enabled": False, "token": None, "viewers": []}
    viewers = share.viewers.select_related("user").order_by("blocked", "-last_seen_at")
    return {
        "enabled": share.enabled,
        "token": share.token,
        "viewers": [
            {
                "userId": v.user_id,
                "name": _display_name(v.user),
                "avatar": _avatar(v.user, request),
                "firstSeenAt": v.first_seen_at,
                "lastSeenAt": v.last_seen_at,
                "visits": v.visits,
                "blocked": v.blocked,
            }
            for v in viewers
        ],
    }


@extend_schema(
    summary="See, turn on or turn off the share link of your attempt",
    request=None,
    responses={200: dict},
)
@api_view(["GET", "POST", "DELETE"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
def share(request, pk):
    attempt = _own_attempt(request, pk)
    existing = AttemptShare.objects.filter(attempt=attempt).first()

    if request.method == "GET":
        return Response(_state(existing, request))

    if request.method == "DELETE":
        if existing and existing.enabled:
            existing.enabled = False
            existing.save(update_fields=["enabled", "updated_at"])
        return Response(_state(existing, request))

    if attempt.status == AttemptStatus.IN_PROGRESS:
        return Response(
            {"detail": "Testni tugatganingizdan keyin ulashish mumkin."},
            status=status.HTTP_409_CONFLICT,
        )
    if existing is None:
        existing = AttemptShare.objects.create(attempt=attempt)
    elif not existing.enabled:
        existing.enabled = True
        existing.save(update_fields=["enabled", "updated_at"])
    return Response(_state(existing, request))


@extend_schema(
    operation_id="attemptShareViewer",
    summary="Block or unblock someone who opened your shared attempt",
    request=dict,
    responses={200: dict},
)
@api_view(["PATCH"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
def share_viewer(request, pk, user_id):
    attempt = _own_attempt(request, pk)
    viewer = get_object_or_404(
        AttemptShareViewer.objects.select_related("share"),
        share__attempt=attempt,
        user_id=user_id,
    )
    blocked = request.data.get("blocked")
    if not isinstance(blocked, bool):
        return Response({"blocked": ["true yoki false bo'lishi kerak."]}, status=400)
    viewer.blocked = blocked
    viewer.save(update_fields=["blocked"])
    return Response(_state(viewer.share, request))


@extend_schema(
    operation_id="openSharedAttempt",
    summary="Open an attempt someone shared with a link",
    responses={200: dict, 403: dict, 404: dict},
)
@api_view(["GET"])
@permission_classes([IsAuthenticated])
def open_shared(request, token):
    share = get_object_or_404(
        AttemptShare.objects.select_related("attempt__test", "attempt__user"),
        token=token,
        enabled=True,
    )
    attempt = share.attempt
    if attempt.status == AttemptStatus.IN_PROGRESS:
        return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

    is_owner = attempt.user_id == request.user.id
    if not is_owner:
        with transaction.atomic():
            viewer, created = AttemptShareViewer.objects.select_for_update().get_or_create(
                share=share, user=request.user
            )
            if viewer.blocked:
                return Response(
                    {"detail": "Bu natijani ko'rish sizga yopilgan.", "code": "blocked"},
                    status=status.HTTP_403_FORBIDDEN,
                )
            if not created:
                AttemptShareViewer.objects.filter(pk=viewer.pk).update(
                    last_seen_at=timezone.now(), visits=F("visits") + 1
                )

    return Response(
        {
            **review_payload(attempt),
            "owner": {
                "name": _display_name(attempt.user),
                "avatar": _avatar(attempt.user, request),
            },
            "isOwner": is_owner,
        }
    )
