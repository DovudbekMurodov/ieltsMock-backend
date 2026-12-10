"""Folders (packs) for every skill, and the step that puts every item in one.

The import already made a pack per source folder and placed its items, so
building folders means: keep those packs, names and order as they are, and
give the items that sit outside any pack a folder of their own at the end of
the skill's list. Run as a data migration on deploy and as the
``build_content_folders`` command (with ``--dry-run``). Both are idempotent:
a second run finds nothing loose and changes nothing.

Model classes are passed in, so the migration can hand over its historical
models and the command the real ones.
"""

from dataclasses import dataclass, field

from django.utils import timezone

SKILLS = ("reading", "listening", "writing", "speaking")

# Where loose items go. Staff can rename the folder afterwards; the slug stays.
DEFAULT_FOLDERS = {
    "reading": "Boshqa testlar",
    "listening": "Boshqa testlar",
    "writing": "Boshqa topshiriqlar",
    "speaking": "Boshqa mavzular",
}


def default_folder_slug(skill: str) -> str:
    return f"{skill}-boshqa"


@dataclass
class SkillReport:
    skill: str
    folders: int = 0
    items: int = 0
    moved: int = 0
    created_default: bool = False
    folder_counts: list = field(default_factory=list)

    def line(self) -> str:
        made = ", default folder created" if self.created_default else ""
        return (
            f"{self.skill:<10} {self.folders:>3} folders, {self.items:>4} items, "
            f"{self.moved:>3} loose items moved{made}"
        )


def items_for(skill, Test, WritingTask, SpeakingTopic):
    """The queryset holding one skill's items, and the field to sort loose ones by."""
    if skill in ("reading", "listening"):
        return Test.objects.filter(skill=skill), "title"
    if skill == "writing":
        return WritingTask.objects.all(), "slug"
    return SpeakingTopic.objects.all(), "title"


def build_folders(Pack, Test, WritingTask, SpeakingTopic, *, dry_run=False) -> list[SkillReport]:
    reports = []
    for skill in SKILLS:
        report = SkillReport(skill)
        items, sort_field = items_for(skill, Test, WritingTask, SpeakingTopic)
        loose = list(items.filter(pack__isnull=True).order_by(sort_field, "pk"))
        report.moved = len(loose)

        if loose:
            slug = default_folder_slug(skill)
            folder = Pack.objects.filter(slug=slug).first()
            if folder is None:
                report.created_default = True
                last = (
                    Pack.objects.filter(skill=skill)
                    .order_by("-order")
                    .values_list("order", flat=True)
                    .first()
                )
                folder = Pack(
                    slug=slug,
                    skill=skill,
                    title=DEFAULT_FOLDERS[skill],
                    order=0 if last is None else last + 1,
                )
                if not dry_run:
                    folder.save()
            if not dry_run:
                start = (
                    items.filter(pack=folder)
                    .order_by("-pack_position")
                    .values_list("pack_position", flat=True)
                    .first()
                ) or 0
                now = timezone.now()
                for offset, item in enumerate(loose, start=1):
                    item.pack = folder
                    item.pack_position = start + offset
                    item.updated_at = now
                type(loose[0]).objects.bulk_update(loose, ["pack", "pack_position", "updated_at"])

        report.folders = Pack.objects.filter(skill=skill).count() + (
            1 if dry_run and report.created_default else 0
        )
        report.items = items.count()
        report.folder_counts = [
            (title, count)
            for title, count in (
                (p.title, items.filter(pack=p).count())
                for p in Pack.objects.filter(skill=skill).order_by("order", "title")
            )
        ]
        reports.append(report)
    return reports
