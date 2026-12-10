# ruff: noqa: RUF001, RUF002 -- en dashes are what IELTS rubrics print.
"""Split a full reading test into its passages.

A full IELTS reading paper is three passages, each with its own questions:
1–13, 14–26, 27–40. The runner shows one passage per tab with its own
questions beside it, which only works when the data says which passage is
which -- one Section per passage, each holding its own blocks and groups.

Material imported as one blob (one section carrying all three passages and
all forty questions) or with groups under the wrong passage is repaired here,
from the evidence the text itself carries:

* passage markers in the text: "READING PASSAGE 2", or the rubric "You should
  spend about 20 minutes on Questions 14–26, which are based on Reading
  Passage 2";
* the question ranges those rubrics name, and a section's own "Questions
  14–26" instructions.

When the markers are missing or contradict the questions, the test is left
alone and reported. Guessing a passage boundary would put questions beside
the wrong text, which is worse than one long page.
"""

import re
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import F

from .enums import BlockKind, Skill
from .evidence import plain
from .models import Block, QuestionGroup, Section

PASSAGE_RE = re.compile(r"\breading\s+passage\s*([1-4])\b", re.I)
BARE_MARKER_RE = re.compile(r"^\s*(?:reading\s+)?passage\s*([1-4])\s*[:.]?\s*$", re.I)
RANGE_RE = re.compile(r"\bquestions?\s+(\d{1,2})\s*(?:[-–—]|to)\s*(\d{1,2})\b", re.I)
SPEND_RE = re.compile(r"you should spend about", re.I)


@dataclass
class Marker:
    block_index: int
    passage: int
    first: int | None = None
    last: int | None = None
    # The block is only the marker ("READING PASSAGE 2", the rubric line) and
    # is dropped once its section title carries the same information.
    drop: bool = False


@dataclass
class Plan:
    test: object
    action: str  # "ok", "split", "regroup", "skip"
    reason: str = ""
    passages: list[dict] = field(default_factory=list)  # {title, blocks, groups, first, last}

    def summary(self) -> str:
        if self.action in ("ok", "skip"):
            return f"{self.action}: {self.reason}"
        parts = ", ".join(
            f"P{i + 1} Q{p['first']}–{p['last']} "
            f"({len(p['blocks'])} blocks, {len(p['groups'])} groups)"
            for i, p in enumerate(self.passages)
        )
        return f"{self.action}: {parts}"


def find_markers(blocks) -> list[Marker]:
    """Passage boundaries named in the text, in order, one per passage."""
    markers: list[Marker] = []
    for index, block in enumerate(blocks):
        text = plain(block.text).strip()
        if not text or len(text) > 400:
            continue
        passage = PASSAGE_RE.search(text) or BARE_MARKER_RE.match(text)
        if not passage:
            continue
        number = int(passage.group(1))
        span = RANGE_RE.search(text)
        marker = Marker(
            index,
            number,
            int(span.group(1)) if span else None,
            int(span.group(2)) if span else None,
            # A short line that is only the marker, or the standard rubric.
            drop=bool(BARE_MARKER_RE.match(text) or SPEND_RE.search(text) or len(text) < 40),
        )
        if markers and markers[-1].passage == number:
            # "READING PASSAGE 2" followed by its rubric: one boundary.
            previous = markers[-1]
            previous.first = previous.first or marker.first
            previous.last = previous.last or marker.last
            if marker.drop:
                # Keep the earlier index as the boundary; drop this one too.
                markers.append(Marker(index, number, drop=True))
            continue
        markers.append(marker)
    return markers


