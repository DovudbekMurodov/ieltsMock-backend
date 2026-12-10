"""Split full reading tests into one section per passage, and fix misplaced groups.

Dry run by default: prints what it would do for every reading test. --apply
writes and republishes each changed test, so the runner's passage tabs pick
the new structure up at once.

    manage.py split_passages             # dry run
    manage.py split_passages --apply
    manage.py split_passages --test some-slug --verbose
"""

from collections import Counter

from django.core.management.base import BaseCommand

from apps.content.models import Test
from apps.content.publishing import publish_test
from apps.content.splitting import apply_plan, plan_test


class Command(BaseCommand):
    help = "Detect the passages of full reading tests and split them into sections."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--test", help="Only this test slug.")
        parser.add_argument("--verbose", action="store_true", help="Also list tests that are fine.")

    def handle(self, *args, **options):
        tests = Test.objects.filter(skill="reading").order_by("slug")
        if options["test"]:
            tests = tests.filter(slug=options["test"])

        counts = Counter()
        for test in tests:
            plan = plan_test(test)
            counts[plan.action] += 1
            if plan.action != "ok" or options["verbose"]:
                self.stdout.write(f"{test.slug}: {plan.summary()}")
            if options["apply"] and plan.action in ("split", "regroup"):
                was_published = test.is_published
                apply_plan(plan)
                if was_published:
                    publish_test(test)

        verb = "fixed" if options["apply"] else "would fix"
        self.stdout.write(
            self.style.SUCCESS(
                f"{counts['split'] + counts['regroup']} {verb} "
                f"(split {counts['split']}, regroup {counts['regroup']}), "
                f"already fine {counts['ok']}, cannot fix {counts['skip']}"
            )
        )
