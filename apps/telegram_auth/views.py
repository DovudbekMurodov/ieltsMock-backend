import hmac
import json
import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.http import HttpResponse, HttpResponseForbidden
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from drf_spectacular.utils import extend_schema, extend_schema_view, inline_serializer
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from apps.accounts import avatars
from apps.accounts.serializers import UserSerializer
from apps.accounts.tokens import issue
from apps.accounts.views import _access_response
from apps.analytics import events
from apps.analytics.tracking import record
from apps.common.throttles import WriteThrottle

from . import bot, services
from .models import LoginRequest, TelegramAccount
from .throttles import TelegramPhoneThrottle, TelegramStartThrottle, TelegramStatusThrottle

Purpose = LoginRequest.Purpose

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


class RegisterForm(serializers.Serializer):
    # Optional: the site may send nothing and let onboarding ask, after the
    # phone is verified. Telegram's own names are the fallback.
    first_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    last_name = serializers.CharField(max_length=150, required=False, allow_blank=True)
    email = serializers.EmailField(required=False, allow_blank=True)

    def validate_email(self, value):
        value = (value or "").strip().lower()
        if value and get_user_model().objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("Bu email bilan akkaunt bor. «Kirish» orqali kiring.")
        return value


def _set_nonce(response, nonce):
    response.set_cookie(
        NONCE_COOKIE,
        nonce,
        max_age=settings.TELEGRAM_LOGIN_TTL_SECONDS + 300,
        httponly=True,
        secure=settings.REFRESH_COOKIE_SECURE,
        samesite=settings.TELEGRAM_NONCE_COOKIE_SAMESITE,
        path=NONCE_COOKIE_PATH,
    )


def _request_body(login_request):
    return {
        "requestId": str(login_request.pk),
        "purpose": login_request.purpose,
        "confirmCode": login_request.confirm_code,
        "expiresAt": login_request.expires_at.isoformat(),
    }


