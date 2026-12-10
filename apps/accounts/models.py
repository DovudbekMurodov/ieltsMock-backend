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
