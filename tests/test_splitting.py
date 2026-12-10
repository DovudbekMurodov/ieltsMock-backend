"""Full reading tests are split into one section per passage."""

import pytest
from django.core.management import call_command

from apps.content.importing import import_test
from apps.content.models import Block, Section
from apps.content.splitting import apply_plan, find_markers, plan_test

pytestmark = pytest.mark.django_db


def gap(number):
    return {
        "number": number,
        "type": "gap",
        "prompt": f"Q{number} ______.",
        "acceptedAnswers": [f"a{number}"],
    }


def full_paper(markers=True, ranges=True):
    paragraphs = []
    for n, (first, last) in enumerate([(1, 13), (14, 26), (27, 40)], start=1):
        if markers:
            paragraphs.append({"text": f"READING PASSAGE {n}"})
            if ranges:
                paragraphs.append(
                    {
                        "text": f"You should spend about 20 minutes on Questions {first}–{last}, "
                        f"which are based on Reading Passage {n} below."
                    }
                )
        paragraphs += [
            {"label": "A", "text": f"Passage {n} first paragraph."},
            {"label": "B", "text": f"Passage {n} second paragraph."},
        ]
    groups = [
        {"instructions": "Write ONE WORD.", "questions": [gap(i) for i in range(a, b + 1)]}
        for a, b in [(1, 7), (8, 13), (14, 26), (27, 33), (34, 40)]
    ]
    return {
        "title": "Full paper",
        "skill": "reading",
        "timeLimitMinutes": 60,
        "passage": {"title": "Full paper", "paragraphs": paragraphs},
        "groups": groups,
    }


def layout(test):
    out = []
    for section in Section.objects.filter(test=test).order_by("order"):
        numbers = sorted(q.number for g in section.groups.all() for q in g.questions.all())
        texts = [b.text for b in section.blocks.order_by("order")]
        out.append((section.title, section.instructions, numbers[0], numbers[-1], texts))
    return out


def test_markers_are_found_with_their_ranges():
    blocks = [
        Block(text="READING PASSAGE 2"),
        Block(
            text="You should spend about 20 minutes on Questions 14–26, which are "
            "based on Reading Passage 2 below."
        ),
    ]
    (marker, *_rest) = find_markers(blocks)
    assert (marker.passage, marker.first, marker.last, marker.drop) == (2, 14, 26, True)


def test_a_pasted_full_paper_is_split_on_import():
    test = import_test(full_paper())

    sections = layout(test)
    assert [(s[2], s[3]) for s in sections] == [(1, 13), (14, 26), (27, 40)]
    assert [s[1] for s in sections] == ["Questions 1–13", "Questions 14–26", "Questions 27–40"]
    # The marker lines became structure, not passage text.
    assert sections[1][4] == ["Passage 2 first paragraph.", "Passage 2 second paragraph."]


def test_markers_without_ranges_use_the_standard_split():
    test = import_test(full_paper(ranges=False))
    assert [(s[2], s[3]) for s in layout(test)] == [(1, 13), (14, 26), (27, 40)]


def test_forty_questions_without_markers_are_reported_not_guessed():
    test = import_test(full_paper(markers=False))

    assert Section.objects.filter(test=test).count() == 1
    plan = plan_test(test)
    assert plan.action == "skip"
    assert "no passage markers" in plan.reason


def test_a_group_under_the_wrong_passage_is_moved():
    test = import_test(full_paper())
    first, second, _ = Section.objects.filter(test=test).order_by("order")
    stray = second.groups.get()
    stray.section = first
    stray.order = 99
    stray.save()

    plan = plan_test(test)
    assert plan.action == "regroup"
    apply_plan(plan)
    assert [(s[2], s[3]) for s in layout(test)] == [(1, 13), (14, 26), (27, 40)]


def test_the_command_is_a_dry_run_by_default(capsys):
    test = import_test(full_paper())
    first, second, _ = Section.objects.filter(test=test).order_by("order")
    second.groups.update(section=first, order=99)

    call_command("split_passages", test=test.slug)
    assert Section.objects.get(pk=second.pk).groups.count() == 0
    assert "would fix" in capsys.readouterr().out

    call_command("split_passages", test=test.slug, apply=True)
    assert Section.objects.get(pk=second.pk).groups.count() == 1


def test_a_single_passage_is_left_alone():
    doc = full_paper(markers=False)
    doc["groups"] = [{"questions": [gap(i) for i in range(1, 14)]}]
    test = import_test(doc)
    assert plan_test(test).action == "ok"
