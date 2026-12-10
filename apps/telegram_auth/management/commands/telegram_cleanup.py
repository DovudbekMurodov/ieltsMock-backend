from django.core.management.base import BaseCommand

from apps.telegram_auth.services import purge_old


class Command(BaseCommand):
    help = "Delete Telegram login requests older than a day."

    def handle(self, *args, **options):
        self.stdout.write(f"Deleted {purge_old()} old Telegram login requests.")
