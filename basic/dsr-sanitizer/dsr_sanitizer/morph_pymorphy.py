"""pymorphy3 backend for `morph` (used when pymorphy3 is importable)."""

from __future__ import annotations

from . import addons

_MAP = {
    "nomn": "nom", "voct": "nom",
    "gent": "gen", "gen2": "gen", "gen1": "gen",
    "datv": "dat",
    "accs": "acc", "acc2": "acc",
    "ablt": "ins",
    "loct": "loc", "loc2": "loc", "loc1": "loc",
}
_BACK = {"nom": "nomn", "gen": "gent", "dat": "datv", "acc": "accs", "ins": "ablt", "loc": "loct"}
_PERSON = {"Name", "Surn", "Patr"}

_analyzer = None


def _reset():
    global _analyzer
    _analyzer = None


addons.on_reset(_reset)


def _morph():
    global _analyzer
    if _analyzer is None:
        _analyzer = addons.get("pymorphy3").MorphAnalyzer()
    return _analyzer


def _norm(s: str) -> str:
    return s.lower().replace("ё", "е")


def map_tag(tag) -> str | None:
    """pymorphy3 tag → our tag (`gen`, `dat.pl`, `inv`), or None when it has no case."""
    if "Fixd" in tag or "LATN" in tag:
        return "inv"
    case = _MAP.get(tag.case)
    if case is None:
        return None
    return case + (".pl" if tag.number == "plur" else "")


def _nom_noun_parses(word: str, person: bool):
    parses = _morph().parse(word)
    out = []
    for p in parses:
        if p.tag.POS != "NOUN" or p.tag.case != "nomn":
            continue
        if person and not (_PERSON & set(p.tag.grammemes)) and word[:1].isupper() is False:
            continue
        out.append(p)
    if person:
        # Prefer the name/surname/patronymic readings.
        out.sort(key=lambda p: (not (_PERSON & set(p.tag.grammemes)),))
    return out


def _best(parses, word: str):
    if not parses:
        return None
    w = _norm(word)
    exact = [p for p in parses if _norm(p.normal_form) == w]
    pool = exact or parses
    return max(pool, key=lambda p: p.score)


def _paradigm(p) -> dict[str, str]:
    forms = {}
    plural_only = p.tag.number == "plur" or "Pltm" in p.tag
    for num in ("sing", "plur"):
        if num == "sing" and plural_only:
            continue
        for case in ("nom", "gen", "dat", "acc", "ins", "loc"):
            g = {_BACK[case], num}
            q = p.inflect(g)
            if q is None:
                continue
            tag = case + (".pl" if num == "plur" else "")
            forms[tag] = q.word
    return forms


def word_paradigms(word: str, category: str | None) -> list[dict[str, str]]:
    """Lower-case paradigms (tag → form) for one word given in the nominative."""
    if not word:
        return []
    parses = _morph().parse(word)
    if any("LATN" in p.tag for p in parses[:1]):
        return []
    top = parses[0] if parses else None
    person = category == "PER"
    noms = _nom_noun_parses(word, person)
    if not noms:
        return []
    best = _best(noms, word) if not person else noms[0]
    if best is None or "Fixd" in best.tag:
        return []
    if top is not None and "Fixd" in top.tag and top.tag.POS == "NOUN":
        return []
    result = []
    primary = _paradigm(best)
    if primary:
        result.append(primary)
    # Other noun readings (e.g. another gender) widen what the matcher finds.
    for p in noms:
        if p is best or "Fixd" in p.tag:
            continue
        par = _paradigm(p)
        if par and par not in result:
            result.append(par)
        if len(result) >= 3:
            break
    return _drop_short_vowel_drop(word, result)


