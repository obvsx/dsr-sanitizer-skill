"""`dsr review OUTPUT`: the text of a sanitized output for the second opinion.

Codes are replaced by their category (`[ORG]`), so the agent reads plain text
without unpacking the file itself. With `highlight`, words that still look like
names are marked `⟦…⟧` and listed with a hint. Only sanitized outputs are read:
a file must carry the ` (sntzd)` mark or be an output recorded in the vault.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import formats, morph
from .project import Project
from .restore import TOKEN_RE

OPEN, CLOSE = "⟦", "⟧"
_MID_CAPS = re.compile(r"(?<=[a-zа-яё0-9,;:»\")\]] )([А-ЯЁ][а-яё]+(?:[ -][А-ЯЁ][а-яё]+){0,3})(?![\w-])")


_GLUED_BEFORE = re.compile(r"(?<![^\W\d_])([^\W\d_]{2,})$")
_GLUED_AFTER = re.compile(r"(?:[.\-]|[ \t](?=[A-ZА-ЯЁ]))?([^\W\d_]{2,})(?![^\W\d_])")


class NotSanitized(ValueError):
    pass


def check_sanitized(path: Path, project: Project | None) -> None:
    if " (sntzd" in path.name:
        return
    if project is not None and project.vault_path.exists():
        from .scan import file_sha256
        from .vault import Vault
        sha = file_sha256(path)
        if any(d.get("sha256_out") == sha for d in Vault.load(project.vault_path).documents):
            return
    raise NotSanitized(f"{path.name} is not a sanitized output (no ' (sntzd)' in the name, not in "
                       f"the vault); review reads sanitized outputs only")


def _category(m: re.Match) -> str:
    return (m.group("b_prefix") or m.group("n_prefix") or m.group("a_prefix") or "CODE").upper()


def _suspects(text: str, masked: str, leak_matcher, stem_rx) -> list[tuple[int, int, str, str]]:
    """(start, end, text, hint) on the masked text (codes are spaces)."""
    from .find import detect
    from .find.patterns import find_patterns, is_generic
    from .find.roots import (STOP_WORDS, _C_CAMEL, _C_CAPS, _C_LATIN, _C_LEGAL, _C_MARK,
                             _QUOTED_RE, person_names)
    out: list[tuple[int, int, str, str]] = []
    if leak_matcher is not None:
        for m in leak_matcher.find(masked):
            out.append((m.start, m.end, masked[m.start:m.end], "dictionary term still visible"))
    if stem_rx is not None:
        norm = morph.normalize(masked)
        for m in stem_rx.finditer(norm):
            out.append((m.start(), m.end(), masked[m.start():m.end()], "derived from a dictionary term"))
    for s, e, _ in person_names(masked):
        out.append((s, e, masked[s:e], "person name"))
    for rx, hint in ((_C_LEGAL, "company"), (_C_MARK, "brand mark"), (_C_CAMEL, "brand-like"),
                     (_C_LATIN, "Latin name"), (_C_CAPS, "abbreviation")):
        for m in rx.finditer(masked):
            g = 1 if rx in (_C_MARK, _C_CAMEL, _C_LATIN, _C_CAPS) else 0
            out.append((m.start(g), m.end(g), m.group(g), hint))
    for m in _QUOTED_RE.finditer(masked):
        inner = m.group(1).strip()
        if inner and (inner[0].isupper() or morph.is_latin(inner)):
            out.append((m.start(1), m.end(1), m.group(1), "quoted name"))
    for c in find_patterns(masked):
        i = masked.find(c.original)
        if i >= 0:
            out.append((i, i + len(c.original), c.original, "contact" if c.category == "PER" else "name"))
    for m in _MID_CAPS.finditer(masked):
        w = m.group(1)
        if " " not in w and detect.is_common_word(w):
            continue
        out.append((m.start(1), m.end(1), w, "capitalised mid-sentence"))
    if detect.available():
        for c in detect.find_names(masked, "", None, None):
            i = masked.find(c.original)
            if i >= 0:
                out.append((i, i + len(c.original), c.original, f"name detection: {c.category}"))
    # Drop ordinary words, generic words and overlaps (the first, longest wins).
    keep: list[tuple[int, int, str, str]] = []
    for s, e, t, hint in sorted(out, key=lambda x: (x[0], -(x[1] - x[0]))):
        t = " ".join(t.split())
        k = morph.normalize(t)
        if not t.strip() or k in STOP_WORDS or is_generic(t):
            continue
        if any(a < e and s < b for a, b, _, _ in keep):
            continue
        keep.append((s, e, t, hint))
    return keep


def review(path: Path, project: Project | None, keep_codes: bool = False,
           highlight: bool = False) -> dict:
    path = Path(path)
    check_sanitized(path, project)
    fmt = formats.for_path(path)
    doc = fmt.load(path)
    segments = list(fmt.texts(doc)) + [("file name", path.stem)]
    leak_matcher = stem_rx = None
    if highlight and project is not None:
        from .find.dictionary import Dictionary, Entry
        from .find.matcher import Matcher
        from .vault import Vault
        from .verify import stem_regex
        d = project.dictionary()
        entries = list(d.entries)
        if project.vault_path.exists():
            terms = {e.term for e in entries}
            for ve in Vault.load(project.vault_path).entries:
                if ve.lemma and ve.lemma not in terms:
                    entries.append(Entry(term=ve.lemma, category=ve.category))
        if entries:
            leak_matcher = Matcher(Dictionary(entries=entries, protect=d.protect), entries)
            stem_rx = stem_regex(leak_matcher)
    out_segments = []
    found: dict[str, dict] = {}
    n_codes = 0
    for loc, text in segments:
        if not text or not text.strip():
            continue
        codes = list(TOKEN_RE.finditer(text))
        n_codes += len(codes)
        masked = text
        for m in codes:
            masked = masked[:m.start()] + " " * (m.end() - m.start()) + masked[m.end():]
        marks = _suspects(text, masked, leak_matcher, stem_rx) if highlight else []
        if highlight:
            # A word glued to a code (`Сбер(BRAND-…)`, `(BRAND-…)Пэй`): maybe a second brand
            # or a telling product part.
            for m in codes:
                for g in (_GLUED_BEFORE.search(text, 0, m.start()), _GLUED_AFTER.match(text, m.end())):
                    if g and not any(a < g.end(1) and g.start(1) < b for a, b, _, _ in marks) \
                            and not any(c.start() <= g.start(1) < c.end() for c in codes):
                        marks.append((g.start(1), g.end(1), g.group(1), "glued to a code"))
            marks.sort()
        for s, e, t, hint in marks:
            row = found.setdefault(morph.normalize(t), {"text": t, "hint": hint, "count": 0,
                                                        "first_location": loc})
            row["count"] += 1
        # Rebuild: codes → [CAT] (or kept), suspects wrapped in ⟦ ⟧.
        edits = [(m.start(), m.end(), m.group(0) if keep_codes else f"[{_category(m)}]")
                 for m in codes]
        edits += [(s, s, OPEN) for s, _, _, _ in marks] + [(e, e, CLOSE) for _, e, _, _ in marks]
        edits.sort(key=lambda x: (x[0], x[1] - x[0], x[2] == OPEN))
        buf, pos = [], 0
        for s, e, rep in edits:
            if s < pos:
                continue
            buf.append(text[pos:s])
            buf.append(rep)
            pos = e
        buf.append(text[pos:])
        out_segments.append({"location": loc, "text": "".join(buf)})
    suspicious = sorted(found.values(), key=lambda r: (-r["count"], r["text"]))
    return {"file": path.name, "codes": n_codes, "segments": out_segments,
            **({"suspicious": suspicious} if highlight else {})}


def render(result: dict) -> str:
    lines, last = [], None
    for seg in result["segments"]:
        # One header per part (`body`, `sheet Бюджет`), not per paragraph (`body:3`).
        part = seg["location"].rsplit(":", 1)[0] if re.search(r":\d+$", seg["location"]) \
            else seg["location"]
        if part != last:
            lines.append(f"\n## {part}")
            last = part
        lines.append(seg["text"])
    if "suspicious" in result:
        lines.append("\n## Looks like a name (check each; " + OPEN + "…" + CLOSE + " in the text)")
        if not result["suspicious"]:
            lines.append("  none")
        for r in result["suspicious"]:
            lines.append(f"  {r['text']} ×{r['count']} — {r['hint']} (first: {r['first_location']})")
    return "\n".join(lines).lstrip("\n") + "\n"

