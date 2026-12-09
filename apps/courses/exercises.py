"""Build a shuffled 30-question word-exercise set from a unit's 10 words.

Pure: takes plain word dicts and a seeded Random, returns the questions the
student sees and, separately, the key that stays on the server.
"""

import random
import re

GAP = "___"
SUFFIXES = r"(?:s|es|ed|d|ing)?"


def blank_out(example: str, headword: str) -> str:
    """Replace the headword (or a simple inflection of it) with a gap."""
    pattern = re.compile(
        r"(?<![A-Za-z])" + re.escape(headword) + SUFFIXES + r"(?![A-Za-z])", re.IGNORECASE
    )
    blanked, count = pattern.subn(GAP, example, count=1)
    if count:
        return blanked
    return f"{example} ({GAP})"


def _options(right: str, pool: list[str], rng: random.Random, size: int = 3) -> list[str]:
    distractors = [p for p in dict.fromkeys(pool) if p and p != right]
    rng.shuffle(distractors)
    options = [right, *distractors[: size - 1]]
    rng.shuffle(options)
    return options


def build_set(words: list[dict], rng: random.Random) -> tuple[list[dict], dict]:
    """words: [{"en", "uz", "synonym", "example"}]. Returns (questions, key)."""
    raw = []
    for word in words:
        raw.append(("translate", word["en"], word["uz"], [w["uz"] for w in words]))
        raw.append(("synonym", word["en"], word["synonym"], [w["synonym"] for w in words]))
        raw.append(
            ("gap", blank_out(word["example"], word["en"]), word["en"], [w["en"] for w in words])
        )
    rng.shuffle(raw)

    questions, key = [], {}
    for number, (kind, prompt, right, pool) in enumerate(raw, start=1):
        qid = f"q{number}"
        options = _options(right, pool, rng)
        questions.append({"id": qid, "kind": kind, "prompt": prompt, "options": options})
        key[qid] = options.index(right)
    return questions, key
