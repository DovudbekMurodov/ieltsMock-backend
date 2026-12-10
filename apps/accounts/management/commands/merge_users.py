"""Fold one account into another: ``merge_users --from 3 --into 2``.

For a student who ends up with two accounts -- typically an old email account
with their data and a new one made by signing in through Telegram. Everything
the source account owns moves to the target, the Telegram link included, and
the source is deactivated (never deleted).

- Every reverse foreign key / one-to-one to the user model is moved, found from
  the model registry so new tables are covered without touching this file.
- A row that would break a unique constraint on the target (the same word's
  review state, an enrollment the target already has) stays on the source,
  which keeps it; nothing is deleted. The summary counts these.
- Profile fields the target is missing are copied from the source.
- ``--phone`` sets the phone on the (moved) Telegram link.
- Safe to run again: a second run finds nothing left to move.
- ``--dry-run`` does all of it in a transaction and rolls it back, so the
  counts it prints are exactly what a real run would do.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

# Left with the source: the admin's history of who did what, and the source's
# refresh tokens (blacklisted instead, so its sessions end).
SKIP = {"admin.logentry", "token_blacklist.outstandingtoken"}

# Copied to the target only where the target has nothing.
PROFILE_FIELDS = (
    "first_name",
    "last_name",
    "avatar",
    "birth_year",
    "target_band",
    "current_band",
    "test_type",
    "exam_date",
    "country",
)


def relations(user_model):
    for field in user_model._meta.get_fields():
        if not (field.is_relation and field.auto_created and not field.concrete):
            continue
        if field.many_to_many:
            continue  # none point at users today; groups/permissions are forward
        model = field.related_model
        if model._meta.label_lower in SKIP:
            continue
        yield model, field.field.name


def move_rows(model, field_name, source, target):
    """Move what can move; return (total, moved, kept_on_source)."""
    rows = model._default_manager.filter(**{field_name: source})
    total = rows.count()
    if not total:
        return 0, 0, 0
    try:
        with transaction.atomic():
            moved = rows.update(**{field_name: target})
        return total, moved, 0
    except IntegrityError:
        pass
    # Some rows clash with the target's own: move the rest one by one.
    moved = 0
    for pk in list(rows.values_list("pk", flat=True)):
        try:
            with transaction.atomic():
                moved += model._default_manager.filter(pk=pk).update(**{field_name: target})
        except IntegrityError:
            continue
    return total, moved, total - moved


class Command(BaseCommand):
    help = "Move everything one user owns to another and deactivate the first."

    def add_arguments(self, parser):
        parser.add_argument("--from", dest="source", type=int, required=True)
        parser.add_argument("--into", dest="target", type=int, required=True)
        parser.add_argument("--phone", help="Set this phone on the target's Telegram link.")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, source, target, phone, dry_run, **options):
        from apps.accounts.tokens import revoke_all_for_user
        from apps.telegram_auth.models import TelegramAccount
        from apps.telegram_auth.services import normalize_phone

        User = get_user_model()
        if source == target:
            raise CommandError("--from and --into are the same user.")
        try:
            src = User.objects.get(pk=source)
            dst = User.objects.get(pk=target)
        except User.DoesNotExist as exc:
            raise CommandError(str(exc)) from None

        if phone:
            phone = normalize_phone(phone)
            if not phone:
                raise CommandError("--phone is not a valid number.")

        src_tg = TelegramAccount.objects.filter(user=src).first()
        dst_tg = TelegramAccount.objects.filter(user=dst).first()
        if src_tg and dst_tg and src_tg.telegram_id != dst_tg.telegram_id:
            raise CommandError("Both users have a different Telegram linked; unlink one first.")
        if src_tg and src_tg.phone and phone and src_tg.phone != phone:
            raise CommandError(f"The source's verified phone is {src_tg.phone}, not {phone}.")

        self.stdout.write(f"from user {src.pk} ({src}) -> into user {dst.pk} ({dst})")
        self.stdout.write("DRY RUN: nothing will be saved." if dry_run else "Merging.")

        with transaction.atomic():
            rows = []
            for model, field_name in relations(User):
                total, moved, kept = move_rows(model, field_name, src, dst)
                if total:
                    rows.append((f"{model._meta.label}.{field_name}", total, moved, kept))

            src.refresh_from_db()
            copied = []
            for name in PROFILE_FIELDS:
                if getattr(dst, name) in (None, "") and getattr(src, name) not in (None, ""):
                    setattr(dst, name, getattr(src, name))
                    copied.append(name)
            if src.username and not dst.username:
                handle = src.username
                src.username = None
                src.save(update_fields=["username"])
                dst.username = handle
                copied.append("username")
            dst.save()

            account = TelegramAccount.objects.filter(user=dst).first()
            if phone:
                if account is None:
                    raise CommandError("--phone given but the target has no Telegram link.")
                clash = TelegramAccount.objects.filter(phone=phone).exclude(pk=account.pk)
                if clash.exists():
                    raise CommandError(f"{phone} belongs to another Telegram link.")
                if account.phone != phone:
                    account.phone = phone
                    account.save(update_fields=["phone"])

            src.is_active = False
            src.username = None
            src.save(update_fields=["is_active", "username"])
            revoked = revoke_all_for_user(src)

            for label, total, moved, kept in rows:
                note = f", {kept} kept on source (clash)" if kept else ""
                self.stdout.write(f"  {label}: {moved}/{total} moved{note}")
            if not rows:
                self.stdout.write("  nothing left to move")
            self.stdout.write(f"  profile fields copied: {', '.join(copied) or 'none'}")
            self.stdout.write(f"  source sessions revoked: {revoked}")
            if account:
                self.stdout.write(
                    f"  target Telegram: id {account.telegram_id}"
                    f" @{account.username or '-'} phone {account.phone or '-'}"
                )
            self.stdout.write(f"  source {src.pk} active: {src.is_active}")

            if dry_run:
                transaction.set_rollback(True)

        self.stdout.write(self.style.SUCCESS("Dry run done." if dry_run else "Merged."))
