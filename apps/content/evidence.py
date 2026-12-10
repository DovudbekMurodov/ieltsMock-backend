# ruff: noqa: RUF001 -- curly quotes and dashes are matched on purpose.
"""Where in the passage or transcript each answer comes from.

The review page highlights, for every question, the words that give its
answer. Those words are found here, once, and stored on the question as a
verbatim quote (``Question.evidence_quote``). The review then finds the quote
again in the current text.

The rule that shapes everything below: a wrong highlight shown with confidence
is worse than no highlight. A student who is told "the answer is here" and
reads a sentence that says nothing of the kind learns to distrust the whole
page. So every strategy has to clear a bar, and a question that clears none
gets no evidence at all.

Strategies, most trusted first:

1. ``excerpt``: the ieltsx solution excerpt, imported as the last paragraph of
   the explanation inside curly quotes. It is the source's own answer
   location, so it is used whenever it can be found in the passage.
2. ``explanation``: phrases the explanation quotes in 'single' or "double"
   quotes. They are passage words too, but an explanation also quotes the
   distractors it rules out, so a sentence is only picked when it wins
   clearly.
3. ``auto``: plain matching. A gap-fill answer has to appear verbatim in the
   sentence, a "which paragraph" answer names the paragraph outright, and
   everything else needs a strong, unambiguous keyword overlap with the
   question.

NOT GIVEN answers never get evidence: by definition the text does not hold one.
"""

import re
from dataclasses import dataclass, field

from apps.common.text import split_bold

from .enums import BlockKind, EvidenceSource, QuestionType

# A highlighted sentence longer than this is a paragraph, and a paragraph is
# not "where the answer is". The located words alone are kept instead.
MAX_SENTENCE = 420

STOPWORDS = set(
    """
    a about above after again against all also am an and any are as at be because been
    before being below between both but by can could did do does doing down during each
    few for from further had has have having he her here hers herself him himself his how
    i if in into is it its itself just me more most my myself no nor not of off on once
    only or other our ours ourselves out over own same she should so some such than that
    the their theirs them themselves then there these they this those through to too
    under until up very was we were what when where which while who whom why will with
    would you your yours yourself yourselves one two may might must shall us many much
    s t don according following statement passage text writer paragraph section
    """.split()
)

QUOTE_CHARS = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "‚": "'",
        "‛": "'",
        "“": '"',
        "”": '"',
        "„": '"',
        "–": "-",
        "—": "-",
        " ": " ",
    }
)

NOT_GIVEN = {"NOT GIVEN", "NG"}
LETTER_PROMPT = re.compile(r"^(?:paragraph|section|part)\s+([A-Z])\b\.?$", re.I)
PARAGRAPH_OPTION = re.compile(r"^(?:paragraph|section)\s+([A-Z])$", re.I)


def plain(text: str) -> str:
    """Block text as the reader sees it: **bold** markers gone."""
    if not text:
        return ""
    return "".join(part["text"] for part in split_bold(text))


# --- normalised search with a map back to the original ------------------------


def _normalise(text: str) -> tuple[str, list[int]]:
    """Lowercase alphanumerics separated by single spaces, plus where each came from.

    Quotes, dashes, punctuation and runs of space all fold away, so a quote
    copied into an explanation with curly quotes and a different dash still
    finds its sentence. The index list maps every kept character back to its
    position in ``text``.
    """
    out: list[str] = []
    where: list[int] = []
    pending_space = False
    for index, char in enumerate(text.translate(QUOTE_CHARS).lower()):
        if char.isalnum():
            if pending_space and out:
                out.append(" ")
                where.append(index)
            out.append(char)
            where.append(index)
            pending_space = False
        else:
            pending_space = True
    return "".join(out), where


def locate(needle: str, haystack: str) -> tuple[int, int] | None:
    """(start, end) of ``needle`` in ``haystack``, ignoring case and punctuation.

    Matches on whole words only: "art" must not land inside "start".
    """
    norm_needle, _ = _normalise(needle)
    if not norm_needle:
        return None
    norm_hay, where = _normalise(haystack)
    padded = f" {norm_hay} "
    found = padded.find(f" {norm_needle} ")
    if found < 0:
        return None
    start = where[found]
    end = where[found + len(norm_needle) - 1] + 1
    return start, end


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.translate(QUOTE_CHARS).lower())