def _drop_short_vowel_drop(word: str, pars: list[dict[str, str]]) -> list[dict[str, str]]:
    """A guessed fleeting vowel in a short word (`Сбер` → `Сбра`) is junk: for words
    of up to 4 letters ending in a consonant, keep only paradigms whose genitive
    keeps the whole word, when there is one."""
    w = _norm(word)
    if len(w) > 4 or not w[-1:].isalpha() or w[-1] in "аеёиоуыэюяйь":
        return pars
    keep = [p for p in pars if _norm(p.get("gen", w)).startswith(w)]
    return keep or pars


def is_person_phrase(cores: list[str]) -> bool:
    """Every word reads as a first name, surname or patronymic."""
    if len(cores) < 2:
        return False
    for c in cores:
        if not c or not c[:1].isupper():
            return False
        parses = _morph().parse(c)
        if not any(_PERSON & set(p.tag.grammemes) and p.tag.case == "nomn" for p in parses[:3]):
            return False
    return True


def find_head(cores: list[str]) -> int | None:
    for i, c in enumerate(cores):
        if not c:
            continue
        parses = _morph().parse(c)
        if not parses:
            continue
        top = parses[0]
        if top.tag.POS == "NOUN" and any(p.tag.POS == "NOUN" and p.tag.case == "nomn" for p in parses):
            return i
        if "LATN" in top.tag or top.tag.POS is None and "UNKN" in top.tag:
            return i  # unknown token as head: the phrase can't decline
    return None


def noun_info(word: str, category: str | None):
    noms = _nom_noun_parses(word, category == "PER")
    best = _best(noms, word)
    if best is None:
        return None, False
    return best.tag.gender, best.tag.animacy == "anim"


def adj_forms(word: str, gender, animate: bool) -> dict[str, str] | None:
    parses = [p for p in _morph().parse(word)
              if p.tag.POS in ("ADJF", "PRTF") and p.tag.case == "nomn"]
    if not parses:
        return None
    if gender:
        same = [p for p in parses if p.tag.gender == gender]
        parses = same or parses
    p = max(parses, key=lambda q: q.score)
    g = gender or p.tag.gender
    out = {}
    for num in ("sing", "plur"):
        for case in ("nom", "gen", "dat", "acc", "ins", "loc"):
            gram = {_BACK[case], num}
            if num == "sing" and g:
                gram.add(g)
            if case == "acc" and (num == "plur" or g == "masc"):
                gram.add("anim" if animate else "inan")
            q = p.inflect(gram)
            if q is None and case == "acc":
                gram.discard("anim")
                gram.discard("inan")
                q = p.inflect(gram)
            if q is None:
                continue
            out[case + (".pl" if num == "plur" else "")] = q.word
    return out


def tag_of(surface: str, lemma: str, prev_word: str | None) -> str | None:
    """Tag from pymorphy's parses of the surface that belong to `lemma`; None if unsure."""
    from .morph import PREPOSITIONS, normalize
    if " " in surface.strip():
        return None
    lem = _norm(lemma)
    parses = [p for p in _morph().parse(surface) if _norm(p.normal_form) == lem]
    if not parses:
        return None
    if any("Fixd" in p.tag for p in parses):
        return "inv"
    scored = []
    for p in parses:
        t = map_tag(p.tag)
        if t:
            scored.append((t, p.score))
    if not scored:
        return None
    if prev_word:
        allowed = PREPOSITIONS.get(normalize(prev_word))
        if allowed:
            f = [(t, s) for t, s in scored if t.split(".")[0] in allowed]
            if f:
                scored = f
    best = {}
    for t, s in scored:
        best[t] = max(best.get(t, 0), s)
    return max(best, key=lambda t: best[t])


def rank_tags(surface: str, candidates) -> list[str] | None:
    if " " in surface.strip():
        return None
    scores = {}
    for p in _morph().parse(surface):
        t = map_tag(p.tag)
        if t in candidates:
            scores[t] = max(scores.get(t, 0), p.score)
    if not scores:
        return None
    return sorted(scores, key=lambda t: -scores[t])


def gender_of(word: str) -> str | None:
    noms = _nom_noun_parses(word, False)
    best = _best(noms, word)
    return best.tag.gender if best else None
