"""Case forms of Russian terms: one interface, two backends.

- `morph_pymorphy` is used when pymorphy3 is importable;
- `morph_rules` (built-in endings rules, standard library only) otherwise.

Tags are `nom gen dat acc ins loc`, optionally `.pl` for plural, or `inv` for a
form that has no case (Latin script, indeclinable words, abbreviations).

Phrases inflect their head noun and the adjectives before it; words after the
head (genitive tails such as `цифровых каналов`) are copied unchanged. Person
names (category PER) inflect every part.
"""

from __future__ import annotations

import re
from functools import lru_cache

from . import addons

CASES = ("nom", "gen", "dat", "acc", "ins", "loc")
PLURAL_TAGS = tuple(c + ".pl" for c in CASES)
TAGS = CASES + PLURAL_TAGS + ("inv",)

# Which cases a preposition allows: used to pick between equally possible tags.
PREPOSITIONS = {}
for _words, _cases in (
    ("у из изо от до без для около после кроме среди вокруг возле мимо против", ("gen",)),
    ("к ко по", ("dat",)),
    ("о об обо при", ("loc",)),
    ("в во на", ("loc", "acc")),
    ("с со над надо под подо перед передо за между", ("ins",)),
    ("про через сквозь", ("acc",)),
):
    for _w in _words.split():
        PREPOSITIONS[_w] = _cases

# Preference when several tags fit and nothing else decides (plan: gen > acc >
# nom > dat > loc > ins, singular before plural).
PREFERENCE = ("gen", "acc", "nom", "dat", "loc", "ins") + tuple(
    c + ".pl" for c in ("gen", "acc", "nom", "dat", "loc", "ins")) + ("inv",)

_TRANS = str.maketrans({
    "«": '"', "»": '"', "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
    "ё": "е", "Ё": "Е",
    " ": " ", " ": " ", " ": " ",
    "‐": "-", "‑": "-",
})

_CYR = re.compile(r"[А-Яа-яЁё]")
_LAT = re.compile(r"[A-Za-z]")
_WORD = re.compile(r"\w+")


def normalize(s: str) -> str:
    """Lower case, ё→е, every quote style → `"`. Keeps the length (1:1 characters)."""
    t = s.translate(_TRANS)
    low = t.lower()
    if len(low) == len(t):
        return low
    return "".join(c.lower() if len(c.lower()) == 1 else c for c in t)


def has_cyrillic(s: str) -> bool:
    return bool(_CYR.search(s))


def is_latin(s: str) -> bool:
    """Latin letters and no Cyrillic ones (e.g. `Coca-Cola`)."""
    return bool(_LAT.search(s)) and not _CYR.search(s)


def _case_like(p: str, w: str) -> str:
    if not p or not any(ch.isalpha() for ch in p):
        return w
    letters = [ch for ch in p if ch.isalpha()]
    if len(letters) > 1 and all(ch.isupper() for ch in letters):
        return w.upper()
    if all(ch.islower() for ch in letters):
        return w.lower()
    if len(letters) == 1 and letters[0].isupper():
        return w[:1].upper() + w[1:].lower()
    # Mixed (Title, МегаФон): transfer letter by letter over the common length.
    out = []
    for i, ch in enumerate(w):
        if i < len(p):
            out.append(ch.upper() if p[i].isupper() else ch.lower())
        else:
            out.append(ch.lower())
    return "".join(out)


def copy_casing(pattern: str, word: str) -> str:
    """Give `word` the casing of `pattern`, word by word (ALL CAPS / Title / lower)."""
    pw = _WORD.findall(pattern)
    idx = 0

    def repl(m):
        nonlocal idx
        p = pw[idx] if idx < len(pw) else None
        idx += 1
        return _case_like(p, m.group(0)) if p is not None else m.group(0)

    return _WORD.sub(repl, word)


# --------------------------------------------------------------------------- #
# Backend dispatch
# --------------------------------------------------------------------------- #

