"""Make an existing account a super admin.

The one way to create the first super admin on a server, or to recover when
nobody can sign in to manage staff. Run from a shell on the server:

    python manage.py make_super_admin owner@example.com
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import DashboardSection, StaffAuditAction


class Command(BaseCommand):
    help = "Give an existing account the super admin role (is_staff + is_superuser)."

    def add_arguments(self, parser):
        parser.add_argument("email")

    @transaction.atomic
    def handle(self, *args, email, **options):
        user = get_user_model().objects.filter(email__iexact=email.strip()).first()
        if user is None:
            raise CommandError(f"No account with email {email!r}. Sign up or create it first.")
        if user.is_staff and user.is_superuser and user.is_active:
            self.stdout.write(f"{user.email} is already an active super admin.")
            return
        user.is_staff = user.is_superuser = user.is_active = True
        user.save(update_fields=["is_staff", "is_superuser", "is_active"])
        from apps.dashboard import audit

        audit.note(
            user,
            StaffAuditAction.ROLE,
            "Super admin (make_super_admin command)",
            section=DashboardSection.STAFF,
        )
        self.stdout.write(self.style.SUCCESS(f"{user.email} is now a super admin."))
