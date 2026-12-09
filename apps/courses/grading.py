"""Pure marking functions for the course. No database access here."""

import re

from apps.grading.normalize import normalize

PASS_MARK = 29  # out of 30: the 95% gate before listening opens
TFNG_VALUES = ("T", "F", "NG")
TFNG_ALIASES = {
    "t": "T",
    "true": "T",
    "f": "F",
    "false": "F",
    "ng": "NG",
    "not given": "NG",
    "notgiven": "NG",
}

# Ignored anywhere in a typed answer, not only at the edges: "o'clock" and
# "oclock", "$15" and "15" are the same answer to an A2 student.
IGNORED = re.compile(r"""[.,!?"$%'`]""")


def normalize_typed(value) -> str:
    text = normalize(value)
    text = IGNORED.sub("", text)
    return " ".join(text.split())


def normalize_tfng(value) -> str | None:
    if value is None:
        return None
    return TFNG_ALIASES.get(str(value).strip().casefold())


def gap_correct(given, accepted) -> bool:
    typed = normalize_typed(given)
    if not typed:
        return False
    return typed in {normalize_typed(a) for a in accepted}


def as_index(value):
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def mark_question(kind: str, answer, given) -> bool:
    if kind == "tfng":
        return given is not None and normalize_tfng(given) == answer
    if kind == "gap":
        return gap_correct(given, answer)
    if kind == "mc":
        index = as_index(given)
        return index is not None and index == answer
    raise ValueError(f"unknown question kind {kind!r}")


def mark_reading(questions, answers: dict) -> dict:
    """questions: iterable of objects with id, kind, answer."""
    results = []
    for question in questions:
        given = answers.get(str(question.id))
        if given is None:
            given = answers.get(question.id)
        correct = mark_question(question.kind, question.answer, given)
        results.append(
            {
                "id": question.id,
                "correct": correct,
                "given": given,
                "rightAnswer": question.answer,
            }
        )
    return summarise(results)


def mark_listening(items, answers: dict) -> dict:
    results = []
    for item in items:
        given = answers.get(str(item.id))
        if given is None:
            given = answers.get(item.id)
        results.append(
            {
                "id": item.id,
                "correct": gap_correct(given, item.answers),
                "given": given,
                "rightAnswer": list(item.answers),
            }
        )
    return summarise(results)


def mark_exercises(key: dict, answers: dict) -> dict:
    results = []
    for qid, right in key.items():
        given = as_index(answers.get(qid))
        results.append({"id": qid, "correct": given == right, "given": given, "rightAnswer": right})
    summary = summarise(results)
    summary["passed"] = passed(summary["score"], summary["max"])
    return summary


def passed(score: int, total: int) -> bool:
    """29/30 passes, 28/30 does not; scaled for sets of another size."""
    if total <= 0:
        return False
    return score * 30 >= PASS_MARK * total


def summarise(results: list) -> dict:
    return {
        "score": sum(1 for r in results if r["correct"]),
        "max": len(results),
        "results": results,
    }
