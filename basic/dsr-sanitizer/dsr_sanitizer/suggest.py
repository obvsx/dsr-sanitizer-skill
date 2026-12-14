"""LLM help that comes back from the agent (spec §7.3a layers 2 and 3).

- `--from-review`: the agent read the *sanitized* output and lists what still
  looks like a real name: `[{"text", "category", "why"}]`. Each text is looked
  up in the original document; items not found there (hallucinated) are
  dropped and counted. Entries whose text is a code are ignored.
- `--variants`: the agent's model suggested variants of dictionary terms:
  `[{"term", "variant", "why"}]` (only after `python3 -m dsr_sanitizer consent llm-variants`).
"""

from __future__ import annotations

from pathlib import Path

from . import morph
from .find.candidate import Candidate
from .find.dictionary import CATEGORIES
from .restore import TOKEN_RE
from .scan import document_segments, variant_candidates


def review_candidates(items: list[dict], original: Path) -> tuple[list[Candidate], int, int]:
    """(candidates found in the original, dropped as not found, ignored codes)."""
    segments = document_segments(Path(original))
    haystack = "\n".join(morph.normalize(t) for _, t in segments)
    found, dropped, codes = [], 0, 0
    seen = set()
    for it in items:
        if not isinstance(it, dict):
            dropped += 1
            continue
        text = " ".join(str(it.get("text", "")).split())
        if not text:
            dropped += 1
            continue
        if TOKEN_RE.fullmatch(text) or TOKEN_RE.search(text):
            codes += 1
            continue
        cat = str(it.get("category", "TERM")).upper()
        if cat not in CATEGORIES:
            cat = "TERM"
        key = morph.normalize(text)
        if key not in haystack:
            dropped += 1
            continue
        if key in seen:
            continue
        seen.add(key)
        found.append(Candidate.make(text, cat, "llm", example="", selected=False, kind="second-opinion"))
    return found, dropped, codes


def variant_items(items: list[dict], dictionary) -> list[Candidate]:
    return variant_candidates([i for i in items if isinstance(i, dict)], dictionary)


# --------------------------------------------------------------------------- #
# Second opinion over one run (one or several files)
# --------------------------------------------------------------------------- #

def preview_id(found) -> str:
    """Fingerprint of the `would_replace` list the user saw; `--yes` needs it back."""
    import hashlib
    h = hashlib.sha1()
    for c in sorted(found, key=lambda c: c.id):
        h.update(f"{c.id}|".encode())
    return h.hexdigest()[:10]


def review_preview(project, paths, items, mode=None):
    """(found candidates across all files, ignored codes, scans per file)."""
    from .scan import scan_file
    found: dict = {}
    codes = 0
    scans = {}
    for p in paths:
        cands, _dropped, n_codes = review_candidates(items, p)
        codes = max(codes, n_codes)
        scan = scan_file(p, project, mode=mode, extra=cands, llm_local=False)
        scans[p] = scan
        ids = {c.id for c in cands}
        for c in scan.candidates:
            if c.id in ids:
                found.setdefault(c.id, c)
    return list(found.values()), codes, scans


def apply_review(project, paths, found, mode=None):
    """The user approved `found`: add them to the dictionary (so every later run and
    every file of the project hides them too), then sanitize each of `paths` again
    with its last choices. Returns (runs, added to dictionary, other outputs that
    still hold an approved item)."""
    from .engine import rerun_decisions, sanitize_file
    from .find.dictionary import add_entries, create_dictionary
    from .scan import scan_file
    rows = [{"term": c.original, "parent": c.parent} if c.parent
            else {"term": c.original, "category": c.category} for c in found]
    if not project.dictionary_path.exists():
        create_dictionary(project.dictionary_path, [])
    added = add_entries(project.dictionary_path, rows)
    runs = []
    for p in paths:
        scan = scan_file(p, project, mode=mode, llm_local=False)
        decisions = rerun_decisions(project, scan, set())
        runs.append(sanitize_file(p, project, mode=mode, decisions=decisions, scan=scan))
    return runs, added, stale_outputs(project, found, {r.output.resolve() for r in runs})


def stale_outputs(project, found, skip=()) -> list[str]:
    """Sanitized outputs in output/ (other than `skip`) where an approved item is
    still visible: their names (coded, safe to show) so the agent offers a re-run."""
    from .find.dictionary import Dictionary, Entry
    from .find.matcher import Matcher
    from .verify import leak_check
    entries = [Entry(term=c.original, category=c.category) for c in found]
    if not entries or not project.output.is_dir():
        return []
    matcher = Matcher(Dictionary(entries=entries), entries)
    out = []
    for f in sorted(project.output.iterdir()):
        if not f.is_file() or f.resolve() in skip or " (sntzd" not in f.name:
            continue
        try:
            leaks, _ = leak_check(f, matcher, check_meta=False)
        except Exception:
            continue
        if sum(lk.count for lk in leaks):
            out.append(f.name)
    return out
