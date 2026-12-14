"""A suggested replacement found in a document (dictionary hit or detection)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field

from ..morph import normalize

SOURCES = ("dictionary", "pattern", "ner", "variant", "llm")


def candidate_id(category: str, original: str) -> str:
    key = category + "|" + " ".join(normalize(original).split())
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


@dataclass
class Candidate:
    id: str
    original: str
    category: str
    count: int
    example: str
    source: str
    selected: bool
    code_preview: str | None = None
    kind: str = ""            # for variants: translit, spacing, initials, person, near-miss, llm
    parent: str | None = None  # the dictionary term this is a variant of
    common: bool = False       # one ordinary word (`Почта`, `Лимит`): not applied by default
    forms: int = 1             # distinct spellings found in the document (case forms)
    # A spreadsheet column (source "column"): every value is replaced. Local only.
    values: tuple = field(default=(), repr=False)

    @classmethod
    def make(cls, original: str, category: str, source: str, example: str = "",
             selected: bool = True, kind: str = "", parent: str | None = None,
             count: int = 1) -> "Candidate":
        return cls(id=candidate_id(category if not parent else "VAR:" + parent, original),
                   original=original, category=category, count=count, example=example,
                   source=source, selected=selected, kind=kind, parent=parent)

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("values", None)  # cell values never leave the machine
        return d


_SENT_END = re.compile(r"[.!?…\n]")


def sentence_around(text: str, start: int, end: int, limit: int = 160) -> str:
    """The sentence holding text[start:end], at most `limit` characters."""
    left = start
    while left > 0 and not _SENT_END.match(text[left - 1]) and start - left < limit:
        left -= 1
    right = end
    while right < len(text) and not _SENT_END.match(text[right]) and right - end < limit:
        right += 1
    if right < len(text) and text[right] in ".!?…":
        right += 1
    s = " ".join(text[left:right].split())
    if len(s) <= limit:
        return s
    # Cut around the hit.
    hit = " ".join(text[start:end].split())
    pos = s.find(hit)
    if pos < 0:
        return s[:limit - 1] + "…"
    half = max(0, (limit - len(hit)) // 2)
    a = max(0, pos - half)
    b = min(len(s), a + limit - 2)
    return ("…" if a > 0 else "") + s[a:b] + ("…" if b < len(s) else "")