def stem(word: str) -> str:
    """Crude, on purpose: it only has to make 'workers' meet 'worker'."""
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def content_words(text: str) -> set[str]:
    return {stem(w) for w in words(text) if w not in STOPWORDS and (len(w) > 2 or w.isdigit())}


# --- the document --------------------------------------------------------------


@dataclass
class Sentence:
    block: int  # index into Document.blocks
    start: int
    end: int
    text: str
    tokens: set[str] = field(default_factory=set)


@dataclass
class Document:
    """One section's blocks as plain text, split into sentences."""

    blocks: list[dict]  # {"label", "kind", "text"}
    sentences: list[Sentence]

    @classmethod
    def from_blocks(cls, blocks) -> "Document":
        rows = []
        sentences = []
        for block in blocks:
            kind = getattr(block, "kind", None) or block.get("kind", BlockKind.PARAGRAPH)
            label = getattr(block, "label", None)
            if label is None:
                label = block.get("label") or block.get("speaker") or ""
            raw = getattr(block, "text", None)
            if raw is None:
                raw = block.get("text") or ""
            text = plain(raw)
            index = len(rows)
            rows.append({"label": label, "kind": kind, "text": text})
            if kind == BlockKind.RULE or not text.strip():
                continue
            for start, end in sentence_spans(text):
                piece = text[start:end]
                sentences.append(Sentence(index, start, end, piece, content_words(piece)))
        return cls(rows, sentences)

    def find(self, needle: str) -> tuple[int, int, int] | None:
        """(block, start, end) of the first place ``needle`` occurs."""
        for index, block in enumerate(self.blocks):
            span = locate(needle, block["text"])
            if span:
                return index, *span
        return None

    def sentence_at(self, block: int, offset: int) -> Sentence | None:
        for sentence in self.sentences:
            if sentence.block == block and sentence.start <= offset < sentence.end:
                return sentence
        return None


