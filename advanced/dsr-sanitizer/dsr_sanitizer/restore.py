"""Codes → originals. Tolerant of what an AI does to codes; never guesses.

Accepted shapes (any letter case, spaces inside, any dash):
    (ORG-K7F3M9QX:gen)  (ORG-K7F3M9QX:gen#2)  [ORG-K7F3M9QX:gen]  (ORG-K7F3M9QX)
    ORG-K7F3M9QX  ORG-K7F3M9QX:gen  (ORG-K7F3M9QX.gen)  (ORG-K7F3M9QX.gen.pl.2)
    ORG_K7F3M9QX_gen  ORG_K7F3M9QX_gen_pl_v2
A valid tag restores the stored surface (or the lemma inflected to that case).
A bare code or an invalid tag gives the nominative and is flagged; an unknown
code is left as it is and flagged.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from . import addons, morph

PREFIXES = "PER|LOC|ORG|UNIT|ROLE|BRAND|TERM|ID"
_DASH = r"[-‐‑‒–—―−]"
_LETTERS = r"[^\W\d_]"

TOKEN_RE = re.compile(
    # 1. bracketed: (ORG-XXXXXXXX:gen#2), [ … ], spaces allowed, closing bracket optional
    rf"(?P<b_open>[(\[])\s*(?P<b_prefix>{PREFIXES})\s*{_DASH}\s*(?P<b_id>[A-Za-z0-9]{{8}})(?![A-Za-z0-9])"
    rf"(?:(?:\s*:\s*|\.)(?P<b_tag>{_LETTERS}+(?:\s*[.\s_]\s*pl(?!{_LETTERS}))?)"
    rf"(?:\s*[#.]\s*(?P<b_var>\d{{1,3}}))?)?"
    rf"(?P<b_close>\s*[)\]])?"
    # 2. name form: ORG_XXXXXXXX_gen_pl_v2
    rf"|(?<![A-Za-z0-9])(?P<n_prefix>{PREFIXES})_(?P<n_id>[A-Za-z0-9]{{8}})"
    rf"(?:_(?P<n_tag>(?:nom|gen|dat|acc|ins|loc)(?:_pl)?|inv))?(?:_v(?P<n_var>\d{{1,3}}))?(?![A-Za-z0-9])"
    # 3. bare: ORG-XXXXXXXX, optionally :gen#2
    rf"|(?<![\w-])(?P<a_prefix>{PREFIXES}){_DASH}(?P<a_id>[A-Za-z0-9]{{8}})(?![A-Za-z0-9])"
    rf"(?::(?P<a_tag>[a-z]+(?:\.pl)?)(?:#(?P<a_var>\d{{1,3}}))?)?",
    re.IGNORECASE,
)

VALID_TAGS = set(morph.TAGS)
REASONS = ("no-tag", "bad-tag", "unknown-code", "suspect-tag", "garbled-code")

# Cases each preposition can govern (wider than morph.PREPOSITIONS, which picks
# a tag; this only flags tags no reading allows).
_ALLOWED = {}
for _words, _cases in (
    ("у из изо от до без для около после кроме среди вокруг возле мимо против ради "
     "из-за из-под вместо внутри вне напротив насчёт насчет", ("gen",)),
    ("к ко благодаря согласно навстречу", ("dat",)),
    ("по", ("dat", "loc", "acc")),
    ("о об обо", ("loc", "acc")),
    ("при", ("loc",)),
    ("в во на", ("loc", "acc")),
    ("с со", ("ins", "gen", "acc")),
    ("за под подо", ("ins", "acc")),
    ("над надо перед передо", ("ins",)),
    ("между меж", ("ins", "gen")),
    ("про через сквозь", ("acc",)),
):
    for _w in _words.split():
        _ALLOWED[_w] = set(_cases)

_PREV_WORD = re.compile(r"(?:^|[^\w-])([\w-]+)[ \t\u00a0]*[«\"“„(]?[ \t\u00a0]*$")
_SENTENCE_START = re.compile(r"(?:^|[.!?…]\s+|\n)[ \t\u00a0]*(?:[-*•#>]+[ \t\u00a0]*|\d+[.)][ \t\u00a0]*)?[«\"“„(*_`]*$")
# Code-like leftovers the token pattern doesn't accept: (ORG-DMQYY9D:gen),
# (ORG DMQYY9D7:gen), (ORGDMQYY9D7…), a code cut short (BRAND-9Y2J6.
GARBLED_RE = re.compile(rf"[(\[]\s*(?:{PREFIXES})(?:[\s_‐‑–—-]?)[A-Z0-9]{{3,}}")


@dataclass
class Flag:
    location: str
    code: str
    reason: str
    context: str
    offset: int = 0
    token: str = ""
    file: str = ""
    id: str = ""


@dataclass
class Token:
    start: int
    end: int
    code: str
    tag: str | None
    variant: int
    raw: str


def iter_tokens(text: str):
    for m in TOKEN_RE.finditer(text):
        g = m.groupdict()
        for p in ("b", "n", "a"):
            if g.get(f"{p}_prefix"):
                prefix, ident = g[f"{p}_prefix"], g[f"{p}_id"]
                tag = g.get(f"{p}_tag")
                var = g.get(f"{p}_var")
                break
        code = f"{prefix.upper()}-{ident.upper()}"
        if tag is not None:
            tag = re.sub(r"[\s._]+", ".", tag.strip()).lower()
        yield Token(m.start(), m.end(), code, tag, int(var) if var else 1, m.group(0))


def _crosses(start: int, end: int, boundaries) -> bool:
    return any(start < b < end for b in boundaries)


def resolve(code: str, tag: str | None, variant: int, key) -> tuple[str | None, str | None]:
    """(replacement or None to leave the token, flag reason or None)."""
    ve = key.get(code)
    if ve is None:
        return None, "unknown-code"
    if tag is None:
        return ve.first_form(), "no-tag"
    if tag not in VALID_TAGS:
        return ve.first_form(), "bad-tag"
    variants = ve.forms.get(tag)
    if variants:
        return (variants[variant - 1] if 0 < variant <= len(variants) else variants[0]), None
    if tag == "inv":
        return ve.first_form(), None
    inflected = morph.inflect(ve.lemma, tag, ve.category) if ve.lemma else None
    if not inflected:
        return ve.first_form(), None
    # Casing from the term itself, not from an abbreviation alias (`ДЦК`) or a
    # spelling that happened to be stored first.
    return morph.copy_casing(ve.lemma, inflected), None


def suspect_reason(tag: str | None, before: str, rest: str = "", same_as=None) -> str | None:
    """Why a valid tag doesn't fit its place, or None. `before`: the text up to
    the token; `rest`: what follows it; `same_as(case)`: does that case give the
    same word (then the tag can't be wrong: `за Верхнеозёрск` nom = acc)."""
    if not tag or tag == "inv" or tag not in VALID_TAGS:
        return None
    case, plural = tag.split(".")[0], tag.endswith(".pl")

    def fits(cases) -> bool:
        return case in cases or (same_as is not None and any(
            same_as(c + (".pl" if plural else "")) for c in cases))

    m = _PREV_WORD.search(before)
    if m:
        word = morph.normalize(m.group(1))
        allowed = _ALLOWED.get(word)
        if allowed is not None:
            return None if fits(allowed) else f"«{m.group(1)}» needs {'/'.join(sorted(allowed))}"
    if case == "loc" and not fits({"nom", "gen", "dat", "acc", "ins"}):
        return "the prepositional case (loc) needs a preposition before it"
    if case != "nom" and _SENTENCE_START.search(before) and not fits({"nom"}) \
            and _needs_subject(rest):
        return "the verb after it needs a subject in the nominative"
    return None


_NEXT_WORD = re.compile(r"^[\s,«»\"“”]*([^\W\d_]+)")


def _needs_subject(rest: str) -> bool:
    """The next word is a past-tense verb agreeing with a singular masculine or
    feminine subject (`продлил`, `согласовала`): the code before it at the start of
    a sentence must be that subject. `Лютику нужно…`, `Лютика уволили` pass.
    Needs pymorphy3; without it nothing is flagged here."""
    m = _NEXT_WORD.match(rest)
    if not m or addons.get("pymorphy3") is None:
        return False
    from .morph_pymorphy import _morph
    parses = _morph().parse(m.group(1).lower())
    if not parses:
        return False
    tag = parses[0].tag
    return tag.POS == "VERB" and "past" in tag and "sing" in tag and (
        "masc" in tag or "femn" in tag)


def _continues(text: str, tok: Token, after: str) -> bool:
    """A token at the very end of a text node that goes on in the next node
    (`(LOC-4GTTQBGB` + `:loc)`): left for the cross-node pass."""
    if not after or tok.end != len(text) or tok.raw.rstrip().endswith((")", "]")):
        return False
    m = TOKEN_RE.match(text[tok.start:] + after[:40])
    return m is not None and m.end() > tok.end - tok.start


def considered_tokens(text: str, location: str, cross=None, ordinals: Counter | None = None,
                      after: str = ""):
    """Tokens a pass looks at, each with its ordinal among identical tokens of the
    location (stable between `restore --check` and `fix-tags`)."""
    for tok in iter_tokens(text):
        if cross is not None and not _crosses(tok.start, tok.end, cross):
            continue
        if cross is None and _continues(text, tok, after):
            continue
        n = 0
        if ordinals is not None:
            n = ordinals[(location, tok.raw)]
            ordinals[(location, tok.raw)] += 1
        yield tok, n


def restore_text(text: str, key, location: str, flags: list, cross=None,
                 stats: Counter | None = None, ordinals: Counter | None = None,
                 before: str = "", after: str = "") -> str:
    """Replace every token in `text`. With `cross` (node boundaries), only tokens
    that straddle a boundary are touched (the per-node pass did the rest).
    `before` / `after`: the paragraph text around this node (for context checks
    and for codes split across nodes)."""
    if not text:
        return text
    out = []
    pos = 0
    for tok, n in considered_tokens(text, location, cross, ordinals, after=after):
        replacement, reason = resolve(tok.code, tok.tag, tok.variant, key)
        context = text[max(0, tok.start - 60):tok.end + 60]
        if reason:
            flags.append(Flag(
                location=location, code=tok.code, reason=reason,
                context=context, offset=n, token=tok.raw))
        elif replacement is not None:
            why = suspect_reason(tok.tag, before + text[:tok.start], text[tok.end:] + after,
                                 same_as=lambda t, tok=tok, rep=replacement:
                                 resolve(tok.code, t, 1, key)[0] == rep)
            if why:
                flags.append(Flag(
                    location=location, code=tok.code, reason="suspect-tag",
                    context=f"{context}  [{why}]", offset=n, token=tok.raw))
        if replacement is None:
            continue
        out.append(text[pos:tok.start])
        out.append(replacement)
        pos = tok.end
        if stats is not None:
            stats["restored"] += 1
    if not out:
        return text
    out.append(text[pos:])
    return "".join(out)


def residue_flags(text: str, location: str) -> list[Flag]:
    """Code-like leftovers in restored text (garbled or cut codes): never a silent
    success."""
    out = []
    starts = {t.start for t in iter_tokens(text or "")}  # whole codes: flagged already
    i = 0
    for m in GARBLED_RE.finditer(text or ""):
        if m.start() in starts:
            continue
        i += 1
        out.append(Flag(location=location, code=m.group(0).lstrip("([ ").strip(),
                        reason="garbled-code",
                        context=text[max(0, m.start() - 60):m.end() + 60],
                        offset=i, token=m.group(0)))
    return out


def has_tokens(text: str) -> bool:
    return TOKEN_RE.search(text or "") is not None
