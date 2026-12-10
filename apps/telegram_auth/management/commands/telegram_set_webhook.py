from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.telegram_auth import bot


class Command(BaseCommand):
    help = (
        "Point the bot's webhook at this API, with TELEGRAM_WEBHOOK_SECRET as the "
        "secret_token. --delete removes it (needed before telegram_poll)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "url",
            nargs="?",
            help="e.g. https://api.maqsadsamarkand.uz/api/v1/telegram/webhook/",
        )
        parser.add_argument("--delete", action="store_true")

    def handle(self, *args, url=None, delete=False, **options):
        try:
            if delete:
                bot.call("deleteWebhook", {"drop_pending_updates": False})
                self.stdout.write(self.style.SUCCESS("Webhook removed."))
                return
            if not url or not url.startswith("https://"):
                raise CommandError("Give the https webhook URL.")
            if not settings.TELEGRAM_WEBHOOK_SECRET:
                raise CommandError("Set TELEGRAM_WEBHOOK_SECRET first.")
            bot.call(
                "setWebhook",
                {
                    "url": url,
                    "secret_token": settings.TELEGRAM_WEBHOOK_SECRET,
                    "allowed_updates": ["message", "callback_query"],
                    "drop_pending_updates": True,
                },
            )
        except bot.TelegramError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(self.style.SUCCESS(f"Webhook set to {url}"))
