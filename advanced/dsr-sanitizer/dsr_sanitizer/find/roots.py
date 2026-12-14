"""Candidate table for building the dictionary from a few user-given roots.

`propose(segments, roots, dictionary)` reads the document segments (every part
sanitize touches) and returns three groups of rows:

- A: every token that contains a root (or a transliteration of it): case forms,
  derived words, compounds (`ЛютикПэй`, `lyutik_bank`, `@lyutik`), all caps;
  one row per lemma.
- B: phrases around root words: a legal form, `банк`/`компания`/`группа` or
  quotes in front (`ПАО «Лютик»`, `банк «Лютик»`), and Latin root words followed
  by a capitalised Latin word (`Lyutik Cloud` BRAND, `Lyutik Bank` ORG).
- C: other names that are not built on a root: quoted names, legal form + name,
  words with ®/™/©, CamelCase, runs of capitalised Latin words (`Lutik Cloud`), all-caps
  abbreviations of 2-5 letters, Russian full names (`Петров Иван Сергеевич`,
  `И. С. Петров`; a stdlib rule, lemma in the nominative when it can be worked
  out), natasha names when the add-on is installed.

Codes already in the text (`(ORG-K7F3M9QX:gen)`) are masked first and never
become candidates. Nothing is written to disk; ids are a short hash of group and
lemma, so `context()` can find a row again by re-reading the file.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from collections import Counter
from dataclasses import asdict, dataclass, field

from .. import morph
from .dictionary import CATEGORIES, Dictionary
from .patterns import LEGAL
from .variants import GOST, PASSPORT, PRACTICAL, _to_cyrillic

ROOT_MIN = 3
GROUPS = ("A", "B", "C")
MAX_FORMS = 10
EXAMPLE_MAX = 80
_EXAMPLE_SIDE = 35
_MAX_SPELLINGS = 64

# Software, file and office words that are never names worth hiding (lower case).
STOP_WORDS = frozenset("""
excel word powerpoint outlook teams skype zoom sharepoint onedrive office windows macos
ios android pdf doc docx xls xlsx xlsm ppt pptx csv txt rtf json xml html url www http https
email e-mail api sql id ui ux ai ml bi kpi okr roi sla nda faq fyi asap etc vs ok it hr pr
ceo cfo cto coo cio cmo cpo cdo chro cro ciso q1 q2 q3 q4 h1 h2 fy ytd mtd rub usd eur gbp
cny rur the this that these those and for with from our we you they he she its in on of to
an is are be by at as or not all new see note page table file date name version draft final
total report summary appendix slide chart figure yes no
january february march april may june july august september october november december
monday tuesday wednesday thursday friday saturday sunday
ооо оао пао зао нао ао ип гк ано дзо llc jsc ooo
рф ндс ндфл фио инн кпп огрн бик тз сми ввп ит пк по эцп
""".split())

_LEGAL_CANON = {morph.normalize(x): x for x in LEGAL}
_PREFIX_NOUNS = ("банк", "компания", "группа")

_CODE_RE = re.compile(
    r"\((?:[A-Z]+-[A-Z0-9]{8})[:.][^)]*\)"
    r"|(?<![A-Za-z0-9])[A-Z]+_[A-Z0-9]{8}_\w+"
    r"|(?<![A-Za-z0-9])(?:" + "|".join(CATEGORIES) + r")[-_][A-Z0-9]{8}(?![A-Za-z0-9])")
_TOKEN_RE = re.compile(r"[\w@-]+")
_QUOTED_RE = re.compile(r'"([^"\n]{1,60})"')
_LATIN_NEXT = re.compile(r"[ \t ]+([A-Z][A-Za-z]+)")
# A brand and the capitalised word right after it (`Яндекс Плюс`, `Яндекс.Плюс`).
_NEXT_WORD = re.compile(r"(?:[ \t\u00a0]+|\.)([A-ZА-ЯЁ][A-Za-zА-Яа-яЁё]+)(?![\w-])")
# Tails that go with any company: the brand alone is the term (backlog S-11).
COMMON_TAILS = frozenset("""ltd llc inc corp plc gmbh ag sa jsc group bank company holding capital
finance invest ru com рф ооо пао ао зао банк групп группа компания холдинг""".split())
_ORG_WORDS = {"bank", "group", "company", "holding", "capital", "inc", "llc", "ltd", "corp",
              "jsc", "plc", "gmbh", "ag", "sa", "finance", "invest"}

# Group C patterns (on the original text with codes masked; case matters).
_C_LEGAL = re.compile(r"(?<![\w-])(" + "|".join(map(re.escape, LEGAL)) +
                      r")[ \t ]+([A-ZА-ЯЁ][\w-]*(?:[ \t ]+[A-ZА-ЯЁ][\w-]*){0,2})")
_C_MARK = re.compile(r"(?<![\w-])([^\W\d_][\w-]*)[  ]?[®™©]")
_C_CAMEL = re.compile(r"(?<![\w-])([A-ZА-ЯЁ][a-zа-яё]+(?:[A-ZА-ЯЁ][a-zа-яё]*)+)(?![\w-])")
# Capitalised Latin words in a row are one name ("Lutik Cloud", "Lutik Cloud Pro"), up to 4.
_C_LATIN = re.compile(r"(?<![\w-])([A-Z][a-z][A-Za-z]*(?:[ \t\u00a0][A-Z][A-Za-z]*){0,3})(?![\w-])")
_C_CAPS = re.compile(r"(?<![\w-])([A-ZА-ЯЁ]{2,5})(?![\w-])")


# Russian full names (group C, both editions): Фамилия Имя Отчество, Имя Отчество
# Фамилия, Фамилия И. О., И. О. Фамилия; a patronymic in any case.
_P_WORD = r"[А-ЯЁ][а-яё]+(?:-[А-ЯЁ][а-яё]+)?"
_P_PATR = r"[А-ЯЁ][а-яё]*(?:(?:вич|ич)(?:а|у|ем|ом|е)?|(?:вн|ичн)(?:а|ы|е|у|ой|ою))"
_P_INIT = r"[А-ЯЁ]\.[ \t\u00a0]?[А-ЯЁ]\."
_P_SEP = r"[ \t\u00a0]+"
_P_END = r"(?![\w-])"
_PERSON_RES = (
    ("iof", re.compile(r"(?<![\w-])(" + _P_WORD + _P_SEP + _P_PATR + _P_SEP + _P_WORD + ")" + _P_END)),
    ("fio", re.compile(r"(?<![\w-])(" + _P_WORD + _P_SEP + _P_WORD + _P_SEP + _P_PATR + ")" + _P_END)),
    ("io_f", re.compile(r"(?<![\w-])(" + _P_INIT + _P_SEP + "?" + _P_WORD + ")" + _P_END)),
    ("f_io", re.compile(r"(?<![\w-])(" + _P_WORD + _P_SEP + _P_INIT + r")(?!\w)")),
)
_NOM_ENDS = ("", "й", "ь", "а", "я", "ий", "ой", "ый", "ая")


def _patronymic_nom(word: str) -> str | None:
    """The nominative of a patronymic in any case (`Сергеевича` → `Сергеевич`)."""
    m = re.fullmatch(r"(.+(?:вич|ич))(?:а|у|ем|ом|е)?", word)
    if m:
        return m.group(1)
    m = re.fullmatch(r"(.+(?:вн|ичн))(?:а|ы|е|у|ой|ою)", word)
    return m.group(1) + "а" if m else None


def _tags_of(lemma: str, surface: str) -> set[str]:
    ns = morph.normalize(surface)
    return {t for t, f in morph.match_forms(lemma, "PER") if morph.normalize(f) == ns}


def _nominative(word: str, tags: set[str] | None) -> str | None:
    """The nominative a name word comes from, for a case among `tags` (None: any
    case); None when no guess or (without tags) more than one guess fits."""
    found = []
    for k in range(0, 4):
        if len(word) - k < 2:
            break
        stem = word[:len(word) - k]
        for end in _NOM_ENDS:
            guess = stem + end
            got = {t for t in _tags_of(guess, word) if not t.endswith(".pl")}
            if got and (tags is None or got & tags) and guess not in found:
                if tags is not None:
                    return guess
                found.append(guess)
    return found[0] if len(found) == 1 else None


def person_names(text: str) -> list[tuple[int, int, str]]:
    """Russian full names in `text`: (start, end, lemma). The lemma is the
    nominative when it can be worked out, else the text as written."""
    out: list[tuple[int, int, str]] = []
    for kind, rx in _PERSON_RES:
        for m in rx.finditer(text):
            s, e = m.start(1), m.end(1)
            if any(a < e and s < b for a, b, _ in out):
                continue
            surface = " ".join(m.group(1).split())
            out.append((s, e, _person_lemma(kind, surface)))
    out.sort()
    return out


def _person_lemma(kind: str, surface: str) -> str:
    if kind in ("iof", "fio"):
        words = surface.split(" ")
        pi = 1 if kind == "iof" else 2
        patr = words[pi]
        nom = _patronymic_nom(patr)
        if nom is None:
            return surface
        if nom == patr:
            return surface  # already the nominative
        tags = {t for t in _tags_of(nom, patr) if not t.endswith(".pl")}  # one person
        if not tags:
            return surface
        lemma = []
        for i, w in enumerate(words):
            if i == pi:
                lemma.append(nom)
                continue
            g = _nominative(w, tags)
            if g is None:
                return surface
            lemma.append(g)
        return " ".join(lemma)
    # Initials: the surname alone tells nothing about the case; change it only
    # when exactly one nominative fits and the word is not one itself.
    word = re.search(_P_WORD + "$" if kind == "io_f" else "^" + _P_WORD, surface).group(0)
    nom = _surname_nom(word)
    if nom is not None:
        return surface.replace(word, nom, 1)
    if "nom" in _tags_of(word, word):
        return surface
    g = _nominative(word, None)
    return surface.replace(word, g, 1) if g else surface


# Oblique endings of -ов/-ев/-ин/-ын surnames that are never a nominative:
# `Иванову`, `Ивановым`, `Иванове` → `Иванов`; `Ивановой` → `Иванова`. (`Петрова` stays: it is
# also a woman's surname in the nominative.)
_SURNAME_OBLIQUE = re.compile(r"(.+(?:ов|ев|ёв|ин|ын))(у|ым|е|ой)$")


def _surname_nom(word: str) -> str | None:
    m = _SURNAME_OBLIQUE.fullmatch(word)
    if not m or len(m.group(1)) < 4:
        return None
    return m.group(1) + ("а" if m.group(2) == "ой" else "")


class RootError(ValueError):
    pass


@dataclass
class Row:
    id: str
    group: str  # "A" | "B" | "C"
    text: str
    lemma: str
    suggested_category: str
    count: int
    forms: list[str]
    example: str
    in_dictionary: bool
    position: str  # "start" | "inside" | ""
    roots: list[str]
    # The dictionary term to use: the name without generic words (`банк «Лютик»` → `Лютик`,
    # `команда Юнита Развлечений` → `Юнита Развлечений`, `Lyutik Bank` → `Lyutik`).
    term: str = ""
    files: int = 1  # how many of the given files it occurs in
    well_known_brand: bool = False  # Telegram, Google…: maybe another company; ask

    def to_json(self) -> dict:
        return asdict(self)


@dataclass
class _Acc:
    """A row being collected."""
    group: str
    key: str
    category: str = "TERM"
    surfaces: Counter = field(default_factory=Counter)
    texts: Counter = field(default_factory=Counter)
    hits: list = field(default_factory=list)  # (segment index, start, end) or a snippet string
    roots: set = field(default_factory=set)
    start: bool = False


# --------------------------------------------------------------------------- #
# Roots and their spellings
# --------------------------------------------------------------------------- #

def _letters(s: str) -> int:
    return sum(1 for c in s if c.isalpha())


def _translit_options(word: str) -> list[str]:
    """Latin spellings of a normalised Cyrillic word (every scheme, mixed per letter)."""
    extra = {"ю": ("ju", "yu", "iu", "u"), "я": ("ja", "ya", "ia")}
    per_char = []
    for ch in word:
        if ch in extra:
            per_char.append(extra[ch])
        elif ch in GOST:
            per_char.append(tuple(dict.fromkeys(t[ch] for t in (GOST, PASSPORT, PRACTICAL))))
        else:
            per_char.append((ch,))
    out = []
    for combo in itertools.product(*per_char):
        out.append("".join(combo))
        if len(out) >= _MAX_SPELLINGS:
            break
    return out


def _spellings(root: str) -> set[str]:
    norm = morph.normalize(root.strip())
    out = {norm}
    cyr = norm if morph.has_cyrillic(norm) else morph.normalize(_to_cyrillic(norm))
    if morph.has_cyrillic(cyr):
        out.add(cyr)
        out.update(_translit_options(cyr))
    return {s for s in out if _letters(s) >= ROOT_MIN}


def _check_roots(roots) -> list[tuple[str, set[str]]]:
    cleaned = [r.strip() for r in roots if r and r.strip()]
    if not cleaned:
        raise RootError("give at least one root (3 or more letters), e.g. --roots \"Лютик,Ромашк\"")
    short = [r for r in cleaned if _letters(r) < ROOT_MIN]
    if short:
        raise RootError(f"roots need at least {ROOT_MIN} letters (too many false hits otherwise): "
                        + ", ".join(short))
    return [(r, _spellings(r)) for r in dict.fromkeys(cleaned)]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def _mask(text: str) -> str:
    """Codes replaced by spaces (same length)."""
    return _CODE_RE.sub(lambda m: " " * len(m.group(0)), text)


def _key(s: str) -> str:
    return " ".join(morph.normalize(s).split())


def _row_id(group: str, lemma: str) -> str:
    return hashlib.sha1(f"{group}|{_key(lemma)}".encode("utf-8")).hexdigest()[:8]


def _snippet(text: str, start: int, end: int) -> str:
    a = max(0, start - _EXAMPLE_SIDE)
    b = min(len(text), end + _EXAMPLE_SIDE)
    body = " ".join(text[a:b].split())
    out = ("…" if a > 0 else "") + body + ("…" if b < len(text) else "")
    if len(out) > EXAMPLE_MAX:
        out = out[:EXAMPLE_MAX - 1] + "…"
    return out


def _overlaps(spans, s: int, e: int) -> bool:
    return any(a < e and s < b for a, b in spans)


def _prefix_forms() -> dict[str, str]:
    """normalised prefix word → display form (legal form as written, noun in nominative)."""
    out = dict(_LEGAL_CANON)
    for noun in _PREFIX_NOUNS:
        for _, form in morph.match_forms(noun, "TERM"):
            out.setdefault(morph.normalize(form), noun)
        out[noun] = noun
    return out


def _prefix_re(prefixes) -> re.Pattern:
    alts = "|".join(sorted(map(re.escape, prefixes), key=len, reverse=True))
    return re.compile(r"(?<![\w-])(" + alts + r")[ \t ]+$")


def _is_common(text: str) -> bool:
    from .detect import is_common_word
    letters = [c for c in text if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        return False  # abbreviations are never "ordinary words"
    try:
        return is_common_word(text)
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# The table
# --------------------------------------------------------------------------- #

def _collect(segments, roots, dictionary: Dictionary):
    from .matcher import Matcher
    root_spellings = _check_roots(roots)
    all_spellings = sorted({s for _, sp in root_spellings for s in sp}, key=len, reverse=True)
    dm = Matcher(dictionary)
    dict_keys = dm.keys()
    prefixes = _prefix_forms()
    prefix_before = _prefix_re(prefixes)
    notices: list[str] = []
    texts = [t or "" for _, t in segments]
    masked = [_mask(t) for t in texts]
    norms = [morph.normalize(t) for t in masked]

    # ---- A: tokens containing a root ------------------------------------ #
    occ: list[tuple[int, int, int, str, str]] = []  # (seg, start, end, surface, norm token)
    token_roots: dict[str, set[str]] = {}
    token_start: dict[str, bool] = {}
    for si, (orig, norm) in enumerate(zip(masked, norms)):
        for m in _TOKEN_RE.finditer(norm):
            s, e = m.start(), m.end()
            while s < e and norm[s] == "-":
                s += 1
            while e > s and norm[e - 1] == "-":
                e -= 1
            tok = norm[s:e]
            if not tok or not any(c.isalpha() for c in tok):
                continue
            matched = {r for r, sp in root_spellings if any(x in tok for x in sp)}
            if not matched:
                continue
            surface = orig[s:e]
            occ.append((si, s, e, surface, tok))
            token_roots.setdefault(tok, set()).update(matched)
            if not token_start.get(tok):
                token_start[tok] = _root_at_start(surface, tok, all_spellings)

    lemma_of = _lemmas({o[4] for o in occ})
    a_rows: dict[str, _Acc] = {}
    a_spans: dict[int, list[tuple[int, int]]] = {}
    for si, s, e, surface, tok in occ:
        lem = lemma_of[tok]
        acc = a_rows.setdefault(lem, _Acc("A", lem))
        acc.surfaces[surface] += 1
        acc.hits.append((si, s, e))
        acc.roots |= token_roots[tok]
        acc.start = acc.start or token_start[tok]
        a_spans.setdefault(si, []).append((s, e))
    lemma_surface: dict[str, str] = {}
    for lem, acc in a_rows.items():
        same = [(n, sf) for sf, n in acc.surfaces.items() if morph.normalize(sf) == lem]
        lemma_surface[lem] = (max(same, key=lambda x: x[0])[1] if same
                              else morph.copy_casing(acc.surfaces.most_common(1)[0][0], lem))

    # ---- B: phrases around root words ----------------------------------- #
    b_rows: dict[str, _Acc] = {}
    b_spans: dict[int, list[tuple[int, int]]] = {}
    org_lemmas: set[str] = set()

    def add_b(si, s, e, text, category, lemmas, rts):
        k = _key(text)
        acc = b_rows.setdefault(k, _Acc("B", k, category))
        acc.texts[text] += 1
        acc.surfaces[" ".join(masked[si][s:e].split())] += 1
        acc.hits.append((si, s, e))
        acc.roots |= rts
        b_spans.setdefault(si, []).append((s, e))
        if category == "ORG":
            org_lemmas.update(lemmas)

    by_seg: dict[int, list] = {}
    for o in occ:
        by_seg.setdefault(o[0], []).append(o)
    for si, items in by_seg.items():
        orig, norm = masked[si], norms[si]
        in_quotes: set[int] = set()
        for q in _QUOTED_RE.finditer(norm):
            qs, qe = q.start(), q.end()
            inside = [o for o in items if o[1] >= qs + 1 and o[2] <= qe - 1]
            if not inside:
                continue
            in_quotes.update(id(o) for o in inside)
            inner = " ".join(orig[qs + 1:qe - 1].split())
            p = prefix_before.search(norm[max(0, qs - 40):qs])
            start = qs - (len(norm[max(0, qs - 40):qs]) - p.start()) if p else qs
            text = (prefixes[p.group(1)] + " " if p else "") + f"«{inner}»"
            rts = set().union(*(token_roots[o[4]] for o in inside))
            add_b(si, start, qe, text, "ORG", {lemma_of[o[4]] for o in inside}, rts)
        for o in items:
            _, s, e, surface, tok = o
            if id(o) in in_quotes:
                continue
            lem = lemma_of[tok]
            before = norm[max(0, s - 40):s]
            p = prefix_before.search(before)
            if p:
                start = s - (len(before) - p.start())
                add_b(si, start, e, prefixes[p.group(1)] + " " + lemma_surface[lem], "ORG",
                      {lem}, token_roots[tok])
            if not morph.is_latin(surface) and surface[:1].isupper():
                # `Яндекс Плюс`, `Яндекс.Плюс`: a product of the brand; the tail gives it
                # away, so the whole phrase is the term (S-11).
                nxt = _NEXT_WORD.match(orig, e)
                if nxt and nxt.group(1).lower() not in COMMON_TAILS:
                    add_b(si, s, nxt.end(), orig[s:nxt.end()], "BRAND", set(), token_roots[tok])
            if morph.is_latin(surface) and surface[:1].isalpha():
                nxt = _LATIN_NEXT.match(orig, e)
                if nxt:
                    word = nxt.group(1)
                    # `Lyutik Bank` ORG, `Lyutik Cloud` BRAND; a well-known brand
                    # (`Amazon Ltd`) becomes BRAND below. The org word stays out of the term.
                    cat = "ORG" if word.lower() in _ORG_WORDS else "BRAND"
                    add_b(si, s, nxt.end(), f"{surface} {word}", cat, {lem} if cat == "ORG" else set(),
                          token_roots[tok])

    # ---- C: other names --------------------------------------------------- #
    c_rows: dict[str, _Acc] = {}
    root_keys = all_spellings

    def has_root(text):
        k = _key(text)
        return any(r in k for r in root_keys)

    for si, (orig, norm) in enumerate(zip(masked, norms)):
        blocked = list(a_spans.get(si, [])) + list(b_spans.get(si, []))
        blocked += [(m.start, m.end) for m in dm.find(texts[si], include_protected=True)]
        blocked += dm.protected_spans(morph.normalize(texts[si]))
        taken: list[tuple[int, int]] = []
        hits: list[tuple[int, int, str, str]] = []  # (start, end, text, category)
        for s_, e_, lemma in person_names(orig):
            hits.append((s_, e_, lemma, "PER"))
        for q in _QUOTED_RE.finditer(norm):
            inner = " ".join(orig[q.start() + 1:q.end() - 1].split())
            if not inner or not (inner[0].isupper() or morph.is_latin(inner)) or len(inner.split()) > 5:
                continue
            before = norm[max(0, q.start() - 40):q.start()]
            p = prefix_before.search(before)
            start = q.start() - (len(before) - p.start()) if p else q.start()
            hits.append((start, q.end(), (prefixes[p.group(1)] + " " if p else "") + f"«{inner}»", "ORG"))
        for m in _C_LEGAL.finditer(orig):
            hits.append((m.start(), m.end(), f"{m.group(1)} {' '.join(m.group(2).split())}", "ORG"))
        for m in _C_MARK.finditer(orig):
            hits.append((m.start(1), m.end(1), m.group(1), "BRAND"))
        for m in _C_CAMEL.finditer(orig):
            hits.append((m.start(1), m.end(1), m.group(1), "BRAND"))
        for m in _C_LATIN.finditer(orig):
            name = " ".join(m.group(1).split())
            hits.append((m.start(1), m.end(1), name, "BRAND" if " " in name else "TERM"))
        for m in _C_CAPS.finditer(orig):
            hits.append((m.start(1), m.end(1), m.group(1), "TERM"))
        for s, e, text, cat in hits:
            if _overlaps(blocked, s, e) or _overlaps(taken, s, e):
                continue
            taken.append((s, e))
            k = _key(text)
            if k in STOP_WORDS or has_root(text):
                continue
            acc = c_rows.setdefault(k, _Acc("C", k, cat))
            acc.texts[text] += 1
            acc.surfaces[" ".join(orig[s:e].split())] += 1
            acc.hits.append((si, s, e))

    from . import detect
    if detect.available():
        for si, (loc, _) in enumerate(segments):
            people = [_key(sf) for acc in c_rows.values() if acc.category == "PER"
                      for sf in list(acc.surfaces) + list(acc.texts)]
            for c in detect.find_names(masked[si], loc, dm, notices):
                k = _key(c.original)
                if not k or k in STOP_WORDS or has_root(c.original) or k in c_rows:
                    continue
                if any(k in p for p in people):
                    continue  # the full-name rule already has this person
                if any(k in other for other in c_rows) or k in dict_keys:
                    continue
                if dm.find(c.original) or dm.protected_spans(morph.normalize(c.original)):
                    continue
                acc = c_rows.setdefault(k, _Acc("C", k, c.category))
                acc.texts[c.original] += 1
                acc.surfaces[c.original] += 1
                acc.hits.append(c.example)
    else:
        why = (f"natasha failed to load: {detect.load_error()}" if detect.load_error()
               else "natasha not installed")
        notices.append(f"name detection is off ({why}): group C has no automatic "
                       "person/place detection")

    # Row-level filters for C: dictionary terms, protect words, ordinary words.
    for k in list(c_rows):
        text = c_rows[k].texts.most_common(1)[0][0]
        if dm.find(text, include_protected=True) or dm.protected_spans(morph.normalize(text)):
            del c_rows[k]
        elif len(text.split()) == 1 and _is_common(text):
            del c_rows[k]

    rows: list[tuple[Row, list]] = []
    for lem, acc in a_rows.items():
        forms = [sf for sf, _ in acc.surfaces.most_common()]
        text = forms[0]
        from .patterns import brand_first
        cat = "ORG" if lem in org_lemmas else ("BRAND" if _camel(text) else "TERM")
        if cat == "TERM" and brand_first(lemma_surface[lem], "ORG") == "BRAND":
            cat = "BRAND"  # a well-known brand on its own
        cat = brand_first(lemma_surface[lem], cat)
        rows.append((Row(
            id=_row_id("A", lem), group="A", text=text, lemma=lemma_surface[lem],
            suggested_category=cat, count=sum(acc.surfaces.values()), forms=forms[:MAX_FORMS],
            example=_example(acc.hits[0], texts), in_dictionary=any(_key(f) in dict_keys for f in forms),
            position="start" if acc.start else "inside",
            roots=[r for r, _ in root_spellings if r in acc.roots], term=lemma_surface[lem]), acc.hits))
    for group, table in (("B", b_rows), ("C", c_rows)):
        for k, acc in table.items():
            text = acc.texts.most_common(1)[0][0]
            forms = [sf for sf, _ in acc.surfaces.most_common()]
            from .patterns import brand_first
            rows.append((Row(
                id=_row_id(group, k), group=group, text=text, lemma=text,
                suggested_category=brand_first(_specific(text), acc.category), count=len(acc.hits), forms=forms[:MAX_FORMS],
                example=_example(acc.hits[0], texts),
                in_dictionary=_key(text) in dict_keys or any(_key(f) in dict_keys for f in forms),
                position="", roots=[r for r, _ in root_spellings if r in acc.roots],
                term=_specific(text)), acc.hits))
    order = {g: i for i, g in enumerate(GROUPS)}
    rows.sort(key=lambda x: (order[x[0].group], -x[0].count, x[0].text))
    return rows, texts, notices


def _specific(text: str) -> str:
    """The name part of a row text: generic words and quotes dropped."""
    from .patterns import split_generic
    q = "«»\"“”„' "
    head, rest = split_generic(text)
    out = rest if head else text
    words = out.split()
    if len(words) > 1 and words[-1].lower() in (_ORG_WORDS | COMMON_TAILS):
        out = " ".join(words[:-1])
    return out.strip(q) or text


def _camel(s: str) -> bool:
    return any(a.islower() and b.isupper() for a, b in zip(s, s[1:]))


def _root_at_start(surface: str, tok: str, spellings) -> bool:
    """A root starts the token or a compound part (after -, _, @ or a case change)."""
    for sp in spellings:
        i = tok.find(sp)
        while i >= 0:
            if i == 0 or tok[i - 1] in "-_@" or (
                    i < len(surface) and surface[i].isupper() and surface[i - 1].islower()):
                return True
            i = tok.find(sp, i + 1)
    return False


def _lemmas(tokens: set[str]) -> dict[str, str]:
    """Normalised token → normalised lemma: the shortest token of which it is a case
    form (with the active morphology); the token itself when nothing fits."""
    owners: dict[str, set[str]] = {}
    for u in tokens:
        for _, form in morph.match_forms(u, None):
            owners.setdefault(morph.normalize(form), set()).add(u)
    direct = {}
    for t in tokens:
        cands = owners.get(t, set()) | {t}
        direct[t] = min(cands, key=lambda u: (len(u), u))
    out = {}
    for t in tokens:
        seen, cur = {t}, direct[t]
        while direct.get(cur, cur) != cur and direct[cur] not in seen:
            seen.add(cur)
            cur = direct[cur]
        out[t] = cur
    return out


def _example(hit, texts) -> str:
    if isinstance(hit, str):
        s = " ".join(hit.split())
        return s if len(s) <= EXAMPLE_MAX else s[:EXAMPLE_MAX - 1] + "…"
    si, s, e = hit
    return _snippet(texts[si], s, e)


def propose(segments: list[tuple[str, str]], roots: list[str], dictionary: Dictionary,
            limit: int = 60, file_of: list[int] | None = None) -> dict:
    """The candidate table: `{"rows": [...], "more": {"A": n, "B": n, "C": n}, "notices": [...]}`.
    `file_of[i]` is the file number of segment i when several files are read together."""
    from ..scan import is_well_known
    rows, _, notices = _collect(segments, roots, dictionary)
    limit = max(0, int(limit))
    out, more = [], {g: 0 for g in GROUPS}
    shown = {g: 0 for g in GROUPS}
    for row, hits in rows:
        if file_of is not None:
            row.files = len({file_of[h[0]] for h in hits if isinstance(h, tuple)}) or 1
        row.well_known_brand = is_well_known(row.term or row.text)
        if shown[row.group] < limit:
            out.append(row.to_json())
            shown[row.group] += 1
        else:
            more[row.group] += 1
    return {"rows": out, "more": more, "notices": notices}


def context(segments, roots, dictionary: Dictionary, row_id: str, n: int = 5) -> list[str] | None:
    """Up to `n` snippets for one row; None when the id is unknown."""
    rows, texts, _ = _collect(segments, roots, dictionary)
    for row, hits in rows:
        if row.id == row_id:
            seen: list[str] = []
            for h in hits:
                snip = _example(h, texts)
                if snip not in seen:
                    seen.append(snip)
                if len(seen) >= n:
                    break
            return seen
    return None