def _section_range(section) -> tuple[int, int] | None:
    match = RANGE_RE.search(section.instructions or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def _group_numbers(group) -> list[int]:
    return sorted(q.number for q in group.questions.all())


def _standard_ranges(total: int, passages: int) -> list[tuple[int, int]] | None:
    if passages == 3 and total == 40:
        return [(1, 13), (14, 26), (27, 40)]
    return None


def plan_test(test) -> Plan:
    if test.skill != Skill.READING:
        return Plan(test, "skip", "not a reading test")

    sections = list(
        Section.objects.filter(test=test)
        .prefetch_related("blocks", "groups__questions")
        .order_by("order")
    )
    if not sections:
        return Plan(test, "skip", "no sections")
    groups = [g for s in sections for g in s.groups.order_by("order")]
    numbers = sorted(n for g in groups for n in _group_numbers(g))
    if not numbers:
        return Plan(test, "skip", "no questions")

    if len(sections) == 1:
        return _plan_blob(test, sections[0], groups, numbers)
    return _plan_regroup(test, sections, groups)


def _plan_blob(test, section, groups, numbers) -> Plan:
    blocks = list(section.blocks.order_by("order"))
    markers = find_markers(blocks)
    boundaries = []
    seen = set()
    for marker in markers:
        if marker.passage in seen:
            continue
        seen.add(marker.passage)
        boundaries.append(marker)

    if len(boundaries) < 2:
        if numbers[-1] - numbers[0] >= 20:
            return Plan(
                test, "skip", f"one section with Q{numbers[0]}–{numbers[-1]} but no passage markers"
            )
        return Plan(test, "ok", "single passage")

    passage_numbers = [m.passage for m in boundaries]
    if passage_numbers != list(range(1, len(boundaries) + 1)):
        # Text before the first marker is allowed only when "PASSAGE 1" is
        # implicit: markers for 2 and 3 alone.
        if passage_numbers == list(range(2, len(boundaries) + 2)):
            boundaries.insert(0, Marker(0, 1))
        else:
            return Plan(test, "skip", f"passage markers out of order: {passage_numbers}")

    ranges = []
    for marker in boundaries:
        ranges.append((marker.first, marker.last))
    if any(r[0] is None for r in ranges):
        standard = _standard_ranges(len(numbers), len(boundaries))
        if standard is None:
            return Plan(test, "skip", "passages found but their question ranges are not stated")
        ranges = [r if r[0] is not None else standard[i] for i, r in enumerate(ranges)]

    dropped = {m.block_index for m in markers if m.drop}
    passages = []
    for i, marker in enumerate(boundaries):
        end = boundaries[i + 1].block_index if i + 1 < len(boundaries) else len(blocks)
        own = [
            b
            for j, b in enumerate(blocks[marker.block_index : end], start=marker.block_index)
            if j not in dropped
        ]
        passages.append(
            {"title": "", "blocks": own, "groups": [], "first": ranges[i][0], "last": ranges[i][1]}
        )
    if not _assign_groups(passages, groups):
        return Plan(test, "skip", "a question group straddles two passages")
    if any(not p["blocks"] for p in passages):
        return Plan(test, "skip", "a passage has no text")
    for i, passage in enumerate(passages):
        passage["title"] = section.title if i == 0 and len(passages) == 1 else _title(passage, i)
    return Plan(test, "split", passages=passages)


def _title(passage, index) -> str:
    """The passage's own heading if it opens with one, else "Reading Passage n"."""
    first = passage["blocks"][0]
    text = plain(first.text).strip()
    if first.kind in (BlockKind.SECTION, BlockKind.HEADING) and 0 < len(text) <= 120:
        return text
    return f"Reading Passage {index + 1}"


def _assign_groups(passages, groups) -> bool:
    for group in groups:
        nums = _group_numbers(group)
        if not nums:
            continue
        home = [
            p for p in passages if p["first"] is not None and p["first"] <= nums[0] <= p["last"]
        ]
        if len(home) != 1 or nums[-1] > home[0]["last"]:
            return False
        home[0]["groups"].append(group)
    return True


def _plan_regroup(test, sections, groups) -> Plan:
    """Several sections already: check each group sits under the passage its numbers say."""
    ranges = [_section_range(s) for s in sections]
    if any(r is None for r in ranges):
        # Without stated ranges, numbers rising section by section is all
        # there is to check.
        last = 0
        for section in sections:
            nums = sorted(n for g in section.groups.all() for n in _group_numbers(g))
            if nums and nums[0] <= last:
                return Plan(test, "skip", "question numbers overlap between passages")
            last = nums[-1] if nums else last
        return Plan(test, "ok", f"{len(sections)} passages")

    passages = [
        {
            "title": s.title,
            "blocks": list(s.blocks.order_by("order")),
            "groups": [],
            "first": r[0],
            "last": r[1],
            "section": s,
        }
        for s, r in zip(sections, ranges, strict=True)
    ]
    if not _assign_groups(passages, groups):
        return Plan(test, "skip", "a group's questions fall outside every passage range")
    moved = any(g.section_id != p["section"].id for p in passages for g in p["groups"])
    if not moved:
        return Plan(test, "ok", f"{len(sections)} passages")
    return Plan(test, "regroup", passages=passages)


@transaction.atomic
def apply_plan(plan: Plan) -> None:
    """Rewrite sections, blocks and groups to match the plan."""
    if plan.action not in ("split", "regroup"):
        return
    test = plan.test
    existing = list(Section.objects.filter(test=test).order_by("order"))
    planned_blocks = {b.pk for p in plan.passages for b in p["blocks"]}

    # Marker lines ("READING PASSAGE 2") become section titles; drop them first
    # so they cannot hold an order a moved block needs.
    Block.objects.filter(section__test=test).exclude(pk__in=planned_blocks).delete()

    # Park every order above anything in use. The (parent, order) unique
    # constraints are checked row by row, so moves must never pass through a
    # taken slot; +10000 clears every real order in one statement.
    Section.objects.filter(test=test).update(order=F("order") + 10000)
    Block.objects.filter(section__test=test).update(order=F("order") + 10000)
    QuestionGroup.objects.filter(section__test=test).update(order=F("order") + 10000)

    keep_ids = set()
    for index, passage in enumerate(plan.passages):
        section = passage.get("section") or (existing[index] if index < len(existing) else None)
        if section is None:
            section = Section.objects.create(
                test=test,
                order=index + 1,
                title=passage["title"],
                transcript_visibility=existing[0].transcript_visibility,
            )
        section.order = index + 1
        section.title = passage["title"] or section.title
        section.instructions = f"Questions {passage['first']}\u2013{passage['last']}"
        section.save(update_fields=["order", "title", "instructions", "updated_at"])
        keep_ids.add(section.pk)

        for order, block in enumerate(passage["blocks"], start=1):
            Block.objects.filter(pk=block.pk).update(section=section, order=order + 5000)
        groups = sorted(passage["groups"], key=lambda g: _group_numbers(g)[0])
        for order, group in enumerate(groups, start=1):
            QuestionGroup.objects.filter(pk=group.pk).update(section=section, order=order + 5000)

    for section in Section.objects.filter(test=test):
        Block.objects.filter(section=section).update(order=F("order") - 5000)
        QuestionGroup.objects.filter(section=section).update(order=F("order") - 5000)

    for section in existing:
        if section.pk not in keep_ids:
            section.delete()
