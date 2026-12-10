from django.contrib.auth.models import AbstractUser
from django.core.validators import RegexValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from .managers import UserManager


class TestType(models.TextChoices):
    ACADEMIC = "academic", "Academic"
    GENERAL = "general", "General Training"


# What onboarding must collect before the account is ready.
ONBOARDING_FIELDS = (
    "first_name",
    "last_name",
    "username",
    "birth_year",
    "target_band",
    "test_type",
)


class User(AbstractUser):
    """Email-authenticated user.

    AUTH_USER_MODEL points here from the very first migration; swapping it out
    afterwards is one of the genuinely painful operations in Django.
    """

    # A public handle, shown on shared word folders instead of any email.
    # Lower-case letters, digits and underscores; NULL until onboarding.
    username = models.CharField(
        _("username"),
        max_length=20,
        unique=True,
        null=True,
        blank=True,
        validators=[
            RegexValidator(
                r"^[a-z0-9_]{3,20}$",
                "3-20 ta kichik lotin harfi, raqam yoki pastki chiziq (_).",
            )
        ],
    )
    # Optional since Telegram sign-in: an account made from Telegram has no
    # address until the student adds one. NULL rather than "" so the unique
    # constraint only bites between real addresses (Postgres treats NULLs as
    # distinct). save() folds "" into NULL for the same reason.
    email = models.EmailField(_("email address"), unique=True, null=True, blank=True)

    # Normalised on the way in — squared, capped and re-encoded, so what is
    # stored never carries the EXIF (and therefore the GPS) of the original.
    avatar = models.ImageField(upload_to="avatars/", null=True, blank=True)

    target_band = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True)
    # The band the student thinks they are at now; NULL is "bilmayman".
    current_band = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True)
    test_type = models.CharField(max_length=10, choices=TestType.choices, blank=True)
    # A year rather than an age, so it does not go stale.
    birth_year = models.PositiveSmallIntegerField(null=True, blank=True)
    exam_date = models.DateField(null=True, blank=True)
    country = models.CharField(max_length=2, blank=True)
    timezone = models.CharField(max_length=64, default="UTC")
    locale = models.CharField(max_length=10, default="en")

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        verbose_name = _("user")
        verbose_name_plural = _("users")

    def save(self, *args, **kwargs):
        if not self.email:
            self.email = None
        self.username = (self.username or "").strip().lower() or None
        super().save(*args, **kwargs)

    @property
    def needs_onboarding(self) -> bool:
        if self.is_staff:
            return False
        return any(getattr(self, name) in (None, "") for name in ONBOARDING_FIELDS)

    @property
    def age(self) -> int | None:
        if not self.birth_year:
            return None
        from django.utils import timezone

        return timezone.now().year - self.birth_year

    def __str__(self):
        return (
            self.email
            or (self.username and f"@{self.username}")
            or self.get_full_name()
            or f"user #{self.pk}"
        )
