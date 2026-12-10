"""Answer evidence: where in the passage or transcript each answer comes from."""

import pytest
from django.core.management import call_command

from apps.content.enums import EvidenceSource, QuestionType
from apps.content.evidence import (
    Document,
    answer_variants,
    find_evidence,
    locate,
    locate_in_blocks,
    sentence_spans,
)
from apps.content.importing import import_test
from apps.content.models import Question

PASSAGE = [
    {
        "label": "A",
        "text": "Coffee began in Ethiopia. Goat herders noticed their animals grew lively.",
    },
    {
        "label": "B",
        "text": "The first coffee house in London opened in 1652. It was run by a "
        "Greek servant called **Pasqua Rosée**.",
    },
    {
        "label": "C",
        "text": "By 1700 there were hundreds of coffee houses. Merchants used them as offices, "
        "and the insurance market grew out of one of them.",
    },
]


def doc():
    return Document.from_blocks(PASSAGE)


# --- matching primitives ------------------------------------------------------


def test_locate_ignores_case_quotes_and_punctuation():
    text = "It was run by a Greek servant called ‘Pasqua’ — then sold."
    assert locate("GREEK SERVANT called 'Pasqua'", text) == (16, 44)


def test_locate_matches_whole_words_only():
    assert locate("art", "They start early.") is None


def test_sentences_keep_their_offsets():
    text = "One here. Two there! Three?"
    assert [text[s:e] for s, e in sentence_spans(text)] == ["One here.", "Two there!", "Three?"]


def test_numeric_answers_are_not_split_on_slashes():
    assert answer_variants("24/08/1979") == ["24/08/1979"]
    assert sorted(answer_variants("colour/color")) == ["color", "colour"]


def test_bold_markers_do_not_shift_offsets():
    found = locate_in_blocks("Pasqua Rosée", [b["text"] for b in doc().blocks])
    block, start, end = found
    assert doc().blocks[block]["text"][start:end] == "Pasqua Rosée"


# --- strategies ---------------------------------------------------------------


def test_the_solution_excerpt_wins():
    found = find_evidence(
        doc(),
        qtype=QuestionType.TFNG,
        prompt="Coffee houses were used for business.",
        answers=["TRUE"],
        explanation="The answer is TRUE.\n\n“Merchants used them as offices”",
    )
    assert found.source == EvidenceSource.EXCERPT
    assert found.quote == "Merchants used them as offices"


def test_an_excerpt_with_an_ellipsis_spans_its_pieces():
    found = find_evidence(
        doc(),
        qtype=QuestionType.TFNG,
        prompt="x",
        answers=["TRUE"],
        explanation="\n\n“Merchants used them as offices, ... the insurance market grew”",
    )
    assert found.quote.startswith("Merchants used them as offices")
    assert found.quote.endswith("insurance market grew")


def test_explanation_quotes_pick_the_sentence_holding_the_answer():
    found = find_evidence(
        doc(),
        qtype=QuestionType.GAP,
        prompt="London's first coffee house opened in ______.",
        answers=["1652"],
        explanation="The text says 'coffee house in London opened in 1652'. Not 'By 1700'.",
    )
    assert found.source == EvidenceSource.EXPLANATION
    assert found.quote == "The first coffee house in London opened in 1652."


def test_a_gap_answer_said_once_is_located():
    found = find_evidence(
        doc(), qtype=QuestionType.GAP, prompt="Coffee began in ______.", answers=["Ethiopia"]
    )
    assert found.source == EvidenceSource.AUTO
    assert found.quote == "Coffee began in Ethiopia."


def test_a_gap_answer_missing_from_the_text_gets_nothing():
    found = find_evidence(
        doc(), qtype=QuestionType.GAP, prompt="Coffee began in ______.", answers=["Yemen"]
    )
    assert found is None


def test_not_given_never_gets_evidence():
    found = find_evidence(
        doc(),
        qtype=QuestionType.TFNG,
        prompt="Coffee began in Ethiopia.",
        answers=["NOT GIVEN"],
        explanation="\n\n“Coffee began in Ethiopia.”",
    )
    assert found is None