@extend_schema(
    operation_id="telegramStart",
    summary="Start a Telegram request: login (deep link), register or link",
    request=inline_serializer(
        "TelegramStartRequest",
        {
            "purpose": serializers.ChoiceField(["login", "register", "link"]),
            "first_name": serializers.CharField(required=False),
            "last_name": serializers.CharField(required=False),
            "email": serializers.EmailField(required=False),
        },
    ),
    responses={201: dict, 400: dict, 503: dict},
)
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([TelegramStartThrottle])
def start(request):
    if not bot.is_enabled():
        return Response(DISABLED, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    purpose = request.data.get("purpose") or Purpose.LOGIN
    if purpose not in (Purpose.LOGIN, Purpose.REGISTER, Purpose.LINK):
        return Response({"detail": "Unknown purpose."}, status=status.HTTP_400_BAD_REQUEST)
    link_user = None
    data = {}
    if purpose == Purpose.LINK:
        if not request.user.is_authenticated:
            return Response(
                {"detail": "Avval hisobingizga kiring."}, status=status.HTTP_401_UNAUTHORIZED
            )
        link_user = request.user
    if purpose == Purpose.REGISTER:
        form = RegisterForm(data=request.data)
        form.is_valid(raise_exception=True)
        data = {"form": dict(form.validated_data)}

    try:
        bot_name = bot.bot_username()
    except bot.TelegramError as exc:
        logger.warning("Telegram start unavailable: %s", exc)
        return Response(DISABLED, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    login_request, token, nonce = services.start_request(
        purpose=purpose,
        link_user=link_user,
        data=data,
        ip=_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
    )
    param = services.start_param(purpose, token)
    response = Response(
        {
            **_request_body(login_request),
            "botUsername": bot_name,
            "deepLink": f"https://t.me/{bot_name}?start={param}",
            "appLink": f"tg://resolve?domain={bot_name}&start={param}",
        },
        status=status.HTTP_201_CREATED,
    )
    _set_nonce(response, nonce)
    return response


PHONE_LIMIT = 3  # prompts per number...
PHONE_WINDOW = 10 * 60  # ...per ten minutes


@extend_schema(
    operation_id="telegramPhoneLogin",
    summary="Log in by phone: the bot prompts the account's Telegram, if there is one",
    request=inline_serializer("TelegramPhoneRequest", {"phone": serializers.CharField()}),
    responses={201: dict, 400: dict, 429: dict, 503: dict},
)
@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([TelegramPhoneThrottle])
def phone_login(request):
    if not bot.is_enabled():
        return Response(DISABLED, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    phone = services.normalize_phone(request.data.get("phone"))
    if phone is None:
        return Response(
            {"detail": "Telefon raqamini to'liq kiriting, masalan +998 90 123 45 67."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Per number as well as per address, so nobody can make one student's
    # Telegram buzz endlessly from many addresses.
    key = f"telegram:phone:{services.digest(phone)}"
    cache.add(key, 0, PHONE_WINDOW)
    try:
        attempts = cache.incr(key)
    except ValueError:
        cache.set(key, 1, PHONE_WINDOW)
        attempts = 1
    if attempts > PHONE_LIMIT:
        return Response(
            {"detail": "Juda ko'p urinish. Birozdan keyin qayta urinib ko'ring."},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    login_request, _token, nonce = services.start_request(
        purpose=Purpose.PHONE,
        phone=phone,
        ip=_client_ip(request),
        user_agent=request.META.get("HTTP_USER_AGENT", ""),
    )
    services.push_phone_prompt(login_request)
    # Identical whether or not the number belongs to anyone.
    response = Response(
        {
            **_request_body(login_request),
            "detail": "Agar bu raqam ro'yxatdan o'tgan bo'lsa, Telegram'ga tasdiqlash yuborildi.",
        },
        status=status.HTTP_201_CREATED,
    )
    _set_nonce(response, nonce)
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
    if consumed.status == LoginRequest.Status.DENIED:  # registration clashed
        return Response({**body, "status": consumed.status, "reason": consumed.reason})

    user = consumed.user
    if consumed.purpose == Purpose.REGISTER:
        record(events.AUTH_SIGNUP, user=user, request=request)
    if consumed.purpose == Purpose.LINK:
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
        "phone": (account.phone or "") if account else "",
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
                {"detail": "Telegram — hisobingizga kirishning yagona yo'li, uni uzib bo'lmaydi."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        TelegramAccount.objects.filter(user=user).delete()
    return Response(_link_state(user))


@extend_schema(
    operation_id="useTelegramPhoto",
    summary="Use the linked Telegram account's profile photo as the avatar",
    request=None,
    responses={200: UserSerializer, 400: dict, 404: dict, 503: dict},
)
@api_view(["POST"])
@permission_classes([IsAuthenticated])
@throttle_classes([WriteThrottle])
def photo(request):
    user = request.user
    account = TelegramAccount.objects.filter(user=user).first()
    if account is None:
        return Response({"detail": "Telegram ulanmagan."}, status=status.HTTP_400_BAD_REQUEST)
    if not bot.is_enabled():
        return Response(DISABLED, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    try:
        data = bot.profile_photo(account.telegram_id, max_bytes=avatars.MAX_BYTES)
    except bot.TelegramError as exc:
        logger.warning("Telegram photo unavailable: %s", exc)
        return Response(
            {"detail": "Telegram bilan bog'lanib bo'lmadi. Keyinroq urinib ko'ring."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    if not data:
        return Response(
            {"detail": "Telegram'da profil rasmi topilmadi."}, status=status.HTTP_404_NOT_FOUND
        )
    try:
        normalised = avatars.normalise(ContentFile(data, name="telegram.jpg"))
    except avatars.AvatarRejected as rejected:
        return Response({"detail": rejected.messages[0]}, status=status.HTTP_400_BAD_REQUEST)
    avatars.store(user, normalised)
    return Response(UserSerializer(user, context={"request": request}).data)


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
