"""Person / place / organisation detection in Russian text with natasha (optional add-on)."""

from __future__ import annotations

from .. import addons, morph
from .candidate import Candidate, sentence_around
import re

from .patterns import LEGAL, UNIT_NOUNS

_LEGAL_RE = re.compile(r"^(?:" + "|".join(LEGAL) + r")[ \t\u00a0]*[«\"“„]?(.+?)[»\"”“]?$")
_QUOTES = "«»\"“”„"

NOTICE_OFF = "name detection: off (natasha not installed)"
_TYPES = {"PER": "PER", "LOC": "LOC", "ORG": "ORG"}

_models = None
_error: str | None = None  # natasha imported but its models failed to load (e.g. numpy missing)


def _reset():
    global _models, _error
    _models = None
    _error = None


addons.on_reset(_reset)


def available() -> bool:
    """natasha imports and its models load. A failure (numpy missing or blocked) turns name
    detection off instead of stopping the run."""
    global _error
    if addons.get("natasha") is None or _error is not None:
        return False
    try:
        _load()
    except Exception as exc:  # noqa: BLE001 - any failure means: run without name detection
        _error = f"{type(exc).__name__}: {exc}"
        return False
    return True


def load_error() -> str | None:
    """Why an installed natasha is not usable (import or model loading failed)."""
    return _error or addons.error("natasha")


def _morph_vocab(nat):
    """natasha's MorphVocab sits on pymorphy2, which needs pkg_resources (setuptools).
    When that is missing, lemmas come from pymorphy3 via _lemma() instead."""
    try:
        return nat.MorphVocab()
    except Exception:
        return None


def _lemma(text: str) -> str:
    """Nominative of a span: words up to and including the first noun go to the
    nominative; the rest (genitive complements) stay as they are."""
    pm = addons.get("pymorphy3")
    if pm is None:
        return text
    from ..morph_pymorphy import _morph
    an = _morph()
    out, done = [], False
    for word in text.split():
        if done or not morph.has_cyrillic(word):
            out.append(word)
            continue
        parses = [p for p in an.parse(word) if p.tag.POS in ("NOUN", "ADJF", "PRTF")]
        if not parses:
            out.append(word)
            continue
        p = parses[0]
        if {"Name", "Surn", "Patr"} & set(p.tag.grammemes):
            p = next((q for q in parses if {"Name", "Surn", "Patr"} & set(q.tag.grammemes)), p)
        want = {"nomn"} | ({"plur"} if "plur" in p.tag else set())
        if p.tag.POS == "NOUN":
            done = "Name" not in p.tag and "Surn" not in p.tag and "Patr" not in p.tag
        f = p.inflect(want)
        out.append(morph.copy_casing(word, f.word) if f else word)
    return " ".join(out)


def _load():
    global _models
    if _models is None:
        nat = addons.get("natasha")
        emb = nat.NewsEmbedding()
        _models = {
            "nat": nat,
            "segmenter": nat.Segmenter(),
            "morph_vocab": _morph_vocab(nat),
            "morph_tagger": nat.NewsMorphTagger(emb),
            "ner_tagger": nat.NewsNERTagger(emb),
        }
    return _models


def find_names(text: str, location: str = "", dictionary_matcher=None,
               notices: list | None = None) -> list[Candidate]:
    """PER/LOC/ORG spans as candidates (lemma via natasha's normalize). ORG spans
    that start with an org-unit noun become UNIT. Spans that are dictionary
    terms are dropped (the dictionary category wins)."""
    if not text or not morph.has_cyrillic(text):
        return []
    if not available():
        if notices is not None and NOTICE_OFF not in notices:
            notices.append(NOTICE_OFF)
        return []
    m = _load()
    doc = m["nat"].Doc(text)
    doc.segment(m["segmenter"])
    doc.tag_morph(m["morph_tagger"])
    doc.tag_ner(m["ner_tagger"])
    covered = []
    if dictionary_matcher is not None:
        covered = [(x.start, x.end) for x in dictionary_matcher.find(text)]
    out = []
    for span in doc.spans:
        cat = _TYPES.get(span.type)
        if not cat or not morph.has_cyrillic(span.text) or len(span.text.strip()) < 2:
            continue
        if any(a <= span.start and span.stop <= b or (a < span.stop and span.start < b)
               for a, b in covered):
            continue
        if "\n" in span.text:
            # A span across lines (table headers, a list) is several names, not one.
            pos = span.start
            for line in span.text.split("\n"):
                if line.strip() and morph.has_cyrillic(line) and len(line.strip()) >= 2:
                    c = _candidate(text, line.strip(), _lemma(line.strip()), cat, pos, pos + len(line))
                    if c is not None:
                        out.append(c)
                pos += len(line) + 1
            continue
        lemma = None
        if m["morph_vocab"] is not None:
            try:
                span.normalize(m["morph_vocab"])
                lemma = span.normal
            except Exception:
                lemma = None
        c = _candidate(text, span.text, lemma or _lemma(span.text), cat, span.start, span.stop)
        if c is not None:
            out.append(c)
    return out


def _candidate(text, surface, lemma, cat, start, stop):
    lemma = " ".join(lemma.split())
    if cat == "ORG":
        # "ООО «Лютик»" → "Лютик": one code per company, as the legal-entity pattern does.
        m_legal = _LEGAL_RE.match(surface.strip())
        if m_legal:
            lemma = m_legal.group(1).strip(_QUOTES + " ")
        lemma = lemma.strip(_QUOTES + " ")
        if not lemma:
            return None
        # Generic words stay in the text: `команда Юнита Развлечений` → `Юнит Развлечений`,
        # `департамент маркетинга` → nothing. A capitalised `Банк России` is one name.
        from .patterns import _name_lemma, _noun_forms, split_generic
        head, rest = split_generic(lemma)
        if head and not rest:
            return None
        is_unit = bool(head) and morph.normalize(head.split()[-1]) in _noun_forms(UNIT_NOUNS)
        if head and (head[:1].islower() or is_unit):
            lemma = _name_lemma(rest.strip(_QUOTES + " "))
            cat = "UNIT" if is_unit else cat
            if not lemma:
                return None
    c = Candidate.make(lemma, cat, "ner", example=sentence_around(text, start, stop))
    c.common = is_common_word(lemma)
    return c


_PROPER = {"Name", "Surn", "Patr", "Geox", "Orgn", "Trad"}


def is_common_word(text: str) -> bool:
    """One ordinary dictionary word (`Почта`, `Лимит`, `Отдел`, `Удалено`): known to
    pymorphy3 and never tagged as a name, surname, place or organisation. Such
    detections are listed by `scan` but not applied by the default selection."""
    words = text.strip().split()
    if len(words) != 1 or addons.get("pymorphy3") is None:
        return False
    from ..morph_pymorphy import _morph
    an = _morph()
    parts = [w for w in words[0].replace("ё", "е").replace("Ё", "Е").lower().split("-") if w]
    if not parts or not all(morph.has_cyrillic(w) for w in parts):
        return False
    for w in parts:
        if not an.word_is_known(w):
            return False
        if any(_PROPER & set(p.tag.grammemes) for p in an.parse(w)):
            return False
    return True