def test_which_paragraph_answers_point_at_that_paragraph():
    found = find_evidence(
        doc(),
        qtype=QuestionType.MATCHING,
        prompt="the origin of insurance",
        answers=["Paragraph C"],
        option_texts=["Paragraph C"],
        other_options=["Paragraph A", "Paragraph B"],
    )
    assert found.quote.startswith("By 1700")


def test_a_weak_keyword_overlap_is_not_shown():
    found = find_evidence(
        doc(), qtype=QuestionType.TFNG, prompt="Tea was more popular.", answers=["FALSE"]
    )
    assert found is None


def test_a_sentence_naming_a_wrong_option_as_strongly_is_rejected():
    transcript = [
        {"speaker": "Man", "text": "We could take the bus or the train to the museum."},
    ]
    found = find_evidence(
        Document.from_blocks(transcript),
        qtype=QuestionType.MCQ,
        prompt="How will they travel to the museum?",
        answers=["train"],
        option_texts=["train"],
        other_options=["bus", "car"],
    )
    assert found is None


# --- stored, backfilled, reviewed --------------------------------------------


def coffee_test():
    return import_test(
        {
            "title": "Coffee",
            "skill": "reading",
            "timeLimitMinutes": 20,
            "passage": {"title": "Coffee", "paragraphs": PASSAGE},
            "questions": [
                {
                    "number": 1,
                    "type": "gap",
                    "prompt": "Coffee began in ______.",
                    "acceptedAnswers": ["Ethiopia"],
                },
                {
                    "number": 2,
                    "type": "gap",
                    "prompt": "Opened in ______.",
                    "acceptedAnswers": ["1999"],
                },
            ],
        }
    )


@pytest.mark.django_db
def test_backfill_is_a_dry_run_until_applied():
    test = coffee_test()
    call_command("backfill_evidence", test=test.slug, stdout=None)
    assert not Question.objects.filter(test=test).exclude(evidence_quote="").exists()

    call_command("backfill_evidence", test=test.slug, apply=True)
    q1, q2 = Question.objects.filter(test=test).order_by("number")
    assert q1.evidence_quote == "Coffee began in Ethiopia."
    assert q1.evidence_source == EvidenceSource.AUTO
    assert q2.evidence_quote == ""


@pytest.mark.django_db
def test_backfill_never_overwrites_staff_evidence():
    test = coffee_test()
    q1 = Question.objects.get(test=test, number=1)
    q1.evidence_quote, q1.evidence_source = "", EvidenceSource.STAFF
    q1.save()

    call_command("backfill_evidence", test=test.slug, apply=True)
    q1.refresh_from_db()
    assert (q1.evidence_quote, q1.evidence_source) == ("", EvidenceSource.STAFF)


@pytest.mark.django_db
def test_staff_editing_the_quote_marks_it_as_staff(client):
    from django.contrib.auth import get_user_model
    from django.urls import reverse

    client.force_login(
        get_user_model().objects.create_user(
            email="ed@example.com", password="pw-test-1234", is_staff=True
        )
    )
    question = Question.objects.get(test=coffee_test(), number=1)
    url = reverse("dashboard:hx-question", args=[question.pk])

    client.post(
        url,
        {"prompt": question.prompt, "explanation": "", "evidence_quote": question.evidence_quote},
    )
    question.refresh_from_db()
    assert question.evidence_source == ""  # unchanged quote: still automatic

    client.post(
        url, {"prompt": question.prompt, "explanation": "", "evidence_quote": "Coffee began"}
    )
    question.refresh_from_db()
    assert (question.evidence_quote, question.evidence_source) == ("Coffee began", "staff")

    # A form without the box (an older row) leaves the evidence alone.
    client.post(url, {"prompt": "New prompt ______.", "explanation": ""})
    question.refresh_from_db()
    assert question.evidence_quote == "Coffee began"
