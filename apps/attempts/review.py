"""The passage or transcript as the review page shows it, with answer evidence.

After submission the student sees the text again with, for every question,
the words its answer comes from highlighted. The text is rebuilt here from the
content tables rather than taken from the published payload, because the
payload withholds listening transcripts until submission -- which is now.
"""

from apps.common.text import split_bold
from apps.content.enums import Skill, TranscriptVisibility
from apps.content.evidence import locate_in_blocks, plain
from apps.content.models import Section


def review_sections(test):
    """(sections payload, locate(question) -> evidence dict or None)."""
    sections = list(Section.objects.filter(test=test).prefetch_related("blocks").order_by("order"))
    label_key = "label" if test.skill == Skill.READING else "speaker"

    payload = []
    texts: dict[int, list[str]] = {}
    for section in sections:
        hidden = (
            test.skill == Skill.LISTENING
            and section.transcript_visibility == TranscriptVisibility.NEVER
        )
        blocks = [] if hidden else list(section.blocks.all())
        texts[section.id] = [plain(b.text) for b in blocks]
        payload.append(
            {
                "id": section.id,
                "order": section.order,
                "title": section.title,
                "blocks": [
                    {
                        "kind": b.kind,
                        label_key: b.label,
                        "text": b.text,
                        "parts": split_bold(b.text) if b.text else [],
                    }
                    for b in blocks
                ],
            }
        )

    def locate(question):
        """Where the stored quote sits now, in plain-text offsets of one block.

        Searched only in the question's own section. A quote that no longer
        matches (the passage was edited since) shows nothing rather than
        something near it.
        """
        section_id = question.group.section_id
        found = locate_in_blocks(question.evidence_quote, texts.get(section_id, []))
        if not found:
            return None
        block, start, end = found
        return {
            "sectionId": section_id,
            "blockIndex": block,
            "start": start,
            "end": end,
            "quote": texts[section_id][block][start:end],
        }

    return payload, locate


__all__ = ["review_sections"]
