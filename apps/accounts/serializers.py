from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

User = get_user_model()

MIN_AGE, MAX_AGE = 10, 80


def validate_band(value, *, low=1):
    """IELTS bands: whole or half, between ``low`` and 9."""
    if value is None:
        return value
    if not (low <= value <= 9) or (value * 2) % 1:
        raise serializers.ValidationError(f"{low}.0 dan 9.0 gacha, 0.5 qadam bilan.")
    return value


def username_problem(value: str, user=None) -> str | None:
    """Why ``value`` cannot be this user's username, or None if it can."""
    import re

    if not re.fullmatch(r"[a-z0-9_]{3,20}", value or ""):
        return "3-20 ta kichik lotin harfi, raqam yoki pastki chiziq (_)."
    taken = User.objects.filter(username=value)
    if user is not None and user.pk:
        taken = taken.exclude(pk=user.pk)
    if taken.exists():
        return "Bu username band."
    return None


class UserSerializer(serializers.ModelSerializer):
    # A URL rather than the field, so the client never has to know where media
    # is served from. Uploading goes through its own endpoint; PATCH /me/ stays
    # JSON rather than becoming multipart for one field.
    avatar = serializers.SerializerMethodField()
    # Null unless staff enrolled this user in the teacher's course; tells the
    # SPA whether to show it, and whether to hide everything else.
    course = serializers.SerializerMethodField()
    # True until the onboarding wizard has collected the required profile.
    needs_onboarding = serializers.BooleanField(read_only=True)
    # The phone verified through Telegram, if any; read-only here.
    phone = serializers.SerializerMethodField()
    username = serializers.CharField(
        max_length=20, required=False, allow_null=True, allow_blank=True
    )

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "username",
            "first_name",
            "last_name",
            "avatar",
            "phone",
            "birth_year",
            "target_band",
            "current_band",
            "test_type",
            "exam_date",
            "country",
            "timezone",
            "locale",
            "is_staff",
            "date_joined",
            "course",
            "needs_onboarding",
        )
        read_only_fields = ("id", "email", "is_staff", "date_joined")

    def validate_username(self, value):
        value = (value or "").strip().lower().lstrip("@")
        if not value:
            return None
        problem = username_problem(value, self.instance)
        if problem:
            raise serializers.ValidationError(problem)
        return value

    def validate_birth_year(self, value):
        if value is None:
            return value
        age = timezone.now().year - value
        if not (MIN_AGE <= age <= MAX_AGE):
            raise serializers.ValidationError(f"Yosh {MIN_AGE} dan {MAX_AGE} gacha bo'lishi kerak.")
        return value

    def validate_target_band(self, value):
        return validate_band(value, low=5)

    def validate_current_band(self, value):
        return validate_band(value)

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_phone(self, user):
        account = getattr(user, "telegram", None)
        return getattr(account, "phone", None) if account else None

    @extend_schema_field(serializers.DictField(allow_null=True))
    def get_course(self, user):
        from apps.courses.services import course_summary

        return course_summary(user)

    @extend_schema_field(serializers.URLField(allow_null=True))
    def get_avatar(self, user):
        if not user.avatar:
            return None
        request = self.context.get("request")
        url = user.avatar.url
        return request.build_absolute_uri(url) if request else url


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, validators=[validate_password])

    class Meta:
        model = User
        fields = ("email", "password", "first_name", "last_name", "target_band")
        # The model allows no email (Telegram accounts); signing up here does not.
        extra_kwargs = {"email": {"required": True, "allow_null": False, "allow_blank": False}}

    def create(self, validated_data):
        password = validated_data.pop("password")
        return User.objects.create_user(password=password, **validated_data)


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        user = authenticate(
            request=self.context.get("request"),
            username=attrs["email"],
            password=attrs["password"],
        )
        # One message for both a wrong password and an unknown address, so the
        # endpoint cannot be used to enumerate registered emails.
        if user is None:
            raise serializers.ValidationError("Incorrect email or password.")
        if not user.is_active:
            raise serializers.ValidationError("This account is disabled.")
        attrs["user"] = user
        return attrs


class AuthSessionSerializer(serializers.Serializer):
    """What a successful register / login / refresh returns.

    The refresh token is deliberately absent: it travels in an httpOnly cookie
    and never reaches JavaScript.
    """

    access = serializers.CharField()
    # camelCase on purpose: this is the JSON key the SPA reads.
    expiresIn = serializers.IntegerField()
    user = UserSerializer()


class DetailSerializer(serializers.Serializer):
    detail = serializers.CharField()


class TokenValiditySerializer(serializers.Serializer):
    valid = serializers.BooleanField()


class RevokedCountSerializer(serializers.Serializer):
    revoked = serializers.IntegerField()


class VerifyRequestSerializer(serializers.Serializer):
    token = serializers.CharField()


class UsernameCheckSerializer(serializers.Serializer):
    username = serializers.CharField()
    available = serializers.BooleanField(read_only=True)
    detail = serializers.CharField(read_only=True, allow_null=True)
