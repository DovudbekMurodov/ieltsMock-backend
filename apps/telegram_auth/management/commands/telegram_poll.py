"""Development only: run the bot by long polling instead of a webhook.

Lets the whole flow be tried on a laptop with no public URL. Telegram refuses
getUpdates while a webhook is set, so never run this against the production
bot without `telegram_set_webhook --delete` first (and set it back after).
"""

from django.core.management.base import BaseCommand, CommandError

from apps.telegram_auth import bot, services


class Command(BaseCommand):
    help = "Long-poll the Bot API and feed updates to the login handler (dev only)."

    def handle(self, *args, **options):
        offset = None
        self.stdout.write("Polling Telegram; Ctrl+C to stop.")
        while True:
            payload = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                payload["offset"] = offset
            try:
                updates = bot.call("getUpdates", payload, timeout=35)
            except bot.TelegramError as exc:
                raise CommandError(str(exc)) from None
            except KeyboardInterrupt:
                return
            for update in updates or []:
                offset = update["update_id"] + 1
                kind = "callback" if "callback_query" in update else "message"
                self.stdout.write(f"update {update['update_id']} ({kind})")
                services.handle_update(update)
