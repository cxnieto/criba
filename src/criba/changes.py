"""What changed between two texts, sentence by sentence, with the facts that matter pointed out. The idea comes from contract-diff."""

import re
from collections import Counter
from difflib import SequenceMatcher

MONTHS = "enero|febrero|marzo|abril|mayo|junio|julio|agosto|sep?tiembre|octubre|noviembre|diciembre|january|february|march|april|may|june|july|august|september|october|november|december"
FACTS = {
    "money": r"(?:B/\.?|US\$|USD|[$€£])\s?\d[\d.,]*\d|\d[\d.,]*\s?(?:dólares|balboas|euros|dollars|USD)\b",
    "percent": r"\d+(?:[.,]\d+)?\s?%",
    "date": rf"\b\d{{1,2}}\s(?:de\s)?(?:{MONTHS})(?:\s(?:de(?:l)?\s)?\d{{4}})?|\b(?:{MONTHS})\s\d{{1,2}}(?:,?\s\d{{4}})?|\b\d{{1,4}}[/-]\d{{1,2}}[/-]\d{{1,4}}\b",
    "term": r"\b\d+\)?\s(?:días?|semanas?|mes(?:es)?|años?|horas?|days?|weeks?|months?|years?|hours?)\b",
}
MOST = 400


def _facts(text: str) -> dict[str, Counter]:
    return {name: Counter(" ".join(x.lower().split()) for x in re.findall(pattern, text, re.I)) for name, pattern in FACTS.items()}


def _parts(a: str, b: str) -> list[list]:
    """The words of both, each with 0 if they are in the two, 1 if only in the first and 2 if only in the second."""
    x, y = a.split(), b.split()
    out: list[list] = []
    for what, i, j, k, m in SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
        if what == "equal":
            out.append([0, " ".join(x[i:j])])
            continue
        if j > i:
            out.append([1, " ".join(x[i:j])])
        if m > k:
            out.append([2, " ".join(y[k:m])])
    return out


def between(a: list[str], b: list[str], together: bool) -> dict:
    """`together` says that the lines cannot be trusted, as in a PDF, so both are cut in sentences first."""
    if together:
        a, b = ([p for p in re.split(r"(?<=[.!?:;])\s+", " ".join(t)) if p] for t in (a, b))
    plain = [[" ".join(re.findall(r"\w+", p.lower())) for p in some] for some in (a, b)]
    only = [[p for p, k in zip(some, mine, strict=True) if k and k not in other][:MOST] for some, mine, other in ((a, plain[0], set(plain[1])), (b, plain[1], set(plain[0])))]
    changed, left = [], list(only[1])
    words = {p: set(p.lower().split()) for some in only for p in some}
    first = []
    for p in only[0]:
        near = sorted(left, key=lambda q: -len(words[p] & words[q]) / max(1, len(words[p] | words[q])))[:3]
        best = max(near, key=lambda q: SequenceMatcher(None, p.split(), q.split(), autojunk=False).ratio(), default=None)
        if best is None or SequenceMatcher(None, p.split(), best.split(), autojunk=False).ratio() < 0.5:
            first.append(p)
            continue
        left.remove(best)
        x, y = _facts(p), _facts(best)
        changed.append({"parts": _parts(p, best), "facts": [n for n in FACTS if x[n] != y[n]]})
    changed.sort(key=lambda c: -len(c["facts"]))
    return {"changed": changed, "only": [first, left]}
