"""Rule-based spelling variants of dictionary terms, and the near-miss (typo) scan.

Variants: transliterations both ways (GOST 7.79-B without diacritics and the
passport/ICAO style), hyphen/space/no-space spellings, initials of multi-word
names (`ДЦК`) and person-name forms (`И. Петров`, `Петров И.И.`).
Near misses: words of 5+ letters within 1 (5–7 letters) or 2 (8+) edits of a
known form; always shown unticked.
"""

from __future__ import annotations

import re

from .. import morph
from .candidate import Candidate, sentence_around
from .dictionary import Dictionary, Entry

GOST = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                ["a", "b", "v", "g", "d", "e", "yo", "zh", "z", "i", "j", "k", "l", "m", "n", "o",
                 "p", "r", "s", "t", "u", "f", "x", "c", "ch", "sh", "shh", "", "y", "", "e", "yu",
                 "ya"]))
PASSPORT = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "i", "k", "l", "m", "n", "o",
                     "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "ie", "y", "", "e",
                     "iu", "ia"]))
PRACTICAL = dict(PASSPORT, **{"й": "y", "ю": "yu", "я": "ya", "х": "kh", "ъ": ""})
LAT2CYR = [("shch", "щ"), ("sch", "щ"), ("zh", "ж"), ("kh", "х"), ("ch", "ч"), ("sh", "ш"),
           ("ts", "ц"), ("yu", "ю"), ("ya", "я"), ("yo", "ё"), ("ye", "е"), ("iu", "ю"),
           ("ia", "я"), ("a", "а"), ("b", "б"), ("c", "к"), ("d", "д"), ("e", "е"), ("f", "ф"),
           ("g", "г"), ("h", "х"), ("i", "и"), ("j", "й"), ("k", "к"), ("l", "л"), ("m", "м"),
           ("n", "н"), ("o", "о"), ("p", "п"), ("q", "к"), ("r", "р"), ("s", "с"), ("t", "т"),
           ("u", "у"), ("v", "в"), ("w", "в"), ("x", "кс"), ("y", "й"), ("z", "з")]

# Ticked by default: these are, by construction, spellings of a dictionary term
# (person forms such as `Сидорова А.` or `Петров И.И.` share the person's code).
AUTO_TICK = ("translit", "initials", "person")


def _translit(s: str, table: dict) -> str:
    out = []
    for ch in s:
        low = ch.lower()
        if low in table:
            t = table[low]
            out.append(t.capitalize() if ch.isupper() and t else t)
        else:
            out.append(ch)
    return "".join(out)


