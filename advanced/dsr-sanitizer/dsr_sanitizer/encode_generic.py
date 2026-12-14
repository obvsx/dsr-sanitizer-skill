"""Generic mode (one-way): `у Ромашки` → `у банка`, the generic word declined to the
matched form's case and number. Nothing is written to the vault."""

from __future__ import annotations

import re
from collections import Counter

from . import morph
from .find.generic import GENERIC_EN, GENERIC_RU
from .find.matcher import Matcher

_LAT = re.compile(r"[A-Za-z]")
_CYR = re.compile(r"[А-Яа-яЁё]")
_SENTENCE_START = re.compile(r"(?:^|[.!?…]\s*|\n\s*)[\"«“„(\[\s]*$")


def is_english(segment: str) -> bool:
    """More Latin than Cyrillic letters."""
    return len(_LAT.findall(segment)) > len(_CYR.findall(segment))


def _english_plural(word: str) -> str:
    if word.endswith("y") and word[-2:-1] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def generic_word(entry, english: bool) -> str:
    if entry.generic and (not english or not morph.has_cyrillic(entry.generic)):
        return entry.generic
    return (GENERIC_EN if english else GENERIC_RU).get(entry.category, "term" if english else "термин")


def encode_generic(text: str, matcher: Matcher, counts: Counter,
                   agreement: list, location: str) -> str:
    """Replace matches with generic words. Places where the generic word's gender
    differs from the term's are added to `agreement` as (location, offset)."""
    if not text:
        return text
    matches = matcher.find(text)
    if not matches:
        return text
    english = is_english(text)
    out, pos = [], 0
    for m in matches:
        word = generic_word(m.entry, english)
        tag = m.tag if m.tag != "inv" else "nom"
        if english or not morph.has_cyrillic(word):
            form = _english_plural(word) if tag.endswith(".pl") else word
        else:
            form = morph.inflect(word, tag)
            if form is None:
                form = word
                agreement.append((location, m.start))
            elif not tag.endswith(".pl"):
                g_term = morph.gender_of(m.entry.term)
                g_word = morph.gender_of(word)
                if g_term and g_word and g_term != g_word:
                    agreement.append((location, m.start))
        letters = [c for c in m.surface if c.isalpha()]
        term_caps = all(c.isupper() for c in m.entry.term if c.isalpha())
        if len(letters) > 1 and all(c.isupper() for c in letters) and not english and not term_caps:
            form = form.upper()
        elif _SENTENCE_START.search(text[:m.start]):
            form = form[:1].upper() + form[1:]
        out.append(text[pos:m.start])
        out.append(form)
        pos = m.end
        counts[m.entry.category] += 1
    out.append(text[pos:])
    return "".join(out)
