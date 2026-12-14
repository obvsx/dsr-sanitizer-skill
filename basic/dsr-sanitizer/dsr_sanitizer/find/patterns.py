"""Pattern detection (any language): org units, legal entities, job titles, emails, phones.

An org-unit candidate needs a name part: a quoted name, capitalised words, or
(for a capitalised or strongly organisational unit noun) a genitive complement.
"Управление рисками — важная функция" proposes nothing.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .. import morph
from .candidate import Candidate, sentence_around

UNIT_NOUNS = ("департамент", "управление", "дирекция", "блок", "отдел", "служба", "трайб",
              "команда", "кластер", "дивизион", "сквад", "центр компетенций")
# Unit nouns that are organisational even in lower case before a genitive complement.
STRONG_UNITS = ("департамент", "дирекция", "трайб", "кластер", "дивизион", "сквад",
                "центр компетенций")
ROLE_NOUNS = ("директор", "руководитель", "начальник", "заместитель", "глава", "председатель",
              "президент", "вице-президент", "управляющий")
ROLE_ADJ = ("генеральный", "исполнительный", "финансовый", "коммерческий", "технический",
            "операционный", "главный", "старший", "ведущий", "первый")
ROLE_ACRONYMS = ("CEO", "CPO", "CTO", "CFO", "COO", "CIO", "CMO", "CDO", "CHRO", "CRO", "CISO")
LEGAL = ("ООО", "АО", "ПАО", "ЗАО", "НАО", "ОАО", "ДЗО", "ИП", "АНО", "ГК", "OOO", "LLC", "JSC")
STOP = {"и", "в", "во", "на", "с", "со", "за", "по", "к", "о", "об", "у", "от", "до", "из",
        "для", "что", "который", "которая", "которое", "которые", "это", "а", "но", "или", "не"}

EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+(?![\w-])")
PHONE = re.compile(
    r"(?<![\w+])(?:\+7|8)[\s -]*\(?\d{3}\)?[\s -]*\d{3}[\s -]*\d{2}[\s -]*\d{2}(?!\d)"
    r"|(?<![\w+])\+(?!7)\d{1,3}[\s -]?\(?\d{1,4}\)?(?:[\s -]?\d){5,12}(?!\d)")
_QUOTED = re.compile(r"^[ \t ]+([«\"“„])([^«»\"“”„\n]{1,80})([»\"”“])")
_CAPS = re.compile(r"^((?:[ \t ]+[A-ZА-ЯЁ][\w-]*){1,6})")
_WORD = re.compile(r"^[ \t ]+([\w-]+)")


@lru_cache(maxsize=None)
def _noun_forms(nouns: tuple) -> dict[str, str]:
    """normalized form → nominative, for every case form of the nouns."""
    out = {}
    for noun in nouns:
        for _, form in morph.match_forms(noun, "UNIT"):
            out[morph.normalize(form)] = noun
        out[morph.normalize(noun)] = noun
    return out


@lru_cache(maxsize=None)
def _forms_regex(nouns: tuple) -> re.Pattern:
    forms = sorted(_noun_forms(nouns), key=len, reverse=True)
    body = "|".join(re.escape(f).replace(r"\ ", r"\s+") for f in forms)
    return re.compile(r"(?<![\w-])(" + body + r")(?![\w-])", re.IGNORECASE)


def _reset():
    _noun_forms.cache_clear()
    _forms_regex.cache_clear()


from .. import addons as _addons  # noqa: E402

_addons.on_reset(_reset)


_GEN_ENDINGS = ("ого", "его", "ых", "их", "ой", "ей", "ов", "ев", "ий", "ии", "ия", "ья",
                "а", "я", "ы", "и")


def _is_genitive(word: str) -> bool:
    w = word.lower()
    if len(w) < 3 or w in STOP or not morph.has_cyrillic(w):
        return False
    from .. import addons
    pm = addons.get("pymorphy3")
    if pm is not None:
        from ..morph_pymorphy import _morph
        return any(p.tag.case in ("gent", "gen2") and p.tag.POS in ("NOUN", "ADJF", "PRTF", "NUMR")
                   for p in _morph().parse(w))
    return w.endswith(_GEN_ENDINGS) and not w.endswith(("ами", "ями", "ает", "ает", "ется", "ила"))


def _is_unit_noun(word: str) -> bool:
    w = morph.normalize(word).lower()
    return any(k.lower() == w for k in _noun_forms(UNIT_NOUNS))


_DAT_ADJ = ("ому", "ему", "ым", "им", "ой", "ей")


def _po_phrase(words: list[str]) -> list[str]:
    """Words of a "по …" phrase: dative adjectives, one noun, then lowercase genitives."""
    out, noun_seen = [], False
    for w in words:
        lw = w.lower()
        if lw in STOP:
            break
        if not noun_seen:
            out.append(w)
            if not lw.endswith(_DAT_ADJ) or len(out) > 2:
                noun_seen = True
            continue
        if w[:1].isupper() or not _is_genitive(w):
            break
        out.append(w)
    return out


def _complement(text: str, end: int, strong: bool) -> tuple[str, int] | None:
    """The name part after a unit noun: (text as written, end offset)."""
    rest = text[end:end + 300]
    m = _QUOTED.match(rest)
    if m:
        return rest[:m.end()].strip(), end + m.end()
    m = _CAPS.match(rest)
    if m:
        return m.group(1).strip(), end + m.end()
    if not strong:
        return None
    words, pos = [], 0
    while len(words) < 6:
        m = _WORD.match(rest[pos:])
        if not m:
            break
        w = m.group(1)
        if w.lower() == "и" and words:
            nxt = _WORD.match(rest[pos + m.end():])
            if nxt and _is_genitive(nxt.group(1)) and not _is_unit_noun(nxt.group(1)):
                words.append(w)
                pos += m.end()
                continue
            break
        if not _is_genitive(w):
            break
        words.append(w)
        pos += m.end()
    if not words:
        return None
    return rest[:pos].strip(), end + pos


# Generic words: never hidden on their own ("генеральный директор", "департамент",
# "команда"); in "команда Юнита Развлечений" only "Юнита Развлечений" is a name.
GENERIC_NOUNS = tuple(n for n in UNIT_NOUNS if " " not in n) + ROLE_NOUNS + (
    "банк", "компания", "группа", "холдинг", "фирма", "организация", "подразделение", "филиал",
    "проект", "юрлицо", "сотрудник", "менеджер", "специалист", "аналитик", "партнёр", "клиент")
_QUOTE_CHARS = "«»\"“”„'"


def _is_generic_word(word: str) -> bool:
    w = morph.normalize(word.strip(_QUOTE_CHARS + ",.;:()")).lower()
    if not w:
        return False
    if w in _noun_forms(GENERIC_NOUNS) or w.upper() in LEGAL or word.strip() in ROLE_ACRONYMS:
        return True
    return False


def _is_role_adj(word: str) -> bool:
    w = morph.normalize(word).lower()
    return any(w.startswith(a[:-2]) and len(w) <= len(a) + 1 for a in ROLE_ADJ)


def split_generic(text: str) -> tuple[str, str]:
    """(leading generic words, the rest): `команда Юнита Развлечений` →
    (`команда`, `Юнита Развлечений`); `генеральный директор` → (`генеральный директор`, ``);
    `Первый канал` → (``, `Первый канал`). Role adjectives count only before a generic noun.
    A rest that starts with a lower-case word or a preposition (`по маркетингу`,
    `маркетинга`) is no name: the whole text is generic."""
    words = text.split()
    i = 0
    while i < len(words):
        j = i
        while j < len(words) and _is_role_adj(words[j]):
            j += 1
        if j < len(words) and _is_generic_word(words[j]):
            i = j + 1
            continue
        break
    if i == 0:
        return "", text.strip()
    head, rest = " ".join(words[:i]), " ".join(words[i:])
    first = rest.lstrip(_QUOTE_CHARS)[:1]
    if not rest or (not rest[:1] in _QUOTE_CHARS and not first.isupper() and not first.isdigit()):
        return text.strip(), ""
    return head, rest


def is_generic(text: str) -> bool:
    """Only generic words, no name: `генеральный директор`, `департамент маркетинга`, `CEO`."""
    head, rest = split_generic(text)
    return bool(head) and not rest


def _name_lemma(surface: str) -> str:
    """`Юнита Развлечений` → `Юнит Развлечений` when the morphology can tell (the first
    noun to the nominative) and the result still matches the surface; else the surface."""
    from .detect import _lemma
    try:
        lemma = _lemma(surface)
    except Exception:
        return surface
    if lemma == surface:
        return surface
    ns = " ".join(morph.normalize(surface).split())
    forms = {" ".join(morph.normalize(f).split()) for _, f in morph.match_forms(lemma, "UNIT")}
    return lemma if ns in forms else surface


def brand_first(name: str, category: str) -> str:
    """BRAND wins over ORG for a well-known brand (`Amazon` from `Amazon Ltd.`, `Яндекс`
    from `ООО «Яндекс»`). The script doesn't matter: an unknown Latin name stays ORG."""
    if category != "ORG":
        return category
    from ..scan import is_well_known
    core = name.strip("«»\"“”„' ")
    if core and is_well_known(core):
        return "BRAND"
    return category


