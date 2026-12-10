"""Validation and band arithmetic for practice-track entries.

Kept free of request handling so the rules can be tested directly: what each
skill must carry, which band a 40-question result maps to, and how four
criterion bands become one overall band.
"""

import datetime
from decimal import Decimal, InvalidOperation

from rest_framework.exceptions import ValidationError

from apps.grading.band_scales import ACADEMIC_READING, LISTENING
from apps.grading.bands import round_to_half_band

from .models import TrackSkill

# General Training reading needs more right answers for the same band.
# Indicative, like the other two tables in apps.grading.band_scales.
GENERAL_READING = [
    (40, 40, "9.0"),
    (39, 39, "8.5"),
    (37, 38, "8.0"),
    (36, 36, "7.5"),
    (34, 35, "7.0"),
    (32, 33, "6.5"),
    (30, 31, "6.0"),
    (27, 29, "5.5"),
    (23, 26, "5.0"),
    (19, 22, "4.5"),
    (15, 18, "4.0"),
    (12, 14, "3.5"),
    (9, 11, "3.0"),
    (6, 8, "2.5"),
    (4, 5, "2.0"),
    (2, 3, "1.5"),
    (1, 1, "1.0"),
    (0, 0, "0.0"),
]

TABLES = {
    ("listening", ""): LISTENING,
    ("reading", "academic"): ACADEMIC_READING,
    ("reading", "general"): GENERAL_READING,
}

# The published tables are defined over a full 40-question paper only.
BAND_TOTAL = 40

CRITERIA = {
    TrackSkill.WRITING: ("ta", "cc", "lr", "gra"),
    TrackSkill.SPEAKING: ("fc", "lr", "gra", "pr"),
}
WRITING_TASKS = ("task1", "task2")
SPEAKING_TASKS = ("part1", "part2", "part3", "full")
MODULES = ("academic", "general")
SCORERS = ("self", "teacher", "ai")

MAX_TOTAL = 200
MAX_MINUTES = 600
MAX_WORDS = 5000
MAX_TITLE = 200
MAX_COMMENT = 2000
MAX_CLIENT_ID = 64
OLDEST_DAYS = 3650
FUTURE_DAYS = 1


def raw_to_band(skill: str, module: str, correct: int, total: int) -> Decimal | None:
    """Band for a full 40-question reading or listening result, else None."""
    if total != BAND_TOTAL:
        return None
    table = TABLES.get((skill, module if skill == "reading" else ""))
    if table is None:
        return None
    for low, high, band in table:
        if low <= correct <= high:
            return Decimal(band)
    return None


def overall_from_criteria(bands) -> Decimal:
    """Average of the four criteria, rounded to the nearest half band.

    A quarter rounds up: 6.25 is 6.5 and 6.75 is 7.0, as the brief asked.
    """
    values = [Decimal(str(b)) for b in bands]
    return round_to_half_band(sum(values) / len(values))


# --- field parsing -----------------------------------------------------------------


def _int(value, field, errors, *, low=0, high=None, required=False):
    if value in (None, ""):
        if required:
            errors[field] = "Required."
        return None
    if isinstance(value, bool):
        errors[field] = "Must be a whole number."
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        errors[field] = "Must be a whole number."
        return None
    if isinstance(value, float) and value != number:
        errors[field] = "Must be a whole number."
        return None
    if number < low or (high is not None and number > high):
        errors[field] = (
            f"Must be between {low} and {high}." if high is not None else f"Must be at least {low}."
        )
        return None
    return number


def parse_band(value) -> Decimal | None:
    """A band in 0-9 in half steps, or None if it is not one."""
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        band = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not band.is_finite() or band < 0 or band > 9 or (band * 2) % 1 != 0:
        return None
    return band.quantize(Decimal("0.1"))


def _text(value, field, errors, limit):
    if value is None:
        return ""
    if not isinstance(value, str):
        errors[field] = "Must be text."
        return ""
    value = value.strip()
    if len(value) > limit:
        errors[field] = f"At most {limit} characters."
        return ""
    return value


def _choice(value, field, errors, options, *, default=""):
    if value in (None, ""):
        return default
    if value not in options:
        errors[field] = f"Must be one of: {', '.join(options)}."
        return default
    return value


