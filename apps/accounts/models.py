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


class DashboardSection(models.TextChoices):
    """Parts of the staff dashboard an admin can be given.

    Super admins (``is_superuser``) always have every section; the list below
    only matters for admins (``is_staff`` without ``is_superuser``).
    """

    CONTENT = "content", _("Content")
    GRADING = "grading", _("Grading")
    STUDENTS = "students", _("Students")
    COURSE = "course", _("EnglishUp course")
    ANALYTICS = "analytics", _("Analytics")
    STAFF = "staff", _("Staff management")
    SETTINGS = "settings", _("Settings")
    LOG = "log", _("Activity log")


class StaffAccess(models.Model):
    """Which dashboard sections an admin may open.

    Roles map onto Django's own flags rather than a parallel system:
    super admin = is_staff + is_superuser, admin = is_staff, student = neither.
    A staff user with no row here has no sections (fail closed).
    """

    user = models.OneToOneField(
        "accounts.User", on_delete=models.CASCADE, related_name="staff_access"
    )
    sections = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user} · {', '.join(self.sections) or 'no sections'}"


class StaffAuditAction(models.TextChoices):
    CREATED = "created", _("Created")
    UPDATED = "updated", _("Updated")
    DELETED = "deleted", _("Deleted")
    PUBLISHED = "published", _("Published")
    UNPUBLISHED = "unpublished", _("Unpublished")
    PERMISSION = "permission", _("Access changed")
    BULK = "bulk", _("Bulk change")
    IMPORTED = "imported", _("Imported")
    REORDERED = "reordered", _("Reordered")
    PROFILE = "profile", _("Profile changed")
    ROLE = "role", _("Role changed")
    SECTIONS = "sections", _("Sections changed")
    PASSWORD = "password", _("Password changed")
    ACTIVATED = "activated", _("Activated")
    DEACTIVATED = "deactivated", _("Deactivated")
    LOGIN = "login", _("Signed in")
    LOGOUT = "logout", _("Signed out")
    LOGIN_FAILED = "login_failed", _("Failed sign-in")


class AppendOnly(Exception):
    """The activity log is never edited or deleted from the application."""


class AuditQuerySet(models.QuerySet):
    def update(self, **kwargs):
        # The one write allowed: on_delete=SET_NULL when an account is deleted.
        nulling = set(kwargs) <= {"actor", "target"} and all(v is None for v in kwargs.values())
        if kwargs and nulling:
            return super().update(**kwargs)
        raise AppendOnly("Activity log entries cannot be changed.")

    def delete(self):
        raise AppendOnly("Activity log entries cannot be deleted.")


class StaffAuditEvent(models.Model):
    """One staff action: who did what to which object, with a field diff.

    Written by apps.dashboard.audit (model signals buffered per request) and
    never by students. Append-only: rows are not updated or deleted from the
    application; actor/target fall back to NULL if those accounts go, and the
    copied emails keep the trail readable. Never holds a password or secret.
    """

    # Emails are copied so the trail survives either account being deleted.
    actor = models.ForeignKey(
        "accounts.User", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    actor_email = models.CharField(max_length=254, blank=True)
    # Snapshot: admins never see super admins' entries, even after a demotion.
    actor_super = models.BooleanField(default=False)
    # Set when the object is a user account (staff or student).
    target = models.ForeignKey(
        "accounts.User", null=True, on_delete=models.SET_NULL, related_name="staff_audit"
    )
    target_email = models.CharField(max_length=254, blank=True)
    action = models.CharField(max_length=16, choices=StaffAuditAction.choices)
    section = models.CharField(max_length=16, blank=True)
    # "app_label.model" and pk of the object; label is copied for deleted rows.
    object_type = models.CharField(max_length=64, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    object_label = models.CharField(max_length=200, blank=True)
    detail = models.CharField(max_length=300, blank=True)
    # {"fields": {name: [before, after]}, "children": {label: {"added": n, ...}}}
    changes = models.JSONField(default=dict, blank=True)
    count = models.PositiveIntegerField(null=True, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    objects = AuditQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["actor", "-created_at"], name="audit_actor_time"),
            models.Index(fields=["object_type", "object_id"], name="audit_object"),
        ]

    def __str__(self):
        who = self.actor_email or "system"
        return f"{who} {self.action} {self.object_label or self.target_email}"

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            raise AppendOnly("Activity log entries cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnly("Activity log entries cannot be deleted.")
