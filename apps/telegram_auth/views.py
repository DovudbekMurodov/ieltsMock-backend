import hmac
import json
import logging

from django.conf import settings
from django.http import HttpResponse, HttpResponseForbidden
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from drf_spectacular.utils import extend_schema, extend_schema_view, inline_serializer
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.accounts.tokens import issue
from apps.accounts.views import _access_response
from apps.analytics import events
from apps.analytics.tracking import record

from . import bot, services
from .models import LoginRequest, TelegramAccount
from .throttles import TelegramStartThrottle, TelegramStatusThrottle

logger = logging.getLogger(__name__)

NONCE_COOKIE = "preppath_tg_nonce"
NONCE_COOKIE_PATH = "/api/v1/auth/telegram/"

DISABLED = {"detail": "Telegram orqali kirish hozircha o'chirilgan."}


def _client_ip(request):
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    return forwarded.split(",")[0].strip() if forwarded else request.META.get("REMOTE_ADDR")


@extend_schema(
    operation_id="telegramConfig",
    summary="Whether Telegram sign-in is available",
    responses={200: inline_serializer("TelegramConfig", {"enabled": serializers.BooleanField()})},
)
@api_view(["GET"])
@permission_classes([AllowAny])
def config(request):
    return Response({"enabled": bot.is_enabled()})


@extend_schema(
    operation_id="telegramStart",
    summary="Start a Telegram sign-in (or link) request",
    request=inline_serializer(
        "TelegramStartRequest", {"purpose": serializers.ChoiceField(["login", "link"])}
    ),
    responses={201: dict, 503: dict},
)
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([TelegramStartThrottle])
def start(request):
    if not bot.is_enabled():
        return Response(DISABLED, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    purpose = request.data.get("purpose") or LoginRequest.Purpose.LOGIN
    if purpose not in LoginRequest.Purpose.values:
        return Response({"detail": "Unknown purpose."}, status=status.HTTP_400_BAD_REQUEST)
    link_user = None
    if purpose == LoginRequest.Purpose.LINK:
        if not request.user.is_authenticated:
            return Response(
                {"detail": "Avval hisobingizga kiring."}, status=status.HTTP_401_UNAUTHORIZED
            )
        link_user = request.user

    try:
        link_target = bot.bot_username()
    except bot.TelegramError as exc:
        logger.warning("Telegram start unavailable: %s", exc)
        return Response(DISABLED, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    login_request, token, nonce = services.start_request(
        purpose=purpose,
        link_user=link_user,
        ip=_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
    )
    start_param = f"{services.START_PREFIX}{token}"
    response = Response(
        {
            "requestId": str(login_request.pk),
            "purpose": purpose,
            "botUsername": link_target,
            "deepLink": f"https://t.me/{link_target}?start={start_param}",
            "appLink": f"tg://resolve?domain={link_target}&start={start_param}",
            "confirmCode": login_request.confirm_code,
            "expiresAt": login_request.expires_at.isoformat(),
        },
        status=status.HTTP_201_CREATED,
    )
    response.set_cookie(
        NONCE_COOKIE,
        nonce,
        max_age=settings.TELEGRAM_LOGIN_TTL_SECONDS + 300,
        httponly=True,
        secure=settings.REFRESH_COOKIE_SECURE,
        samesite=settings.TELEGRAM_NONCE_COOKIE_SAMESITE,
        path=NONCE_COOKIE_PATH,
    )
    return response


@extend_schema(
    operation_id="telegramStatus",
    summary="Poll a Telegram request; a confirmed sign-in returns a session once",
    responses={200: dict, 404: dict},
)
@api_view(["GET"])
@permission_classes([AllowAny])
@throttle_classes([TelegramStatusThrottle])
def request_status(request, request_id):
    login_request = LoginRequest.objects.filter(pk=request_id).first()
    # Without this browser's nonce the request does not exist, as far as the
    # caller can tell. Someone who learns the id learns nothing.
    if login_request is None or not services.nonce_matches(
        login_request, request.COOKIES.get(NONCE_COOKIE)
    ):
        return Response({"detail": "Not found."}, status=status.HTTP_404_NOT_FOUND)

    state = services.public_status(login_request)
    body = {"status": state, "expiresAt": login_request.expires_at.isoformat()}
    if state == LoginRequest.Status.DENIED:
        body["reason"] = login_request.reason or "cancelled"
    if state != LoginRequest.Status.CONFIRMED:
        return Response(body)

    consumed = services.consume(login_request.pk)
    if consumed is None:  # a parallel poll collected it first
        return Response({**body, "status": LoginRequest.Status.CONSUMED})

    user = consumed.user
    if consumed.purpose == LoginRequest.Purpose.LINK:
        response = Response({**body, "telegram": _link_state(user)})
    else:
        record(events.AUTH_LOGIN, user=user, request=request)
        response = _access_response(user, issue(user), request=request)
        response.data = {**response.data, "status": state}
    # The nonce cookie stays until it expires, so a second tab polling the
    # same request is told "consumed" rather than "not found".
    return response


def _link_state(user):
    account = TelegramAccount.objects.filter(user=user).first()
    return {
        "linked": account is not None,
        "username": account.username if account else "",
        "firstName": account.first_name if account else "",
        "canUnlink": account is not None and services.can_unlink(user),
    }


@extend_schema_view(
    get=extend_schema(
        operation_id="getTelegramLink",
        summary="The signed-in user's Telegram link",
        responses={200: dict},
    ),
    delete=extend_schema(
        operation_id="unlinkTelegram",
        summary="Unlink Telegram, if the account has another way in",
        responses={200: dict, 400: dict},
    ),
)
@api_view(["GET", "DELETE"])
@permission_classes([IsAuthenticated])
def link(request):
    user = request.user
    if request.method == "DELETE":
        if not services.can_unlink(user):
            return Response(
                {
                    "detail": "Avval email va parol o'rnating — aks holda hisobingizga "
                    "kira olmay qolasiz."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        TelegramAccount.objects.filter(user=user).delete()
    return Response(_link_state(user))


@csrf_exempt
@require_POST
def webhook(request):
    secret = settings.TELEGRAM_WEBHOOK_SECRET
    presented = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not secret or not hmac.compare_digest(presented.encode(), secret.encode()):
        return HttpResponseForbidden()
    try:
        update = json.loads(request.body or b"{}")
    except ValueError:
        return HttpResponse(status=200)  # nothing a retry would fix
    if isinstance(update, dict):
        try:
            services.handle_update(update)
        except Exception:
            # Telegram would retry a 5xx indefinitely; the state machine is
            # idempotent, but a bug should not become a retry storm.
            logger.exception("Telegram update failed")
    return HttpResponse(status=200)
