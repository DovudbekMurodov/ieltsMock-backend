"""Put every reading/listening test, writing task and speaking topic in a folder.

    manage.py build_content_folders --dry-run   # report only
    manage.py build_content_folders             # apply

Idempotent; the same step runs as migration content.0007 on deploy.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.content.folders import build_folders
from apps.content.models import Pack, Test
from apps.speaking.models import SpeakingTopic
from apps.writing.models import WritingTask


class Command(BaseCommand):
    help = "Build content folders from packs and file loose items into a default folder."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Report, change nothing.")
        parser.add_argument("--verbose-folders", action="store_true", help="List every folder.")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        with transaction.atomic():
            reports = build_folders(Pack, Test, WritingTask, SpeakingTopic, dry_run=dry)
        self.stdout.write(("DRY RUN: " if dry else "") + "content folders")
        for report in reports:
            self.stdout.write("  " + report.line())
            if opts["verbose_folders"]:
                for title, count in report.folder_counts:
                    self.stdout.write(f"      {count:>4}  {title}")
