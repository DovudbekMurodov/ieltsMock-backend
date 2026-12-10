"""Find and store where each question's answer is in the passage or transcript.

Dry run by default; --apply writes. Never touches a question whose evidence
staff set by hand, and is safe to re-run: each run recomputes the automatic
evidence from the current text.

    manage.py backfill_evidence                # dry run, all reading + listening
    manage.py backfill_evidence --apply
    manage.py backfill_evidence --test ix-r-pack-5-test-6 --show
"""

from collections import Counter

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.content.enums import EvidenceSource
from apps.content.evidence import evidence_for_test
from apps.content.models import Question, Test


class Command(BaseCommand):
    help = "Compute answer-evidence quotes for reading and listening questions."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Write the results.")
        parser.add_argument("--skill", choices=["reading", "listening"])
        parser.add_argument("--test", help="Only this test slug.")
        parser.add_argument("--show", action="store_true", help="Print every quote.")

    def handle(self, *args, **options):
        tests = Test.objects.order_by("skill", "slug")
        if options["skill"]:
            tests = tests.filter(skill=options["skill"])
        if options["test"]:
            tests = tests.filter(slug=options["test"])

        totals: dict[str, Counter] = {}
        changed = 0
        for test in tests:
            counter = totals.setdefault(test.skill, Counter())
            updates = []
            for question, found in evidence_for_test(test):
                counter["questions"] += 1
                if question.evidence_source == EvidenceSource.STAFF:
                    counter["staff"] += 1
                    counter["with_evidence"] += bool(question.evidence_quote)
                    continue
                quote = found.quote if found else ""
                source = found.source if found else ""
                counter[source or "none"] += 1
                counter["with_evidence"] += bool(quote)
                if options["show"]:
                    self.stdout.write(
                        f"{test.slug} Q{question.number} [{source or '-'}] {quote[:160]}"
                    )
                if (question.evidence_quote, question.evidence_source) != (quote, source):
                    question.evidence_quote, question.evidence_source = quote, source
                    updates.append(question)
            changed += len(updates)
            if options["apply"] and updates:
                with transaction.atomic():
                    Question.objects.bulk_update(updates, ["evidence_quote", "evidence_source"])

        for skill, c in totals.items():
            n = c["questions"] or 1
            self.stdout.write(
                f"{skill}: {c['with_evidence']}/{c['questions']} with evidence "
                f"({100 * c['with_evidence'] / n:.0f}%) — excerpt {c['excerpt']}, "
                f"explanation {c['explanation']}, auto {c['auto']}, staff {c['staff']}, "
                f"none {c['none']}"
            )
        verb = "updated" if options["apply"] else "would update"
        self.stdout.write(self.style.SUCCESS(f"{verb} {changed} question(s)"))