def _backend():
    if addons.get("pymorphy3") is not None:
        from . import morph_pymorphy
        return morph_pymorphy
    from . import morph_rules
    return morph_rules


def backend_name() -> str:
    return "pymorphy3" if addons.get("pymorphy3") is not None else "built-in rules"


def _clear_caches():
    _expand_cached.cache_clear()
    _match_cached.cache_clear()


addons.on_reset(_clear_caches)


_TOKEN = re.compile(r"^(\W*)(.*?)(\W*)$", re.S)


def _split_tokens(term: str):
    """Words of a term, each as (leading punctuation, core, trailing punctuation)."""
    out = []
    for raw in term.split():
        m = _TOKEN.match(raw)
        out.append((m.group(1), m.group(2), m.group(3)))
    return out


def _join(tokens, cores) -> str:
    return " ".join(pre + core + post for (pre, _, post), core in zip(tokens, cores))


def _is_abbreviation(word: str) -> bool:
    """МТС, ООО, ДЦК: 2–5 capital letters, no lower case."""
    letters = [ch for ch in word if ch.isalpha()]
    return 2 <= len(letters) <= 5 and all(ch.isupper() for ch in letters)


def _phrase_paradigms(term: str, category: str | None) -> list[dict[str, str]]:
    """All paradigms (tag → surface) for a term; the first one is the primary."""
    be = _backend()
    tokens = _split_tokens(term)
    cores = [t[1] for t in tokens]
    if not term.strip() or not any(cores) or not has_cyrillic(term):
        return []

    if len(tokens) == 1:
        word = cores[0]
        if _is_abbreviation(word):
            return []
        pars = be.word_paradigms(word, category)
        return [{tag: _join(tokens, [copy_casing(word, form)]) for tag, form in p.items()}
                for p in pars]

    # Person names: every part declines on its own.
    if category == "PER" or (category in (None, "TERM") and be.is_person_phrase(cores)):
        per_word = []
        for core in cores:
            pars = be.word_paradigms(core, "PER") if core and has_cyrillic(core) else []
            per_word.append(pars[0] if pars else None)
        if all(p is None for p in per_word):
            return []
        tags = None
        for p in per_word:
            if p is not None:
                tags = [t for t in p if tags is None or t in tags]
        result = {}
        for tag in tags or []:
            words = []
            for core, p in zip(cores, per_word):
                words.append(copy_casing(core, p[tag]) if p is not None and tag in p else core)
            result[tag] = _join(tokens, words)
        return [result] if result else []

    head = be.find_head(cores)
    if head is None or _is_abbreviation(cores[head]) or not has_cyrillic(cores[head]):
        return []
    head_pars = be.word_paradigms(cores[head], category)
    if not head_pars:
        return []
    gender, animate = be.noun_info(cores[head], category)
    adjs = {}
    for i in range(head):
        if cores[i] and has_cyrillic(cores[i]):
            adjs[i] = be.adj_forms(cores[i], gender, animate)
    out = []
    for hp in head_pars:
        par = {}
        for tag, head_form in hp.items():
            words = list(cores)
            words[head] = copy_casing(cores[head], head_form)
            for i, af in adjs.items():
                if af and tag in af:
                    words[i] = copy_casing(cores[i], af[tag])
            par[tag] = _join(tokens, words)
        out.append(par)
    out += _two_noun_paradigms(be, tokens, cores, head, head_pars, category)
    return out


