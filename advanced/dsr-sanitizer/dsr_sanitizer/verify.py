"""Leak check: no form of any replaced or dictionary term anywhere in the output.

Office files are opened as zips and every XML part (and .rels) is searched:
paragraph text joined, every other text node, and attribute values. Embedded
Office files are searched too. Text files: the decoded content. Plus the file
name. It uses the same matcher as replacement, protect list included; hits on
protected words are counted separately and are not leaks. Words that start
with a term's stem but are no form of it (`Лютиковский`, `ЛютикБанк`,
`lyutik_bank`) are listed as suspicious: a warning, not a leak.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import formats, morph, xmlutil
from .find.matcher import Matcher
from .formats.xlsx import HF_TAGS, split_header_footer
from .xmlutil import local

PARA = {"p", "si", "is"}
META_FIELDS = {"docProps/core.xml": ("creator", "lastModifiedBy"),
               "docProps/app.xml": ("Company", "Manager")}


@dataclass
class Leak:
    location: str
    category: str
    count: int


@dataclass
class LeakStats:
    protected: int = 0
    kept: int = 0
    kept_terms: set = field(default_factory=set)
    # Words derived from a term (`Лютиковский`, `ЛютикБанк`, `lyutik_bank`):
    # (location, word) pairs. Warnings for a human check, not counted as leaks.
    suspicious: list = field(default_factory=list)


_VOWEL_END = re.compile(r"[аеёиоуыэюяйьaeiouy]+$")
_WORDS = re.compile(r"[^\W\d]+")


def _stems(entries, kept) -> list[str]:
    """Normalised stems (5+ letters) of proper-noun words of the terms and aliases."""
    from .find.variants import variants_with_kind
    out = set()
    for e in entries:
        if e.term in kept:
            continue
        spellings = [e.term, *e.aliases]
        spellings += [v for v, kind in variants_with_kind(e) if kind == "translit"]
        for sp in spellings:
            words = _WORDS.findall(sp)
            if len(words) > 1 and e.category != "PER":
                words = [w for w in words[1:] if w[:1].isupper()]
            for w in words:
                stem = _VOWEL_END.sub("", morph.normalize(w))
                if len(stem) >= 5:
                    out.add(stem)
    return sorted(out, key=len, reverse=True)


def _stem_regex(matcher):
    cached = getattr(matcher, "_dsr_stem_re", False)
    if cached is not False:
        return cached
    stems = _stems(matcher.entries, getattr(matcher, "_dsr_kept", ()))
    rx = re.compile(r"(?<![^\W_])(?:" + "|".join(map(re.escape, stems)) + r")\w*") if stems else None
    matcher._dsr_stem_re = rx
    return rx


def stem_regex(matcher):
    """Words that start with a stem of a dictionary term (5+ letters), or None."""
    return _stem_regex(matcher)


def _scan_suspicious(text, matcher, location, stats, hits=None, covered=()):
    rx = _stem_regex(matcher)
    if rx is None:
        return
    norm = morph.normalize(text)
    protected = matcher.protected_spans(norm)
    keys = matcher.keys()
    for m in rx.finditer(norm):
        word = m.group(0)
        if any(a <= m.start() < b for a, b in protected):
            continue  # protected: counted elsewhere
        if word in keys:
            # A dictionary form: a leak unless the matcher already counted it here.
            if hits is not None and not any(a < m.end() and m.start() < b for a, b in covered):
                entry = matcher.entry_for_surface(word)
                if entry is not None and entry.term not in getattr(matcher, "_dsr_kept", ()):
                    hits.append((location, entry.category, text[m.start():m.end()]))
            continue
        if TOKEN_LIKE.search(text[max(0, m.start() - 12):m.end()]):
            continue
        stats.suspicious.append((location, text[m.start():m.end()]))


TOKEN_LIKE = re.compile(r"(?:PER|LOC|ORG|UNIT|ROLE|BRAND|TERM|ID)[-_][A-Z0-9]{8}")


def _scan_text(text, matcher, location, hits, stats, kept, attr=False):
    if not text:
        return
    if attr and "_" in text:
        text = text.replace("_", " ")
    found = matcher.find(text, include_protected=True)
    for m in found:
        if m.protected:
            stats.protected += 1
        elif m.entry.term in kept:
            stats.kept += 1
        else:
            hits.append((location, m.entry.category, m.surface))
    _scan_suspicious(text, matcher, location, stats, hits, [(m.start, m.end) for m in found])


def _scan_xml(data: bytes, matcher, location, hits, stats, kept):
    try:
        root = xmlutil.fromstring(data)
    except Exception:
        return

    def walk(el, in_para):
        para_here = not in_para and local(el.tag) in PARA
        if para_here:
            _scan_text("".join(el.itertext()), matcher, location, hits, stats, kept)
        inside = in_para or para_here
        if not inside:
            text = el.text
            if text and "&" in text and local(el.tag) in HF_TAGS:
                # Excel header/footer: control codes (`&CЛютик`) become spaces.
                text = "".join(" " if code else piece for code, piece in split_header_footer(text))
            _scan_text(text, matcher, location, hits, stats, kept)
        for v in el.attrib.values():
            _scan_text(v, matcher, location, hits, stats, kept, attr=True)
        for child in el:
            walk(child, inside)
            if not inside:
                _scan_text(child.tail, matcher, location, hits, stats, kept)

    walk(root, False)


def _scan_zip(blob: bytes, matcher, prefix, hits, stats, kept, meta: bool, depth=0):
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        for info in zf.infolist():
            name = info.filename
            if name.endswith("/"):
                continue
            loc = prefix + name
            if name.endswith((".xml", ".rels", ".vml")):
                data = zf.read(name)
                _scan_xml(data, matcher, loc, hits, stats, kept)
                if meta and name in META_FIELDS:
                    try:
                        root = xmlutil.fromstring(data)
                    except Exception:
                        continue
                    for el in root:
                        if local(el.tag) in META_FIELDS[name] and (el.text or "").strip():
                            hits.append((f"{loc}: {local(el.tag)}", "META", el.text.strip()))
            elif depth < 2 and name.lower().endswith((".xlsx", ".xlsm", ".docx", ".pptx")):
                inner = zf.read(name)
                if zipfile.is_zipfile(io.BytesIO(inner)):
                    chart_data = "/embeddings/" in name
                    _scan_zip(inner, matcher, loc + "!", hits, stats, kept,
                              meta=meta and chart_data and _is_chart_data(zf, name), depth=depth + 1)


def _is_chart_data(zf: zipfile.ZipFile, name: str) -> bool:
    base = name.rsplit("/", 1)[-1]
    for n in zf.namelist():
        if "/charts/_rels/" in n and n.endswith(".rels"):
            if base.encode() in zf.read(n):
                return True
    return False


def leak_check(path: Path, matcher: Matcher, kept=(), stats: LeakStats | None = None,
               check_meta: bool = True) -> tuple[list[Leak], list[tuple[str, str]]]:
    """Leaks per location and category (no surfaces), plus (location, surface)
    pairs for the local log only. `kept`: terms the user chose to keep."""
    path = Path(path)
    stats = stats if stats is not None else LeakStats()
    kept = set(kept)
    matcher._dsr_kept = kept
    hits: list[tuple[str, str, str]] = []
    kind = formats.kind_of(path)
    if kind == "text":
        from .formats.text import decode
        text, _, _ = decode(path.read_bytes())
        _scan_text(text, matcher, "file", hits, stats, kept)
    else:
        _scan_zip(path.read_bytes(), matcher, "", hits, stats, kept, meta=check_meta)
    _scan_text(path.stem, matcher, "file name", hits, stats, kept)
    grouped: dict[tuple[str, str], int] = {}
    for loc, cat, _ in hits:
        grouped[(loc, cat)] = grouped.get((loc, cat), 0) + 1
    leaks = [Leak(loc, cat, n) for (loc, cat), n in grouped.items()]
    return leaks, [(loc, surface) for loc, _, surface in hits]
