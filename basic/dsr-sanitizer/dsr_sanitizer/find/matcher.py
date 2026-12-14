"""Case-aware whole-word matcher over the dictionary (and per-run entries).

Every form of every term and alias is a key. Matching runs on `normalize(text)`
(lower case, ё=е, one quote style; same length as the text), so offsets map
straight back to the original. Protect-list words are masked first.

Span choice: a candidate is taken at every word start (the longest key there),
then non-overlapping spans are chosen by length descending, then leftmost
(`select_spans`); a candidate that loses to a longer span may fall back to a
shorter key at its start. A term or alias of 2-3 letters written in capitals
(`ЛБ`, `RB`) matches only in capitals, unless a lower-case row has the same
letters. When one surface belongs to two entries, the entry whose term or
alias is that surface wins, then the longer term.
"""

from __future__ import annotations

import bisect
import heapq
import re
import unicodedata
from dataclasses import dataclass, field

from .. import morph
from .dictionary import Dictionary, Entry

_WS = re.compile(r"\s+")
_PREV = re.compile(r"(\w+)[^\w]*$")
_WORDISH = re.compile(r"\w")
# A term may touch a hyphen (`Лютик-Онлайн`, `-Лютик`, `Ромашки-то`) but never
# another letter, digit or underscore.
def _compound_cuts(text: str) -> set[int]:
    """Positions where a compound word splits: a lower-case letter followed by a capital
    (`Яндекс|Пэй`), or either side of an underscore between letters (`lyutik|_|bank`)."""
    cuts = set()
    for i in range(1, len(text)):
        a, b = text[i - 1], text[i]
        if a.isalpha() and b.isalpha() and a.islower() and b.isupper():
            cuts.add(i)
        elif b == "_" and a.isalpha() and i + 1 < len(text) and text[i + 1].isalpha():
            cuts.update((i, i + 1))
    return cuts


_B_BEFORE = r"(?<!\w)"
_B_AFTER = r"(?!\w)"
_SOFT_HYPHEN = "\u00ad"


def fold(text: str):
    """`text` with soft hyphens dropped and decomposed letters composed (NFC per
    character), plus the map back: `starts[i]`/`ends[i]` are the offsets in `text`
    of folded character `i`. Returns `(text, None)` when nothing changes."""
    if _SOFT_HYPHEN not in text and not any(unicodedata.combining(c) for c in text):
        return text, None
    out: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for i, ch in enumerate(text):
        if ch == _SOFT_HYPHEN:
            if ends:
                ends[-1] = i + 1
            continue
        if unicodedata.combining(ch) and out:
            composed = unicodedata.normalize("NFC", out[-1] + ch)
            if len(composed) == 1:
                out[-1] = composed
                ends[-1] = i + 1
                continue
        out.append(ch)
        starts.append(i)
        ends.append(i + 1)
    return "".join(out), (starts, ends)


@dataclass(frozen=True)
class Match:
    start: int
    end: int
    surface: str
    entry: Entry
    tag: str
    protected: bool = field(default=False, compare=False)


def _key(s: str) -> str:
    return _WS.sub(" ", morph.normalize(s).strip())


def _trie_regex(keys) -> str:
    trie: dict = {}
    for k in keys:
        node = trie
        for ch in k:
            tok = " " if ch == " " else ch
            node = node.setdefault(tok, {})
        node[""] = True

    def build(node) -> str:
        end = "" in node
        alts = []
        for tok in sorted(k for k in node if k != ""):
            piece = r"\s+" if tok == " " else re.escape(tok)
            alts.append(piece + build(node[tok]))
        if not alts:
            return ""
        if len(alts) == 1 and not end:
            return alts[0]
        body = "(?:" + "|".join(alts) + ")"
        return body + "?" if end else body

    return build(trie)