def _nominative(found: str, nouns: tuple) -> str:
    nom = _noun_forms(nouns).get(" ".join(morph.normalize(found).split()), found)
    return morph.copy_casing(found, nom) if found[:1].isupper() else nom


def find_units(text: str):
    """(start, end, name) for the name part of org-unit phrases: `команда Юнита
    Развлечений` → `Юнит Развлечений`, `отдел «Альфа»` → `Альфа`. The unit noun is a
    generic word and stays in the text; a unit with no name (`департамент
    маркетинга`, `Управление рисков`) gives nothing."""
    out = []
    for m in _forms_regex(UNIT_NOUNS).finditer(text):
        rest = text[m.end():m.end() + 300]
        q = _QUOTED.match(rest)
        if q:
            name = q.group(2).strip()
            start = m.end() + q.start(2)
            end = m.end() + q.end(2)
        else:
            c = _CAPS.match(rest)
            if not c:
                continue
            raw = c.group(1)
            start = m.end() + (len(raw) - len(raw.lstrip()))
            end = m.end() + c.end()
            name = _name_lemma(" ".join(raw.split()))
        if name and not is_generic(name):
            out.append((start, end, name))
    return out


def find_patterns(text: str, location: str = "") -> list[Candidate]:
    if not text:
        return []
    found: list[tuple[int, int, str, str]] = []  # start, end, original, category

    # Job titles ("генеральный директор", "директор по маркетингу", "CFO") are generic
    # words and are not proposed; a unit they belong to gives its name part below.
    for m in re.finditer(r"(?<![\w-])[Hh]ead of ([A-Z][\w&-]*(?:[ \t][A-Z][\w&-]*){0,3})", text):
        found.append((m.start(1), m.end(1), m.group(1), "UNIT"))

    for u in find_units(text):
        found.append((u[0], u[1], u[2], "UNIT"))

    # Legal entities: the quoted name becomes the candidate (one code per company).
    legal = re.compile(r"(?<![\w-])(?:" + "|".join(LEGAL) + r")[ \t ]*([«\"“„])([^«»\"“”„\n]{1,80})([»\"”“])")
    for m in legal.finditer(text):
        name = m.group(2).strip()
        if name:
            found.append((m.start(2), m.end(2), name, brand_first(name, "ORG")))

    for m in EMAIL.finditer(text):
        found.append((m.start(), m.end(), m.group(0), "PER"))
    for m in PHONE.finditer(text):
        found.append((m.start(), m.end(), m.group(0).strip(), "PER"))

    out = []
    for start, end, original, cat in found:
        original = " ".join(original.split())
        out.append(Candidate.make(original, cat, "pattern",
                                  example=sentence_around(text, start, end)))
    return out
