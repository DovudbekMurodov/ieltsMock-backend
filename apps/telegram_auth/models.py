import uuid

from django.conf import settings
from django.db import models


class TelegramAccount(models.Model):
    """The Telegram identity a user signs in with. One each way."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="telegram"
    )
    telegram_id = models.BigIntegerField(unique=True)
    username = models.CharField(max_length=64, blank=True)
    first_name = models.CharField(max_length=128, blank=True)
    last_name = models.CharField(max_length=128, blank=True)
    linked_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"@{self.username}" if self.username else str(self.telegram_id)


class LoginRequest(models.Model):
    """One press of "sign in with Telegram", from start to session.

    Neither secret is stored in the clear: the token rides in the deep link
    (so it passes through Telegram), the nonce lives in the starting browser's
    cookie. Only their SHA-256 digests sit here, so a database read gives an
    attacker neither.
    """

    class Purpose(models.TextChoices):
        LOGIN = "login"
        LINK = "link"

    class Status(models.TextChoices):
        PENDING = "pending"
        CONFIRMED = "confirmed"
        DENIED = "denied"
        CONSUMED = "consumed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    token_hash = models.CharField(max_length=64, unique=True)
    nonce_hash = models.CharField(max_length=64)
    purpose = models.CharField(max_length=8, choices=Purpose.choices, default=Purpose.LOGIN)
    # The signed-in user a "link" request attaches Telegram to.
    link_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="+",
    )
    # Who the request resolved to once confirmed; the session is issued for them.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="+",
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    # Why a request was denied when it was not the user pressing "cancel".
    reason = models.CharField(max_length=32, blank=True)
    # Bound to the first Telegram account that opens the link; a button press
    # from anyone else is refused.
    telegram_id = models.BigIntegerField(null=True, blank=True)
    confirm_code = models.CharField(max_length=4)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=512, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.purpose} {self.id} ({self.status})"