SENTENCE_END = re.compile(r"(?<=[.!?])[\"'”’)]*\s+(?=[\"'“‘(]*[A-Z0-9])")


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Sentence boundaries, keeping offsets into ``text``.

    Splits after . ! ? followed by space and a capital or digit. Abbreviations
    such as "Dr. Smith" split wrongly; that only ever makes a highlight
    shorter, never wrong.
    """
    spans = []
    cursor = 0
    for match in SENTENCE_END.finditer(text):
        if match.start() > cursor:
            spans.append((cursor, match.start()))
        cursor = match.end()
    if cursor < len(text):
        spans.append((cursor, len(text)))
    return [(s, e) for s, e in spans if text[s:e].strip()]


# --- what the explanation quotes -----------------------------------------------

EXCERPT_RE = re.compile(r"\n\n“(.+?)”\s*$", re.S)
QUOTED_RE = re.compile(
    r"(?:(?<=[\s(\[])|^)'([^']{6,}?)'(?=[\s.,;:!?)\]]|$)"
    r"|\"([^\"]{6,}?)\""
    r"|‘([^’]{6,}?)’"
    r"|“([^”]{6,}?)”"
)
ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…|\[[^\]]*\])\s*")


def split_excerpt(explanation: str) -> tuple[str, str]:
    """(prose, excerpt). The importer appends the excerpt as a final quoted paragraph."""
    match = EXCERPT_RE.search(explanation or "")
    if not match:
        return explanation or "", ""
    return explanation[: match.start()], match.group(1).strip()


def quoted_phrases(prose: str) -> list[str]:
    prose = (prose or "").replace("**", "")
    found = []
    for match in QUOTED_RE.finditer(prose):
        text = next(g for g in match.groups() if g)
        found.append(text.strip())
    return found


def pieces(quote: str) -> list[str]:
    """A quote with "..." or "[inserted words]" in it, as the runs that are verbatim."""
    return [p.strip(" ,;:") for p in ELLIPSIS.split(quote) if len(words(p)) >= 2]


# --- result --------------------------------------------------------------------


@dataclass
class Evidence:
    quote: str
    source: str
    block: int = -1


def _span_quote(doc: Document, block: int, start: int, end: int) -> str:
    """The located words widened to their sentence(s), unless that runs too long."""
    text = doc.blocks[block]["text"]
    first = doc.sentence_at(block, start)
    last = doc.sentence_at(block, max(start, end - 1))
    if first and last:
        s, e = first.start, last.end
        if e - s <= MAX_SENTENCE:
            return text[s:e].strip()
    return text[start:end].strip()


def _from_excerpt(doc: Document, excerpt: str) -> Evidence | None:
    runs = pieces(excerpt) or ([excerpt] if len(words(excerpt)) >= 2 else [])
    hits = []
    for run in runs:
        found = doc.find(run)
        if found:
            hits.append(found)
    if not hits:
        return None
    # Runs of one excerpt belong together; if they landed in different blocks
    # the longest single run is the safest thing to show.
    blocks = {b for b, _, _ in hits}
    if len(blocks) == 1:
        block = hits[0][0]
        start = min(s for _, s, _ in hits)
        end = max(e for _, _, e in hits)
        if end - start <= MAX_SENTENCE * 2:
            return Evidence(
                doc.blocks[block]["text"][start:end].strip(), EvidenceSource.EXCERPT, block
            )
    block, start, end = max(hits, key=lambda h: h[2] - h[1])
    return Evidence(_span_quote(doc, block, start, end), EvidenceSource.EXCERPT, block)


def _answer_spans(doc: Document, answers: list[str]) -> list[tuple[int, int, int]]:
    spans = []
    for answer in answers:
        for variant in answer_variants(answer):
            for index, block in enumerate(doc.blocks):
                norm_hay, where = _normalise(block["text"])
                norm_needle, _ = _normalise(variant)
                if not norm_needle:
                    continue
                padded = f" {norm_hay} "
                at = padded.find(f" {norm_needle} ")
                while at >= 0:
                    spans.append((index, where[at], where[at + len(norm_needle) - 1] + 1))
                    at = padded.find(f" {norm_needle} ", at + 1)
    return spans


def answer_variants(answer: str) -> list[str]:
    """'(the) museum' -> ['the museum', 'museum']; 'A/B' -> ['A', 'B']."""
    answer = answer.strip()
    if not answer:
        return []
    variants = set()
    # "colour/color" is two spellings; "24/08/1979" and "3/4" are one answer.
    alternatives = re.split(r"\s*/\s*|\s+or\s+", answer)
    if any(re.search(r"\d", alt) for alt in alternatives):
        alternatives = [answer]
    for alt in alternatives:
        if not alt:
            continue
        variants.add(re.sub(r"[()]", "", alt).strip())
        variants.add(re.sub(r"\([^)]*\)", "", alt).strip())
    return [v for v in variants if v and len(_normalise(v)[0]) >= 2]


def distinctive(answers: list[str]) -> bool:
    """An answer unlikely to appear by coincidence: a number, or a real word of 4+ letters."""
    for answer in answers:
        tokens = words(answer)
        if any(t.isdigit() for t in tokens):
            return True
        if any(len(t) >= 4 and t not in STOPWORDS for t in tokens):
            return True
    return False


def _best_sentence(candidates: list[tuple[Sentence, float]], margin: float) -> Sentence | None:
    if not candidates:
        return None
    ranked = sorted(candidates, key=lambda c: c[1], reverse=True)
    best = ranked[0]
    if len(ranked) > 1 and best[1] - ranked[1][1] < margin:
        return None
    return best[0]


def _from_explanation(doc, prose, question_words, answer_spans) -> Evidence | None:
    located = []
    for phrase in quoted_phrases(prose):
        for run in pieces(phrase):
            found = doc.find(run)
            if found:
                located.append(found)
    if not located:
        return None

    scores: dict[int, tuple[Sentence, float]] = {}
    for block, start, _end in located:
        sentence = doc.sentence_at(block, start)
        if sentence is None:
            continue
        key = id(sentence)
        current = scores.get(key, (sentence, 0.0))[1]
        scores[key] = (sentence, current + 2)

    answer_sentences = {
        id(s) for b, st, _ in answer_spans if (s := doc.sentence_at(b, st)) is not None
    }
    candidates = []
    for key, (sentence, score) in scores.items():
        score += 0.5 * len(sentence.tokens & question_words)
        if answer_sentences and key in answer_sentences:
            score += 3
        candidates.append((sentence, score))

    # A gap-fill answer that appears verbatim must sit in the chosen sentence;
    # otherwise the explanation was quoting something else.
    if answer_sentences:
        candidates = [c for c in candidates if id(c[0]) in answer_sentences] or []
    best = _best_sentence(candidates, margin=1.0)
    if best is None or len(best.text) > MAX_SENTENCE:
        return None
    return Evidence(best.text.strip(), EvidenceSource.EXPLANATION, best.block)


def _paragraph_by_letter(doc: Document, letter: str) -> Evidence | None:
    matches = [
        i
        for i, b in enumerate(doc.blocks)
        if b["kind"] == BlockKind.PARAGRAPH and b["label"].strip().upper() == letter.upper()
    ]
    if len(matches) != 1:
        return None
    text = doc.blocks[matches[0]]["text"].strip()
    return Evidence(text, EvidenceSource.AUTO, matches[0]) if text else None


def _auto(
    doc, qtype, prompt, answers, option_texts, other_options, answer_spans
) -> Evidence | None:
    question_words = content_words(prompt)

    if qtype == QuestionType.GAP:
        if not answer_spans:
            return None
        # The importer writes a gap prompt as "context — words ______ words".
        # The words around the blank say far more about where the answer is
        # than the table row or note heading in front of them.
        local, _, context = prompt.rpartition(" — ")[::-1] if " — " in prompt else (prompt, "", "")
        answer_words = set().union(*(content_words(a) for a in answers)) if answers else set()
        local_words = content_words(local) - answer_words
        context_words = content_words(context) - answer_words - local_words
        candidates = []
        seen = set()
        for block, start, _ in answer_spans:
            sentence = doc.sentence_at(block, start)
            if sentence is None or id(sentence) in seen:
                continue
            seen.add(id(sentence))
            score = len(sentence.tokens & local_words) + 0.3 * len(sentence.tokens & context_words)
            candidates.append((sentence, score))
        if len(candidates) == 1:
            sentence, score = candidates[0]
            # Said exactly once in the whole part, the answer is where it was
            # said -- provided it is a word distinctive enough not to turn up
            # by chance ("late", "Ridyard", "0194 885 356", not "a" or "is").
            if score > 0 or distinctive(answers):
                return Evidence(sentence.text.strip(), EvidenceSource.AUTO, sentence.block)
            return None
        best = _best_sentence(candidates, margin=1.0)
        if best is None or len(best.tokens & (local_words | context_words)) < 2:
            return None
        return Evidence(best.text.strip(), EvidenceSource.AUTO, best.block)

    if qtype == QuestionType.MATCHING:
        # "Which paragraph contains ...": the answer is the paragraph.
        for text in option_texts:
            match = PARAGRAPH_OPTION.match(text.strip())
            if match:
                return _paragraph_by_letter(doc, match.group(1))
        # Matching headings: the prompt names the paragraph.
        match = LETTER_PROMPT.match(prompt.strip())
        if match:
            return _paragraph_by_letter(doc, match.group(1))

    # Statements and options: the sentence has to carry most of the question's
    # own words, clearly more than any other sentence does.
    target = (
        question_words | set().union(*(content_words(t) for t in option_texts))
        if option_texts
        else question_words
    )
    if len(target) < 3:
        return None
    rivals = [content_words(t) for t in other_options]
    candidates = []
    for sentence in doc.sentences:
        hit = len(sentence.tokens & target)
        if hit < 3:
            continue
        # Listening distractors are said aloud on purpose; a sentence that
        # carries a wrong option as strongly as the right one proves nothing.
        if option_texts and rivals:
            own = len(sentence.tokens & set().union(*(content_words(t) for t in option_texts)))
            if own == 0 or any(len(sentence.tokens & r) >= own for r in rivals if r):
                continue
        candidates.append((sentence, hit / len(target)))
    best = _best_sentence(candidates, margin=0.2)
    if best is None or len(best.tokens & target) / len(target) < 0.5:
        return None
    if len(best.text) > MAX_SENTENCE:
        return None
    return Evidence(best.text.strip(), EvidenceSource.AUTO, best.block)


def find_evidence(
    doc: Document,
    *,
    qtype: str,
    prompt: str,
    answers: list[str],
    explanation: str = "",
    option_texts: list[str] | None = None,
    other_options: list[str] | None = None,
) -> Evidence | None:
    """The best evidence for one question, or None when nothing is trustworthy.

    ``answers`` are the accepted answer strings; ``option_texts`` the text of
    the correct option(s) for option types; ``other_options`` every wrong one.
    """
    if not doc.sentences:
        return None
    upper = {a.strip().upper() for a in answers}
    if upper and upper <= NOT_GIVEN:
        return None

    option_texts = option_texts or []
    other_options = other_options or []
    answer_spans = _answer_spans(doc, answers) if qtype == QuestionType.GAP else []

    prose, excerpt = split_excerpt(explanation)
    if excerpt:
        found = _from_excerpt(doc, excerpt)
        if found:
            return found

    found = _from_explanation(doc, prose, content_words(prompt), answer_spans)
    if found:
        return found

    return _auto(doc, qtype, prompt, answers, option_texts, other_options, answer_spans)


# --- reading it back at review time -------------------------------------------


def locate_in_blocks(quote: str, blocks: list[str]) -> tuple[int, int, int] | None:
    """(block index, start, end) of a stored quote in plain block texts.

    Exact first, then the punctuation-blind search: a staff member pasting a
    quote with straight quotes into a passage with curly ones should still see
    their highlight.
    """
    quote = (quote or "").strip()
    if not quote:
        return None
    for index, text in enumerate(blocks):
        at = text.find(quote)
        if at >= 0:
            return index, at, at + len(quote)
    for index, text in enumerate(blocks):
        span = locate(quote, text)
        if span:
            return index, *span
    return None


# --- running it over the stored content ----------------------------------------

JUDGEMENT_OPTIONS = {"YES", "NO", "TRUE", "FALSE", "NOT GIVEN"}


def evidence_for_test(test) -> list[tuple["object", Evidence | None]]:
    """(question, evidence or None) for every question of a test.

    Each question is searched for only in its own section: passage 2 never
    answers a passage 1 question, and listening Part 3 never answers Part 1.
    """
    from .models import Section

    results = []
    sections = (
        Section.objects.filter(test=test)
        .prefetch_related(
            "blocks",
            "groups__questions__answer_keys__option",
            "groups__questions__options",
            "groups__options",
        )
        .order_by("order")
    )
    for section in sections:
        doc = Document.from_blocks(list(section.blocks.all()))
        for group in section.groups.all():
            pool = list(group.options.all()) if group.has_shared_pool else []
            for question in group.questions.all():
                keys = list(question.answer_keys.all())
                answers = [k.value for k in keys]
                options = pool or list(question.options.all())
                right_ids = {k.option_id for k in keys if k.option_id}
                right = [o.text for o in options if o.id in right_ids]
                wrong = [o.text for o in options if o.id not in right_ids]
                if {t.strip().upper() for t in right} & JUDGEMENT_OPTIONS:
                    if {t.strip().upper() for t in right} & {"NOT GIVEN"}:
                        answers = ["NOT GIVEN"]
                    right, wrong = [], []
                found = find_evidence(
                    doc,
                    qtype=group.type,
                    prompt=question.prompt,
                    answers=answers,
                    explanation=question.explanation,
                    option_texts=right,
                    other_options=wrong,
                )
                results.append((question, found))
    return results
