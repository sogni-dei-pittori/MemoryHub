"""Duplicate detection for agent writes.

Chinese has no word boundaries, so character n-gram overlap is used instead of
token overlap. Text is NFKC-normalized and stripped of punctuation/whitespace
first, so formatting-only differences cannot hide a duplicate.

Score = at least the body similarity, boosted by title similarity:
    score = 0.7 * jaccard(body 3-grams) + 0.3 * dice(title 2-grams)
    score = max(score, body_jaccard)          # same body dominates, title is a hint
    score = max(score, 0.9)  if titles are identical and non-trivial
    score = max(score, 0.9)  if one body essentially contains the other

The containment rule matters because agents tend to extend an existing note with
one more sentence: Jaccard punishes the length gap, containment does not.
"""
from __future__ import annotations

import re
import unicodedata

# Bound the comparison cost for very long notes
MAX_COMPARE_CHARS = 20_000
# Containment is only trusted when there is enough text to be meaningful
MIN_CONTAINMENT_GRAMS = 10
NEAR_DUPLICATE_SCORE = 0.9

_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)


def normalize(text: str) -> str:
    """Case-fold, NFKC-fold and drop punctuation/whitespace."""
    folded = unicodedata.normalize("NFKC", text or "").lower()
    return _NON_WORD.sub("", folded)[:MAX_COMPARE_CHARS]


def ngrams(text: str, n: int) -> set[str]:
    if not text:
        return set()
    if len(text) <= n:
        return {text}
    return {text[i:i + n] for i in range(len(text) - n + 1)}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def dice(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


def similarity(title_a: str, body_a: str, title_b: str, body_b: str) -> float:
    """Return a 0..1 duplicate rate between two notes."""
    ta, tb = normalize(title_a), normalize(title_b)
    ba, bb = normalize(body_a), normalize(body_b)

    grams_a, grams_b = ngrams(ba, 3), ngrams(bb, 3)
    body_score = jaccard(grams_a, grams_b)
    title_score = dice(ngrams(ta, 2), ngrams(tb, 2))

    score = 0.7 * body_score + 0.3 * title_score
    if body_score:
        score = max(score, body_score)
    if len(ta) >= 2 and ta == tb:
        score = max(score, NEAR_DUPLICATE_SCORE)

    # 一方基本被另一方覆盖：追加一句就重复入库的情况
    if grams_a and grams_b:
        smaller = min(len(grams_a), len(grams_b))
        if smaller >= MIN_CONTAINMENT_GRAMS:
            containment = len(grams_a & grams_b) / smaller
            if containment >= 0.9:
                score = max(score, NEAR_DUPLICATE_SCORE)

    return round(min(score, 1.0), 4)