def select_spans(spans, shorter=None):
    """Non-overlapping spans from `(start, end, obj)` candidates: by length
    descending, then start ascending. Returned sorted by start.

    `shorter(start, limit, obj)`, when given, is asked for a shorter candidate
    `(start, end, obj)` with `end <= limit` when a span loses only to a chosen
    span that starts after it (its own start is still free)."""
    heap = [(-(e - s), s, n, e, obj) for n, (s, e, obj) in enumerate(spans)]
    heapq.heapify(heap)
    counter = len(heap)
    starts: list[int] = []
    chosen: list[tuple[int, int, object]] = []
    while heap:
        _, s, _, e, obj = heapq.heappop(heap)
        i = bisect.bisect_right(starts, s)
        covered = i > 0 and chosen[i - 1][1] > s
        next_start = chosen[i][0] if i < len(chosen) else None
        if not covered and (next_start is None or next_start >= e):
            starts.insert(i, s)
            chosen.insert(i, (s, e, obj))
            continue
        if covered or shorter is None:
            continue
        alt = shorter(s, next_start, obj)
        if alt is not None and alt[1] > alt[0]:
            counter += 1
            heapq.heappush(heap, (-(alt[1] - alt[0]), alt[0], counter, alt[1], alt[2]))
    return chosen


def _short_caps(spelling: str) -> bool:
    """2-3 letters, all capitals (`ЛБ`, `RB`, `МТС`)."""
    letters = [c for c in spelling if c.isalpha()]
    return 2 <= len(letters) <= 3 and all(c.isupper() for c in letters)