def _to_cyrillic(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        for lat, cyr in LAT2CYR:
            chunk = s[i:i + len(lat)]
            if chunk.lower() == lat:
                out.append(cyr.upper() if chunk[0].isupper() and len(cyr) == 1 else
                           (cyr.capitalize() if chunk[0].isupper() else cyr))
                i += len(lat)
                break
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _words(term: str) -> list[str]:
    return [w for w in re.split(r"[\s\-]+", term) if w]


def variants_with_kind(entry: Entry) -> list[tuple[str, str]]:
    term = entry.term
    out: list[tuple[str, str]] = []

    def add(v, kind):
        v = " ".join(v.split())
        if v and morph.normalize(v) != morph.normalize(term) and len(v) >= 2:
            if all(morph.normalize(v) != morph.normalize(x) for x, _ in out):
                if all(morph.normalize(v) != morph.normalize(a) for a in entry.aliases):
                    out.append((v, kind))

    for spelling in (term,) + tuple(entry.aliases):
        if morph.has_cyrillic(spelling):
            for table in (GOST, PASSPORT, PRACTICAL):
                add(_translit(spelling, table), "translit")
        elif morph.is_latin(spelling):
            add(_to_cyrillic(spelling), "translit")
    words = _words(term)
    if len(words) >= 2:
        if "-" in term:
            add(term.replace("-", " "), "spacing")
            add(term.replace("-", ""), "spacing")
        if " " in term and entry.category != "PER":
            add(term.replace(" ", "-"), "spacing")
            add(term.replace(" ", ""), "spacing")
        letters = [w[0] for w in words if w[0].isalpha()]
        if len(letters) >= 2 and entry.category != "PER":
            add("".join(letters).upper(), "initials")
    if entry.category == "PER" and 2 <= len(words) <= 3:
        if len(words) == 2:
            first, last = words
            add(f"{first[0]}. {last}", "person")
            add(f"{first[0]}.{last}", "person")
            add(f"{last} {first[0]}.", "person")
            add(f"{last} {first}", "person")
        else:
            first, middle, last = words
            add(f"{first[0]}. {middle[0]}. {last}", "person")
            add(f"{first[0]}.{middle[0]}. {last}", "person")
            add(f"{last} {first[0]}.{middle[0]}.", "person")
            add(f"{last} {first[0]}. {middle[0]}.", "person")
            add(f"{first} {last}", "person")
            add(f"{last} {first} {middle}", "person")
    return out


def variants_for(entry: Entry) -> list[str]:
    return [v for v, _ in variants_with_kind(entry)]


def find_variants(segments, dictionary: Dictionary, dict_keys: set) -> list[Candidate]:
    """Variants of dictionary terms that actually occur in the document."""
    from .matcher import Matcher
    entries, info = [], {}
    for e in dictionary.entries:
        for v, kind in variants_with_kind(e):
            if morph.normalize(v) in dict_keys:
                continue
            ve = Entry(term=v, category=e.category, source="variant")
            entries.append(ve)
            info[id(ve)] = (kind, e.term)
    if not entries:
        return []
    m = Matcher(Dictionary(entries=entries), entries)
    found: dict[str, Candidate] = {}
    for loc, text in segments:
        for hit in m.find(text):
            kind, parent = info[id(hit.entry)]
            c = found.get(hit.entry.term)
            if c is None:
                found[hit.entry.term] = Candidate.make(
                    hit.entry.term, hit.entry.category, "variant",
                    example=sentence_around(text, hit.start, hit.end),
                    selected=kind in AUTO_TICK, kind=kind, parent=parent, count=1)
            else:
                c.count += 1
    return list(found.values())


# --------------------------------------------------------------------------- #
# Near misses
# --------------------------------------------------------------------------- #

def levenshtein(a: str, b: str, limit: int = 2) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            best = min(best, cur[j])
        if best > limit:
            return limit + 1
        prev = cur
    return prev[-1]


def _deletes(word: str, depth: int) -> set[str]:
    out = {word}
    frontier = {word}
    for _ in range(depth):
        nxt = set()
        for w in frontier:
            for i in range(len(w)):
                nxt.add(w[:i] + w[i + 1:])
        out |= nxt
        frontier = nxt
    return out


_WORD = re.compile(r"[^\W\d_]{5,}")


def near_misses(segments, dictionary: Dictionary, dict_keys: set,
                protect_re=None) -> list[Candidate]:
    """Words 1–2 edits away from a known single-word form (never auto-selected)."""
    index: dict[str, set[tuple[str, str]]] = {}
    for e in dictionary.entries:
        for spelling in (e.term,) + tuple(e.aliases):
            if " " in spelling.strip():
                continue
            for _, form in morph.match_forms(spelling, e.category):
                f = morph.normalize(form)
                if len(f) < 5:
                    continue
                depth = 1 if len(f) <= 7 else 2
                for d in _deletes(f, depth):
                    index.setdefault(d, set()).add((f, e.term))
    if not index:
        return []
    cats = {e.term: e.category for e in dictionary.entries}
    found: dict[str, Candidate] = {}
    checked: dict[str, tuple[str, str] | None] = {}
    for loc, text in segments:
        norm = morph.normalize(text)
        protected = [(m.start(), m.end()) for m in protect_re.finditer(norm)] if protect_re else []
        for m in _WORD.finditer(norm):
            w = m.group(0)
            if w in dict_keys or any(a <= m.start() < b for a, b in protected):
                continue
            if w not in checked:
                depth = 1 if len(w) <= 7 else 2
                hit = None
                for d in _deletes(w, depth):
                    for form, term in index.get(d, ()):
                        if form == w:
                            continue
                        limit = 1 if len(form) <= 7 else 2
                        if levenshtein(w, form, limit) <= limit:
                            hit = (form, term)
                            break
                    if hit:
                        break
                checked[w] = hit
            hit = checked[w]
            if not hit:
                continue
            surface = text[m.start():m.end()]
            c = found.get(morph.normalize(surface))
            if c is None:
                found[morph.normalize(surface)] = Candidate.make(
                    surface, cats.get(hit[1], "TERM"), "variant",
                    example=sentence_around(text, m.start(), m.end()),
                    selected=False, kind="near-miss", parent=hit[1], count=1)
            else:
                c.count += 1
    return list(found.values())