def _date(value, field, errors, today):
    if value in (None, ""):
        errors[field] = "Required."
        return None
    try:
        day = datetime.date.fromisoformat(str(value))
    except ValueError:
        errors[field] = "Use YYYY-MM-DD."
        return None
    if day < today - datetime.timedelta(days=OLDEST_DAYS) or day > today + datetime.timedelta(
        days=FUTURE_DAYS
    ):
        errors[field] = "Date is out of range."
        return None
    return day


# --- the entry ---------------------------------------------------------------------


def validate_entry(data: dict, today: datetime.date) -> dict:
    """Check a camelCase payload and return model field values.

    Every column is returned, with the ones a skill does not use blanked, so a
    PATCH that changes the skill cannot leave stale values behind.
    """
    if not isinstance(data, dict):
        raise ValidationError({"detail": "Expected an object."})

    errors: dict = {}
    skill = _choice(data.get("skill"), "skill", errors, TrackSkill.values)
    if not skill:
        errors.setdefault("skill", "Required.")

    fields = {
        "skill": skill,
        "date": _date(data.get("date"), "date", errors, today),
        "title": _text(data.get("title"), "title", errors, MAX_TITLE),
        "minutes": _int(data.get("minutes"), "minutes", errors, high=MAX_MINUTES),
        "comment": _text(data.get("comment"), "comment", errors, MAX_COMMENT),
        "correct": None,
        "total": None,
        "module": "",
        "task": "",
        "topic": "",
        "band": None,
        "criteria": {},
        "word_count": None,
        "scored_by": "",
    }

    if skill in (TrackSkill.READING, TrackSkill.LISTENING, TrackSkill.GRAMMAR):
        total = _int(data.get("total"), "total", errors, low=1, high=MAX_TOTAL, required=True)
        correct = _int(data.get("correct"), "correct", errors, high=MAX_TOTAL, required=True)
        if correct is not None and total is not None and correct > total:
            errors["correct"] = "Cannot be more than the total."
        fields["correct"], fields["total"] = correct, total

        if skill == TrackSkill.READING:
            fields["module"] = _choice(
                data.get("module"), "module", errors, MODULES, default="academic"
            )
        if skill == TrackSkill.GRAMMAR:
            fields["topic"] = _text(data.get("topic"), "topic", errors, MAX_TITLE)
        if skill != TrackSkill.GRAMMAR and "correct" not in errors and "total" not in errors:
            fields["band"] = raw_to_band(skill, fields["module"], correct, total)

    elif skill in CRITERIA:
        if skill == TrackSkill.WRITING:
            fields["task"] = _choice(data.get("task"), "task", errors, WRITING_TASKS)
            if not fields["task"]:
                errors.setdefault("task", "Required.")
            if fields["task"] == "task1":
                fields["module"] = _choice(
                    data.get("module"), "module", errors, MODULES, default="academic"
                )
            fields["word_count"] = _int(data.get("wordCount"), "wordCount", errors, high=MAX_WORDS)
        else:
            fields["task"] = _choice(
                data.get("task"), "task", errors, SPEAKING_TASKS, default="full"
            )
            fields["topic"] = _text(data.get("topic"), "topic", errors, MAX_TITLE)
        fields["scored_by"] = _choice(data.get("scoredBy"), "scoredBy", errors, SCORERS)
        fields["criteria"], fields["band"] = _bands(skill, data, errors)

    if errors:
        raise ValidationError(errors)
    return fields


def _bands(skill, data, errors):
    raw = data.get("criteria") or {}
    if not isinstance(raw, dict):
        errors["criteria"] = "Must be an object."
        return {}, None

    names = CRITERIA[skill]
    unknown = sorted(set(raw) - set(names))
    if unknown:
        errors["criteria"] = f"Unknown criteria: {', '.join(unknown)}."
        return {}, None

    criteria = {}
    for name in names:
        value = raw.get(name)
        if value in (None, ""):
            continue
        band = parse_band(value)
        if band is None:
            errors["criteria"] = f"{name}: use a band from 0 to 9 in steps of 0.5."
            return {}, None
        criteria[name] = str(band)

    if len(criteria) == len(names):
        return criteria, overall_from_criteria(criteria.values())

    given = data.get("band")
    band = parse_band(given)
    if band is None:
        errors["band"] = (
            "Required." if given in (None, "") else "Use a band from 0 to 9 in steps of 0.5."
        )
    return criteria, band