class Matcher:
    def __init__(self, dictionary: Dictionary, entries: list[Entry] | None = None):
        self.dictionary = dictionary
        self.entries: list[Entry] = list(entries if entries is not None else dictionary.entries)
        self.protect: list[str] = list(dictionary.protect)
        self.exact_only: list[Entry] = []
        # key → {entry index: [tags]}, plus which entries list the key as written.
        table: dict[str, dict[int, list[str]]] = {}
        listed: dict[str, set[int]] = {}
        caps_keys: set[str] = set()
        free_keys: set[str] = set()
        for idx, entry in enumerate(self.entries):
            spellings = [entry.term] + [a for a in entry.aliases if a]
            for sp in spellings:
                case_set = caps_keys if _short_caps(sp) else free_keys
                forms = morph.match_forms(sp, entry.category)
                if sp == entry.term and entry.forms:
                    forms = [(t, f) for t, f in forms if t not in entry.forms]
                    forms += list(entry.forms.items())
                if sp == entry.term and morph.has_cyrillic(sp) and \
                        {t for t, _ in forms} == {"inv"} and not entry.forms:
                    self.exact_only.append(entry)
                for tag, surface in forms:
                    k = _key(surface)
                    if not k:
                        continue
                    case_set.add(k)
                    tags = table.setdefault(k, {}).setdefault(idx, [])
                    if tag not in tags:
                        tags.append(tag)
                    if k == _key(sp):
                        listed.setdefault(k, set()).add(idx)
        self._choice: dict[str, tuple[Entry, list[str]]] = {}
        for k, per_entry in table.items():
            best = sorted(per_entry, key=lambda i: (i not in listed.get(k, set()),
                                                    -len(self.entries[i].term), i))[0]
            self._choice[k] = (self.entries[best], per_entry[best])
        # Short capital abbreviations match only in capitals, unless a lower-case
        # (or longer) spelling gives the same key.
        self._caps: set[str] = caps_keys - free_keys
        self._regex = None
        self._starts = None
        if self._choice:
            body = _trie_regex(self._choice)
            self._regex = re.compile(_B_BEFORE + body + _B_AFTER)
            # One candidate per word start, overlapping ones included.
            self._starts = re.compile(r"(?=" + _B_BEFORE + "(" + body + ")" + _B_AFTER + ")")
        self._protect_re = None
        self._protect_starts = None
        prot = sorted({_key(p) for p in self.protect if _key(p)}, key=len, reverse=True)
        if prot:
            prot_body = "(?:" + "|".join(re.escape(p).replace(r"\ ", r"\s+") for p in prot) + r")\w*"
            self._protect_re = re.compile(_B_BEFORE + prot_body)
            self._protect_starts = re.compile(r"(?=" + _B_BEFORE + "(" + prot_body + r"))")

    # ------------------------------------------------------------------ #

    def keys(self) -> set[str]:
        return set(self._choice)

    def entry_for_surface(self, surface: str) -> Entry | None:
        hit = self._choice.get(_key(surface))
        return hit[0] if hit else None

    def protected_spans(self, norm: str) -> list[tuple[int, int]]:
        """Every protect-list hit, from every word start (spans may overlap; all of
        them are masked, so a protect word is never cut by another one)."""
        if not self._protect_starts:
            return []
        return [(m.start(1), m.end(1)) for m in self._protect_starts.finditer(norm)]

    def _case_ok(self, key: str, text: str, start: int, end: int) -> bool:
        return key not in self._caps or text[start:end].isupper()

    def _longest_at(self, text: str, norm: str, start: int, limit: int):
        """The longest acceptable key starting at `start` and ending at or before
        `limit`, as `(start, end, key)`, or None."""
        while limit > start:
            m = self._regex.match(norm, start, limit)
            if m is None:
                return None
            end = m.end()
            if end <= start:
                return None
            if end == limit and end < len(norm) and _WORDISH.match(norm, end):
                # `limit` cut a word: the lookahead saw a false end of text.
                limit = end - 1
                continue
            k = _WS.sub(" ", norm[start:end])
            if k in self._choice and self._case_ok(k, text, start, end):
                return (start, end, k)
            limit = end - 1
        return None

    def find(self, text: str, include_protected: bool = False) -> list[Match]:
        """Sorted, non-overlapping matches: longest span first, then leftmost.
        With `include_protected`, hits inside protect-list words are returned too,
        marked `protected=True`.

        A term inside a compound is found too when the compound splits there: a case
        change (`ЯндексПэй`, `ПэйЯндекс`) or an underscore (`lyutik_bank`). When in
        doubt the umbrella name is hidden: `ЯндексПэй` → `(BRAND-…)Пэй`. A compound that
        is a dictionary term itself still matches whole (it is found first)."""
        out = self._find(text, include_protected)
        if not text or self._regex is None:
            return out
        cuts = _compound_cuts(text)
        if not cuts:
            return out
        split, pos = [], []
        for i, ch in enumerate(text):
            if i in cuts:
                split.append("\x01")
                pos.append(i)
            split.append(ch)
            pos.append(i)
        taken = [(m.start, m.end) for m in out]
        extra = []
        for m in self._find("".join(split), include_protected):
            a, b = pos[m.start], pos[m.end - 1] + 1
            if any(x < b and a < y for x, y in taken):
                continue
            taken.append((a, b))
            extra.append(Match(a, b, text[a:b], m.entry, m.tag, m.protected))
        return sorted(out + extra, key=lambda m: m.start) if extra else out

    def _find(self, text: str, include_protected: bool = False) -> list[Match]:
        if not text or self._regex is None:
            return []
        folded, back = fold(text)
        if back is not None:
            starts, ends = back
            out = []
            for m in self._find(folded, include_protected):
                a, b = starts[m.start], ends[m.end - 1]
                out.append(Match(a, b, text[a:b], m.entry, m.tag, m.protected))
            return out
        norm = morph.normalize(text)
        spans = self.protected_spans(norm)
        if spans and not include_protected:
            chars = list(norm)
            for a, b in spans:
                chars[a:b] = "\x00" * (b - a)
            norm = "".join(chars)
        cands = []
        for m in self._starts.finditer(norm):
            hit = self._longest_at(text, norm, m.start(1), m.end(1))
            if hit is not None:
                cands.append(hit)
        chosen = select_spans(cands, lambda s, limit, _k: self._longest_at(text, norm, s, limit))
        out = []
        for start, end, k in chosen:
            entry, tags = self._choice[k]
            surface = text[start:end]
            prev = _PREV.search(text[max(0, start - 40):start])
            prev_word = prev.group(1) if prev else None
            tag = morph.choose_tag(tags, surface, prev_word)
            protected = any(a < end and start < b for a, b in spans) if include_protected else False
            out.append(Match(start, end, surface, entry, tag, protected))
        return out
