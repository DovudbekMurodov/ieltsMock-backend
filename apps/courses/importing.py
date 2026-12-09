"""Load course content from the JSON format teachers author in.

Idempotent: units are matched on (level, order) and questions, words and
listening items on their position, so re-importing a corrected file updates
rows in place instead of duplicating them. Student progress is keyed on the
unit row, so it survives a re-import.
"""

from django.db import transaction

from .models import Level, Listening, ListeningItem, Question, QuestionKind, Reading, Unit, Word


class CourseImportError(Exception):
    def __init__(self, problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def validate(document) -> list[str]:
    problems = []
    if not isinstance(document, dict):
        return ["The document must be a JSON object."]
    if not document.get("level"):
        problems.append('Missing "level" (e.g. "A2").')
    units = document.get("units")
    if not isinstance(units, list) or not units:
        return [*problems, 'Missing "units" list.']

    seen = set()
    for index, unit in enumerate(units, start=1):
        where = f"unit #{index}"
        order = unit.get("order")
        if not isinstance(order, int) or order < 1:
            problems.append(f"{where}: order must be a positive integer.")
        elif order in seen:
            problems.append(f"{where}: order {order} appears twice.")
        seen.add(order)
        if not unit.get("topic"):
            problems.append(f"{where}: missing topic.")

        reading = unit.get("reading") or {}
        if not reading.get("title") or not reading.get("paragraphs"):
            problems.append(f"{where}: reading needs a title and paragraphs.")
        for q in reading.get("tfng", []):
            if q.get("answer") not in ("T", "F", "NG"):
                problems.append(f"{where}: TFNG answer must be T, F or NG ({q.get('prompt')!r}).")
        for q in reading.get("gap", []):
            if not q.get("answers"):
                problems.append(f"{where}: gap question without answers ({q.get('prompt')!r}).")
        for q in reading.get("mc", []):
            options = q.get("options") or []
            answer = q.get("answer")
            if len(options) < 2 or not isinstance(answer, int) or not 0 <= answer < len(options):
                problems.append(f"{where}: MC needs options and a valid answer index.")

        words = unit.get("words", [])
        for w in words:
            missing = [f for f in ("en", "uz", "synonym", "example") if not w.get(f)]
            if missing:
                problems.append(f"{where}: word {w.get('en')!r} missing {', '.join(missing)}.")
        if words and len(words) < 3:
            problems.append(f"{where}: needs at least 3 words for exercises.")

        listening = unit.get("listening") or {}
        if not listening.get("lines") or not listening.get("items"):
            problems.append(f"{where}: listening needs lines and items.")
        for item in listening.get("items", []):
            if "___" not in item.get("label", "") or not item.get("answers"):
                label = item.get("label")
                problems.append(f"{where}: listening item {label!r} needs ___ and answers.")
    return problems


@transaction.atomic
def import_course(document) -> tuple[Level, int]:
    problems = validate(document)
    if problems:
        raise CourseImportError(problems)

    level, _ = Level.objects.get_or_create(
        code=document["level"],
        defaults={"title": document.get("title") or document["level"]},
    )
    if document.get("title") and level.title != document["title"]:
        level.title = document["title"]
        level.save(update_fields=["title"])

    count = 0
    for data in document["units"]:
        unit, _ = Unit.objects.update_or_create(
            level=level,
            order=data["order"],
            defaults={"topic": data["topic"], "topic_uz": data.get("topic_uz", "")},
        )
        _import_reading(unit, data["reading"])
        _import_words(unit, data.get("words", []))
        _import_listening(unit, data["listening"])
        count += 1
    return level, count


def _import_reading(unit, data):
    Reading.objects.update_or_create(
        unit=unit, defaults={"title": data["title"], "paragraphs": data["paragraphs"]}
    )
    rows = (
        [(QuestionKind.TFNG, q["prompt"], [], q["answer"]) for q in data.get("tfng", [])]
        + [(QuestionKind.GAP, q["prompt"], [], q["answers"]) for q in data.get("gap", [])]
        + [(QuestionKind.MC, q["prompt"], q["options"], q["answer"]) for q in data.get("mc", [])]
    )
    for order, (kind, prompt, options, answer) in enumerate(rows, start=1):
        Question.objects.update_or_create(
            unit=unit,
            order=order,
            defaults={"kind": kind, "prompt": prompt, "options": options, "answer": answer},
        )
    unit.questions.filter(order__gt=len(rows)).delete()


def _import_words(unit, words):
    for order, w in enumerate(words, start=1):
        Word.objects.update_or_create(
            unit=unit,
            order=order,
            defaults={
                "en": w["en"],
                "uz": w["uz"],
                "ru": w.get("ru", ""),
                "synonym": w["synonym"],
                "example": w["example"],
            },
        )
    unit.words.filter(order__gt=len(words)).delete()


def _import_listening(unit, data):
    # The recording is attached in the admin and kept across re-imports.
    listening, _ = Listening.objects.update_or_create(
        unit=unit,
        defaults={
            "title": data["title"],
            "intro_uz": data.get("intro_uz", ""),
            "form_title": data.get("form_title", ""),
            "lines": data["lines"],
        },
    )
    items = data["items"]
    for order, item in enumerate(items, start=1):
        ListeningItem.objects.update_or_create(
            listening=listening,
            order=order,
            defaults={"label": item["label"], "answers": item["answers"]},
        )
    listening.items.filter(order__gt=len(items)).delete()
