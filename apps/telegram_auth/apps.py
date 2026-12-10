from django.apps import AppConfig


class TelegramAuthConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.telegram_auth"
    verbose_name = "Telegram login"