def _two_noun_paradigms(be, tokens, cores, head, head_pars, category) -> list[dict[str, str]]:
    """Extra (non-primary) paradigms for a two-noun company or brand name whose last
    word declines too: `Газпромка нефть` → `Газпромка нефти` (only the last word)
    and `Газпромки нефти` (both); `Зорька Банк` → `Зорька Банке`, `Зорьки Банка`."""
    if category not in ("ORG", "BRAND") or len(cores) != 2 or head != 0:
        return []
    last = cores[1]
    if not last or not has_cyrillic(last) or _is_abbreviation(last) or be.find_head([last]) != 0:
        return []
    last_pars = be.word_paradigms(last, category)
    if not last_pars:
        return []
    out = []
    lp = last_pars[0]
    out.append({tag: _join(tokens, [cores[0], copy_casing(last, form)]) for tag, form in lp.items()})
    hp = head_pars[0]
    both = {tag: _join(tokens, [copy_casing(cores[0], hp[tag]), copy_casing(last, form)])
            for tag, form in lp.items() if tag in hp}
    if both:
        out.append(both)
    return out


@lru_cache(maxsize=4096)
def _expand_cached(term: str, category: str | None, backend: str):
    pars = _phrase_paradigms(term, category)
    if not pars:
        return (("inv", term),)
    return tuple(pars[0].items())


@lru_cache(maxsize=4096)
def _match_cached(term: str, category: str | None, backend: str):
    pars = _phrase_paradigms(term, category)
    if not pars:
        return (("inv", term),)
    seen = []
    for p in pars:
        for tag, form in p.items():
            if (tag, form) not in seen:
                seen.append((tag, form))
    # The term as written always matches (as its nominative / inv).
    if not any(normalize(f) == normalize(term) for _, f in seen):
        seen.append(("nom", term))
    return tuple(seen)


def expand_forms(term: str, category: str | None = None) -> dict[str, str]:
    """Tag → surface for every case/number of the term (primary paradigm)."""
    return dict(_expand_cached(term, category, backend_name()))


def match_forms(term: str, category: str | None = None) -> list[tuple[str, str]]:
    """Every (tag, surface) the matcher should look for: all plausible paradigms."""
    return list(_match_cached(term, category, backend_name()))


def is_indeclinable(term: str, category: str | None = None) -> bool:
    return set(expand_forms(term, category)) == {"inv"}


def inflect(term: str, tag: str, category: str | None = None) -> str | None:
    """The term in the given tag, or None when that form can't be produced."""
    forms = expand_forms(term, category)
    if tag in forms:
        return forms[tag]
    if "inv" in forms:
        return forms["inv"]
    return None


def gender_of(term: str) -> str | None:
    """Grammatical gender (masc/femn/neut) of a term's head noun, or None."""
    if not has_cyrillic(term):
        return None
    be = _backend()
    cores = [t[1] for t in _split_tokens(term)]
    if not cores:
        return None
    head = 0 if len(cores) == 1 else be.find_head(cores)
    if head is None or not cores[head] or _is_abbreviation(cores[head]):
        return None
    try:
        return be.gender_of(cores[head])
    except Exception:
        return None


def choose_tag(candidates, surface: str, prev_word: str | None = None) -> str:
    """Pick one tag among those that produce `surface`."""
    cands = list(dict.fromkeys(candidates))
    if not cands:
        return "inv"
    if len(cands) == 1:
        return cands[0]
    if prev_word:
        allowed = PREPOSITIONS.get(normalize(prev_word))
        if allowed:
            filtered = [t for t in cands if t.split(".")[0] in allowed]
            if filtered:
                cands = filtered
    if len(cands) == 1:
        return cands[0]
    ranked = _backend().rank_tags(surface, cands)
    if ranked:
        return ranked[0]
    return min(cands, key=lambda t: PREFERENCE.index(t) if t in PREFERENCE else 99)


def tag_of(surface: str, lemma: str, prev_word: str | None = None,
           category: str | None = None) -> str:
    """The case tag of `surface`, a form of `lemma` (e.g. "gen", "acc.pl", "inv")."""
    if not has_cyrillic(surface):
        return "inv"
    tag = _backend().tag_of(surface, lemma, prev_word)
    if tag:
        return tag
    ns = normalize(surface)
    cands = [t for t, f in match_forms(lemma, category) if normalize(f) == ns]
    if not cands:
        return "inv"
    return choose_tag(cands, surface, prev_word)
