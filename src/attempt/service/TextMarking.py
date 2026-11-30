"""Marking written answers (short answers and essays) against the lecturer's
model answers and key words. Pure functions, no database.

    keywords = parse_keywords("bundling* | bundle\\ndata\\nmethods* | functions\\nhiding* | information hiding")
    m = mark("short_answer", "putting data and methods in one object and hiding the details", Decimal(4),
             ["Bundling data and the methods that act on it, hiding the details."], keywords)
    m.suggested, m.sure, m.found, m.missing

Text is compared after lower-casing and removing accents and punctuation; a
word matches with a small spelling slip (one letter in words of 5+ letters,
two in words of 9+), and a key word matches any of its other ways to say it.

  similarity  best match against the model answers (0–1): the share of
              meaningful words the answer and the model answer have in common
  keywords    weight of the key words found ÷ total weight (0–1)

  short answer  marks × (0.4 × similarity + 0.6 × keywords), or the one that
                is given; an important key word missing caps it at half marks
  essay         marks × keywords (key points), or the similarity without
                key points; always confirmed by a lecturer

A short answer's mark is "unsure" (left for a lecturer, with the suggestion)
when it is close to the pass line (40–60 %), when similarity and key words
disagree by half or more, or when only a similarity between 0.15 and 0.85
was available.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

WEIGHT_MAX = 100

STOP_WORDS = frozenset("""
a an the and or but of to in on at by for with from into as is are was were be been being it its this that these those
there their they them he she his her we our you your i me my not no so than then which who whom what when where how do does
did can could will would should may might must has have had also very just only some any all each one
le la les un une des du de d l et ou mais au aux a en dans sur par pour avec sans sous est sont etait ete etre ce cet cette
ces se sa son ses leur leurs il elle ils elles on nous vous je tu y qui que quoi dont ou ne pas plus tres aussi comme
""".split())


class MarkingError(ValueError):
    """A key word line that cannot be read (shown to the lecturer)."""


# ------------------------------------------------------------------ text
def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def words(text: str) -> list[str]:
    return normalize(text).split()


def _edits(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, stopping early once it passes limit."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def close(a: str, b: str) -> bool:
    """Same word, allowing a plural and a small spelling slip."""
    if a == b or a.rstrip("s") == b.rstrip("s"):
        return True
    if a.isdigit() or b.isdigit():
        return False
    shortest = min(len(a), len(b))
    limit = 2 if shortest >= 9 else 1 if shortest >= 5 else 0
    return limit > 0 and _edits(a, b, limit) <= limit


def contains(answer: list[str], phrase: str) -> bool:
    """The answer's words contain the phrase's words, in order and next to each other."""
    want = words(phrase)
    if not want:
        return False
    for start in range(len(answer) - len(want) + 1):
        if all(close(answer[start + k], w) for k, w in enumerate(want)):
            return True
    return False


def _meaningful(text: str) -> list[str]:
    return [w for w in words(text) if w not in STOP_WORDS]


def similarity(answer: str, model: str) -> float:
    """Share of meaningful words in common (Dice coefficient, spelling slips allowed)."""
    a, m = _meaningful(answer), _meaningful(model)
    if not a or not m:
        return 0.0
    found_a = sum(any(close(x, y) for y in m) for x in a)
    found_m = sum(any(close(y, x) for x in a) for y in m)
    return (found_a + found_m) / (len(a) + len(m))


# ------------------------------------------------------------- key words
def parse_keywords(text: str) -> list[dict]:
    """One key word (or key point) per line:  label* | other ways to say it, comma separated | weight

    A star after the label marks it important. The weight is 1 unless given
    (for essays: the marks the key point is worth)."""
    out = []
    for n, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) > 3:
            raise MarkingError(f"Key word line {n}: at most 3 parts, word | other ways to say it | weight")
        label = parts[0]
        important = label.endswith("*")
        label = label.rstrip("*").strip()
        if not label:
            raise MarkingError(f"Key word line {n} has no word before the |")
        alts = [w.strip() for w in parts[1].split(",") if w.strip()] if len(parts) > 1 else []
        weight = 1.0
        if len(parts) > 2 and parts[2]:
            try:
                weight = float(parts[2].replace(",", "."))
            except ValueError:
                raise MarkingError(f"Key word line {n}: the weight {parts[2]!r} is not a number") from None
            if not 0 < weight <= WEIGHT_MAX:
                raise MarkingError(f"Key word line {n}: the weight must be between 0 and {WEIGHT_MAX}")
        if not words(label) and not any(words(a) for a in alts):
            raise MarkingError(f"Key word line {n} has no letters or digits to look for")
        out.append({"label": label[:120], "words": [a[:120] for a in alts], "weight": weight, "important": important})
    return out


def keywords_text(keywords: list) -> str:
    """The key words back as the lines parse_keywords reads."""
    lines = []
    for k in keywords or []:
        k = k if isinstance(k, dict) else k.model_dump()
        line = k["label"] + ("*" if k.get("important") else "")
        if k.get("words") or k.get("weight", 1) != 1:
            line += " | " + ", ".join(k.get("words") or [])
        if k.get("weight", 1) != 1:
            line += f" | {k['weight']:g}"
        lines.append(line)
    return "\n".join(lines)


def parse_model_answers(text: str) -> list[str]:
    """Model answers separated by an empty line."""
    blocks = re.split(r"\n\s*\n", (text or "").replace("\r\n", "\n"))
    return [b.strip() for b in blocks if b.strip()]


# ---------------------------------------------------------------- marking
@dataclass
class Marking:
    kind: str
    fraction: float                          # 0–1 of the marks
    suggested: Decimal
    sure: bool                               # short answers only; essays are always checked
    similarity: float | None = None
    keywords: float | None = None
    found: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    missing_important: list[str] = field(default_factory=list)
    word_count: int = 0


def mark(kind: str, answer: str, points: Decimal, model_answers: list[str], keywords: list) -> Marking | None:
    """The suggested mark for a written answer, or None when the question has no
    model answer and no key words (a lecturer marks it, as before)."""
    models = [m for m in model_answers or [] if m.strip()]
    keys = [k if isinstance(k, dict) else k.model_dump() for k in keywords or []]
    if not models and not keys:
        return None
    answer_words = words(answer)
    result = Marking(kind=kind, fraction=0.0, suggested=Decimal("0.00"), sure=False, word_count=len(answer_words))

    if models:
        result.similarity = max(similarity(answer, m) for m in models)
    if keys:
        total = found_weight = 0.0
        for k in keys:
            total += k["weight"]
            if any(contains(answer_words, p) for p in [k["label"], *k.get("words", [])]):
                found_weight += k["weight"]
                result.found.append(k["label"])
            else:
                result.missing.append(k["label"])
                if k.get("important"):
                    result.missing_important.append(k["label"])
        result.keywords = found_weight / total if total else 0.0

    sim, kw = result.similarity, result.keywords
    if kind == "essay":
        result.fraction = kw if kw is not None else sim
    elif sim is not None and kw is not None:
        result.fraction = 0.4 * sim + 0.6 * kw
    else:
        result.fraction = kw if kw is not None else sim
    if kind != "essay" and result.missing_important:
        result.fraction = min(result.fraction, 0.5)
    result.fraction = max(0.0, min(1.0, result.fraction))
    result.suggested = (Decimal(points) * Decimal(str(round(result.fraction, 4)))).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP)

    if kind != "essay" and answer_words:
        unsure = 0.4 <= result.fraction < 0.6
        if sim is not None and kw is not None and abs(sim - kw) >= 0.5:
            unsure = True
        if kw is None and 0.15 <= sim < 0.85:
            unsure = True
        result.sure = not unsure
    return result
