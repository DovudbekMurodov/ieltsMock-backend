from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.translation import gettext_lazy as _

from .managers import UserManager


class User(AbstractUser):
    """Email-authenticated user.

    AUTH_USER_MODEL points here from the very first migration; swapping it out
    afterwards is one of the genuinely painful operations in Django.
    """

    username = None
    # Optional since Telegram sign-in: an account made from Telegram has no
    # address until the student adds one. NULL rather than "" so the unique
    # constraint only bites between real addresses (Postgres treats NULLs as
    # distinct). save() folds "" into NULL for the same reason.
    email = models.EmailField(_("email address"), unique=True, null=True, blank=True)

    # Normalised on the way in — squared, capped and re-encoded, so what is
    # stored never carries the EXIF (and therefore the GPS) of the original.
    avatar = models.ImageField(upload_to="avatars/", null=True, blank=True)

    target_band = models.DecimalField(max_digits=2, decimal_places=1, null=True, blank=True)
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
        super().save(*args, **kwargs)

    def __str__(self):
        return self.email or self.get_full_name() or f"user #{self.pk}"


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
    PROFILE = "profile", _("Profile changed")
    ROLE = "role", _("Role changed")
    SECTIONS = "sections", _("Sections changed")
    PASSWORD = "password", _("Password changed")
    ACTIVATED = "activated", _("Activated")
    DEACTIVATED = "deactivated", _("Deactivated")
    DELETED = "deleted", _("Deleted")


class StaffAuditEvent(models.Model):
    """Who changed what on a staff account. Never holds a password."""

    # Emails are copied so the trail survives either account being deleted.
    actor = models.ForeignKey(
        "accounts.User", null=True, on_delete=models.SET_NULL, related_name="+"
    )
    actor_email = models.CharField(max_length=254, blank=True)
    target = models.ForeignKey(
        "accounts.User", null=True, on_delete=models.SET_NULL, related_name="staff_audit"
    )
    target_email = models.CharField(max_length=254, blank=True)
    action = models.CharField(max_length=16, choices=StaffAuditAction.choices)
    detail = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.actor_email or 'system'} {self.action} {self.target_email}"
