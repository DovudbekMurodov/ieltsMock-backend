from django.core.management.base import BaseCommand, CommandError

from apps.telegram_auth import bot


class Command(BaseCommand):
    help = "Show the bot's identity (getMe) and its webhook status. Prints no secrets."

    def handle(self, *args, **options):
        try:
            me = bot.call("getMe")
            hook = bot.call("getWebhookInfo")
        except bot.TelegramError as exc:
            raise CommandError(str(exc)) from None
        self.stdout.write(f"bot: @{me.get('username')} (id {me.get('id')})")
        self.stdout.write(f"webhook url: {hook.get('url') or '(none)'}")
        self.stdout.write(f"pending updates: {hook.get('pending_update_count', 0)}")
        if hook.get("last_error_message"):
            self.stdout.write(f"last error: {hook['last_error_message']}")
