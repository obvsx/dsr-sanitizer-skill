"""Reports: a human summary for the terminal, and an agent-safe JSON.

The JSON never holds an original term, a vault surface or a key-file cell:
only paths of coded files, counts, codes, categories, the leak count and
locations, and flags (whose context is coded text).
"""

from __future__ import annotations

from pathlib import Path

from . import addons
from .engine import GENERIC_NOTICE, NO_CODES, RestoreResult, RunResult
from .launcher import cmd
from .media import warning_lines


def _rel(project, path) -> str | None:
    if path is None:
        return None
    if project is not None:
        return project.rel(path)
    return Path(path).name


def agent_json(result) -> dict:
    if isinstance(result, RestoreResult):
        return restore_json(result)
    r: RunResult = result
    p = r.project
    return {
        "output": _rel(p, r.output),
        "key_file": _rel(p, r.key_file),
        "mode": r.mode,
        "restorable": r.mode == "codes",
        "replacements": dict(sorted(r.counts.items())),
        "total": r.total,
        "codes": list(r.codes),
        "leaks": r.leak_count,
        "status": "LEAKS" if r.leak_count else "clean",
        "leak_locations": [{"location": lk.location, "category": lk.category, "count": lk.count}
                           for lk in r.leaks],
        "suspicious_words": len(r.suspicious),
        "suspicious_locations": sorted({loc for loc, _ in r.suspicious}),
        "kept_by_choice": r.kept,
        "protected_lookalikes": r.protected,
        "auto_detected": dict(sorted(r.auto_detected.items())),
        "possible_leaks_not_replaced": dict(sorted(r.possible_leaks.items())),
        "auto_found_not_replaced": dict(sorted(r.auto_not_replaced.items())),
        "skipped_by_choice": r.skipped_items,
        "check_agreement": len(r.agreement),
        "agreement_locations": sorted({loc for loc, _ in r.agreement}),
        "exact_form_only_terms": r.exact_only,
        "nothing_to_replace": r.nothing_to_replace,
        "ai_instruction": cmd("prompt <output>") if r.mode == "codes" else None,
        "images": r.media.images,
        "embedded_objects": r.media.embedded,
        "macros": r.media.macros,
        "images_warning": warning_lines(r.media),
        "metadata_cleared": list(r.scrubbed),
        "notices": [n for n in r.notices],
        "backends": addons.backends_line(),
    }


def restore_json(r: RestoreResult) -> dict:
    p = r.project
    out = {
        "output": _rel(p, r.output) if r.output else None,
        "restored": r.restored,
        "flagged": len(r.flags),
        "flags": [{"id": f.id, "file": f.file, "location": f.location, "code": f.code,
                   "reason": f.reason, "context": f.context} for f in r.flags],
    }
    if r.no_codes:
        out["notice"] = NO_CODES
    if r.comparison:
        out["comparison"] = r.comparison
    return out


def human(r: RunResult) -> str:
    p = r.project
    lines = [f"Sanitized: {r.input.name} → {_rel(p, r.output)}", f"Mode: {r.mode}"]
    if r.nothing_to_replace and not r.total:
        lines.append("Nothing to replace.")
    if r.counts:
        lines.append("Replacements: " + " · ".join(f"{k} {v}" for k, v in sorted(r.counts.items()))
                     + f" (total {r.total})")
    if r.auto_detected:
        lines.append("Found automatically and replaced (you added them): " +
                     " · ".join(f"{k} {v}" for k, v in sorted(r.auto_detected.items())))
    if r.possible_leaks:
        lines.append("Found automatically, not replaced (add them with --add): " +
                     " · ".join(f"{k} {v}" for k, v in sorted(r.possible_leaks.items())))
    if r.skipped_items:
        lines.append(f"Dictionary items left unchanged by your choice: {r.skipped_items}")
    if r.kept:
        lines.append(f"Kept by your choice: {r.kept}")
    if r.leak_count:
        where = ", ".join(f"{lk.location} ({lk.category} {lk.count})" for lk in r.leaks[:6])
        lines.append(f"LEAK CHECK: {r.leak_count} LEAKS — the output is written but marked LEAKS. "
                     f"Found in: {where}. See the log for details.")
    else:
        lines.append("Leak check: 0 leaks")
    if r.suspicious:
        where = ", ".join(sorted({loc for loc, _ in r.suspicious})[:6])
        lines.append(f"Check by hand: {len(r.suspicious)} word(s) derived from dictionary terms "
                     f"(e.g. an adjective or a compound; not counted as leaks) in: {where}. "
                     f"See the log.")
    if r.protected:
        lines.append(f"Protected look-alikes (not leaks): {r.protected}")
    if r.agreement:
        lines.append(f"Check agreement: {len(r.agreement)} places")
    if r.scrubbed:
        lines.append("Metadata cleared: " + ", ".join(r.scrubbed))
    lines += warning_lines(r.media)
    for n in r.notices:
        if n != GENERIC_NOTICE:
            lines.append(f"Note: {n}")
    lines.append(addons.backends_line())
    if r.log:
        lines.append(f"Log: {_rel(p, r.log)}")
    if r.mode == "generic":
        lines.append(GENERIC_NOTICE)
    elif r.key_file:
        lines.append(f"Key file: {_rel(p, r.key_file)} — keep it, do not send it with the document.")
        lines.append(f'Tell the AI how to treat the codes: paste the output of {cmd('prompt')} "{_rel(p, r.output)}"')
    return "\n".join(lines)


def human_restore(r: RestoreResult, check: bool = False) -> str:
    p = r.project
    lines = []
    if r.no_codes:
        lines.append(NO_CODES.capitalize())
    if check:
        lines.append(f"Check: {r.restored} code(s) restorable, {len(r.flags)} flagged (nothing written)")
    else:
        lines.append(f"Restored: {r.input.name} → {_rel(p, r.output)} ({r.restored} codes)")
    for f in r.flags:
        why = ""
        if f.reason == "suspect-tag" and f.context.endswith("]"):
            why = " — " + f.context[f.context.rfind("[") + 1:-1]
        lines.append(f"  [{f.reason}] {f.location} {f.code} (id {f.id}){why}")
    if any(f.reason in ("suspect-tag", "garbled-code") for f in r.flags):
        lines.append("  Check these places in the restored file; fix a case tag with "
                     f"`{cmd('fix-tags')}` and restore again.")
    if r.comparison:
        lines.append(f"Compared with the original: {r.comparison}")
    return "\n".join(lines)
