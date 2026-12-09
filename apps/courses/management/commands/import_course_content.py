import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.courses.importing import CourseImportError, import_course


class Command(BaseCommand):
    help = (
        "Import EnglishUp course content (e.g. a2_content.json). Idempotent. "
        "Keep the file out of the repository: it contains the answers."
    )

    def add_arguments(self, parser):
        parser.add_argument("path")

    def handle(self, *args, path, **options):
        try:
            document = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise CommandError(f"Cannot read {path}: {error}") from error
        try:
            level, count = import_course(document)
        except CourseImportError as error:
            raise CommandError("\n".join(error.problems)) from error
        self.stdout.write(self.style.SUCCESS(f"{level.code}: {count} units imported"))
