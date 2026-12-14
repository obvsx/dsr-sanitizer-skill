"""`python3 -m dsr_sanitizer.mcp_server`: an MCP server (stdio) exposing the sanitizer to agents.

Tools: scan, sanitize, verify, restore_check, fix_tags, restore, suggest.
Every response is agent-safe (no originals, no vault or key contents; paths
relative to the project). Paths must lie inside the project, which comes from
the paths themselves or from the DSR_PROJECT environment variable.
Needs the `mcp` add-on; the CLI and the skill work without it.
"""

import json
import os
from pathlib import Path
from typing import Any, Optional

from . import addons

MAX_BYTES = 25_000
NO_MCP = "MCP add-on not installed (`uv sync` or `pip install mcp`)"
SAFE = " Originals never leave this machine; responses hold only codes, counts and categories."


class ToolInputError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Path resolution and response size
# --------------------------------------------------------------------------- #

def _resolve(paths, must_exist: bool = True):
    from .project import ProjectError, find_project
    if isinstance(paths, str):
        paths = [paths]
    if not paths:
        raise ToolInputError("no paths given")
    env = os.environ.get("DSR_PROJECT")
    resolved = []
    for p in paths:
        path = Path(str(p)).expanduser()
        if not path.is_absolute():
            if not env:
                raise ToolInputError(
                    f"relative path '{p}' but DSR_PROJECT is not set: pass absolute paths or set "
                    f"the DSR_PROJECT environment variable to the project folder")
            path = Path(env) / path
        resolved.append(path.resolve())
    try:
        project = find_project(None, Path(env)) if env else find_project(resolved[0], None)
    except ProjectError as exc:
        raise ToolInputError(str(exc))
    root = project.root.resolve()
    for path in resolved:
        try:
            path.relative_to(root)
        except ValueError:
            raise ToolInputError("path outside the project; only files inside the project folder "
                                 "can be used")
        if path.parts and ".dsr" in path.relative_to(root).parts:
            raise ToolInputError("the .dsr/ folder is off-limits")
        if must_exist and not path.exists():
            raise ToolInputError(f"not found: {project.rel(path)}")
    return project, resolved


def _expand(project, paths):
    from .cli import UsageError, _expand as expand
    try:
        return expand(paths)
    except UsageError as exc:
        raise ToolInputError(str(exc))


def _cap(result: dict, list_key: str = "files") -> dict:
    """Keep the response under MAX_BYTES by dropping list items, with a note."""
    data = json.dumps(result, ensure_ascii=False)
    if len(data.encode("utf-8")) <= MAX_BYTES or not isinstance(result.get(list_key), list):
        return result
    items = result[list_key]
    kept = list(items)
    while kept and len(json.dumps(dict(result, **{list_key: kept}), ensure_ascii=False).encode("utf-8")) > MAX_BYTES - 200:
        kept.pop()
    out = dict(result)
    out[list_key] = kept
    out["truncated"] = f"{len(items) - len(kept)} more item(s) not shown; see .dsr/logs/ for the full run"
    return out


# --------------------------------------------------------------------------- #
# Tools (plain functions; registered with the MCP SDK in build_server)
# --------------------------------------------------------------------------- #

def _choices(skip=None, skip_categories=None, add=None, add_categories=None, categories=None):
    from .scan import Choices
    add = [str(a) for a in (add or [])]
    return Choices(skip=frozenset(str(i) for i in (skip or [])),
                   skip_categories=_cats(skip_categories, "skip_categories"),
                   add=frozenset(a for a in add if a.lower() != "all"),
                   add_all=any(a.lower() == "all" for a in add),
                   add_categories=_cats(add_categories, "add_categories"),
                   categories=_cats(categories, "categories"))


def tool_scan(paths: list[str], list: bool = False, lang: str = "en",
              skip: Optional[list[str]] = None, skip_categories: Optional[list[str]] = None,
              add: Optional[list[str]] = None, add_categories: Optional[list[str]] = None,
              categories: Optional[list[str]] = None) -> dict:
    """With `list`, each file gets `items` (id, n, category, count, source
    dictionary|auto|column; `text` only with consent) and the result gets `final_list`: the
    numbered list to show the user word for word before sanitize. `skip`/`add`/… are the
    user's switches so far (the same values go to sanitize)."""
    from .project import has_consent
    from .scan import agent_summary, default_decisions, final_list, list_id, list_items, scan_file
    choices = _choices(skip, skip_categories, add, add_categories, categories)
    project, resolved = _resolve(paths)
    files = _expand(project, resolved)
    with_text = has_consent(project.settings())
    out = []
    scans = []
    for i, f in enumerate(files, 1):
        scan = scan_file(f, project, llm_local=False)
        scans.append(scan)
        s = agent_summary(scan)
        s["file"] = i
        if list:
            s["items"] = list_items(scan, with_text)
            s["names_shown"] = with_text
        out.append(s)
    result = {"files": out}
    if list:
        # Show the full list to the user; after their yes pass it to sanitize as `confirmed`.
        result["list_id"] = list_id(scans, choices)
        text, numbers = final_list(scans, choices, lang=lang, names_shown=with_text)
        result["final_list"] = text
        for s, scan in zip(out, scans):
            sel = default_decisions(scan, choices=choices).selected_ids
            for row in s["items"]:
                row["n"] = numbers.get(row["id"])
                row["selected"] = row["id"] in sel
    return _cap(result)


def _cats(values, name):
    from .find.dictionary import CATEGORIES
    cats = [str(c).upper() for c in (values or [])]
    bad = [c for c in cats if c not in CATEGORIES]
    if bad:
        raise ToolInputError(f"unknown {name}: {bad}")
    return frozenset(cats)


def tool_sanitize(paths: list[str], mode: str = "codes", categories: Optional[list[str]] = None,
                  skip: Optional[list[str]] = None, skip_categories: Optional[list[str]] = None,
                  add: Optional[list[str]] = None,
                  add_categories: Optional[list[str]] = None,
                  confirmed: Optional[str] = None) -> dict:
    """Replaces the dictionary terms only. `confirmed`: the list_id of the scan
    (list=true) whose full list the user approved; required. `skip` (ids) / `skip_categories` leave items
    unchanged; `add` (ids, or ["all"]) / `add_categories` also replace automatically
    found items. Ids come from scan with list=true."""
    from . import report
    from .engine import Cancelled, sanitize_file
    from .scan import Choices, default_decisions, list_id, scan_file, unknown_ids
    project, resolved = _resolve(paths)
    if mode not in ("codes", "generic"):
        raise ToolInputError("mode must be 'codes' or 'generic'")
    choices = _choices(skip, skip_categories, add, add_categories, categories)
    files = _expand(project, resolved)
    scans = {f: scan_file(f, project, mode=mode, llm_local=False) for f in files}
    if confirmed != list_id(list(scans.values()), choices):
        raise ToolInputError(("confirmed is missing" if not confirmed else "the list changed since it "
                              "was shown") + ": call scan with list=true, show the user the full "
                             "list (every category, every term), wait for their yes, then pass "
                             "its list_id as confirmed")
    bad = unknown_ids(choices, {c.id for s in scans.values() for c in s.candidates})
    if bad:
        raise ToolInputError("unknown item id(s): " + ", ".join(sorted(bad))
                             + " (call scan with list=true for the current ids)")
    out, leaks = [], 0
    for f in files:
        try:
            r = sanitize_file(f, project, mode=mode, scan=scans[f], choices=choices,
                              decisions=default_decisions(scans[f], choices=choices))
        except Cancelled:
            out.append({"cancelled": True})
            continue
        j = report.agent_json(r)
        leaks += j["leaks"]
        out.append(j)
    return _cap({"files": out, "leaks": leaks, "status": "LEAKS" if leaks else "clean"})


def tool_verify(path: str) -> dict:
    from .engine import verify_file
    from .verify import LeakStats
    project, (p,) = _resolve([path])
    stats = LeakStats()
    leaks, _ = verify_file(p, project, stats=stats)
    total = sum(lk.count for lk in leaks)
    return _cap({"leaks": total, "status": "LEAKS" if total else "clean",
                 "leak_locations": [{"location": lk.location, "category": lk.category, "count": lk.count}
                                    for lk in leaks],
                 "protected_lookalikes": stats.protected}, "leak_locations")


def _key(project, key):
    from .engine import load_key
    if key:
        _, (kp,) = _resolve([key])
        return load_key(kp, project)
    return load_key(None, project)


def tool_restore_check(paths: list[str], key: Optional[str] = None) -> dict:
    from . import report
    from .engine import restore_file
    project, resolved = _resolve(paths)
    k = _key(project, key)
    flags, restorable = [], 0
    for f in _expand(project, resolved):
        r = restore_file(f, k, project=project, check=True)
        j = report.restore_json(r)
        flags += j["flags"]
        restorable += j["restored"]
    return _cap({"flags": flags, "flagged": len(flags), "restorable": restorable}, "flags")


def tool_fix_tags(path: str, fixes: list[dict]) -> dict:
    from .fixtags import FixError, fix_tags
    project, (p,) = _resolve([path])
    try:
        n = fix_tags(p, fixes)
    except FixError as exc:
        raise ToolInputError(str(exc))
    return {"fixed": n, "file": project.rel(p)}


def tool_restore(paths: list[str], key: Optional[str] = None) -> dict:
    from . import report
    from .engine import restore_file
    project, resolved = _resolve(paths)
    k = _key(project, key)
    out = []
    for f in _expand(project, resolved):
        # Outputs always go to output/: never over an input or an original.
        r = restore_file(f, k, project=project, unique_output=True, neutral_name=True)
        out.append(report.restore_json(r))
    return _cap({"files": out, "flagged": sum(o["flagged"] for o in out)})


def tool_suggest(paths: list[str], items: list[dict], approved: bool = False,
                 confirmed: Optional[str] = None) -> dict:
    """Second opinion over the files of one run. Without `approved` it only returns
    the list that would be replaced (the agent's own texts) and its `preview_id`,
    and writes nothing. With `approved` and `confirmed` = that preview_id, the items
    go into the dictionary (every file, every later run) and the files are
    sanitized again. No per-item "found" counts."""
    from . import report
    from .suggest import apply_review, preview_id, review_preview
    project, resolved = _resolve(paths if isinstance(paths, list) else [paths])
    found, codes, _ = review_preview(project, resolved, items)
    pid = preview_id(found)
    summary = {"suggested": len(items), "ignored_codes": codes}
    if not approved:
        summary.update(preview=True, preview_id=pid,
                       would_replace=[{"text": c.original, "category": c.category} for c in found],
                       notice="nothing was written; show this full list to the user and call again "
                              "with approved=true and confirmed=preview_id only after they said yes")
        return summary
    if confirmed != pid:
        raise ToolInputError("approved=true needs confirmed=<preview_id> of the list the user approved")
    summary["approved"] = len(found)
    if not found:
        return summary
    runs, added, stale = apply_review(project, resolved, found)
    summary["added_to_dictionary"] = added
    if stale:
        summary["other_outputs_to_redo"] = stale
    runs_json = [report.agent_json(r) for r in runs]
    if len(runs_json) == 1:
        summary["run"] = runs_json[0]
    else:
        summary["files"] = runs_json
    return _cap(summary)


def tool_review(path: str, highlight: bool = True) -> dict:
    """Text of a sanitized output (codes shown as [CAT]) for the second opinion;
    `highlight` marks words that still look like names and lists them."""
    from .review_text import NotSanitized, review
    project, (p,) = _resolve([path])
    try:
        result = review(p, project, highlight=highlight)
    except NotSanitized as exc:
        raise ToolInputError(str(exc))
    return _cap(result, list_key="segments")


TOOLS = [
    ("scan", tool_scan, "Count dictionary hits and detected names per category in one file. "
     "list=true adds `items` (id, n, category, count, source dictionary|auto|column; text only with "
     "the user's consent) and `final_list`: show final_list word for word, every item numbered so the "
     "user can check or uncheck each one. After any change call scan again with the user's switches "
     "(skip / add / …) and show the new final_list; sanitize only after the answer "
     "'Yes, the list is fully correct' with nothing else changed." + SAFE),
    ("sanitize", tool_sanitize,
     "Replace sensitive names with case-tagged codes (mode 'codes') or generic words (mode 'generic'); "
     "writes output/ and a key file in keys/, then runs the leak check. Replaces the dictionary terms "
     "only; pass the user's answer to the final list as skip / skip_categories / add / add_categories. "
     "Call it only after the user saw the full list and said yes; pass that scan's list_id as "
     "confirmed (required) and the same switches the scan had." + SAFE),
    ("verify", tool_verify, "Leak check of a file: counts any surviving dictionary or vault term." + SAFE),
    ("restore_check", tool_restore_check,
     "List codes that can't be restored exactly (missing or bad case tag, unknown code), with coded "
     "context, without writing anything." + SAFE),
    ("fix_tags", tool_fix_tags,
     "Apply case decisions [{id, tag}] from restore_check to the coded file." + SAFE),
    ("restore", tool_restore, "Put the originals back into a coded file; writes to output/." + SAFE),
    ("review", tool_review,
     "Read a sanitized output as plain text (codes as [ORG]) for the second opinion; highlight marks "
     "words that still look like names." + SAFE),
    ("suggest", tool_suggest,
     "Second opinion: items [{text, category, why}] that still look like real names in the sanitized "
     "output; paths = every original file of the run. Without approved=true it only returns the list "
     "it would replace and a preview_id, and writes nothing: show that list to the user. After their "
     "yes call with approved=true and confirmed=preview_id: the items go into the dictionary (all "
     "files, later runs) and the files are sanitized again." + SAFE),
]


def build_server():
    if addons.get("mcp") is None:
        raise SystemExit(NO_MCP)
    try:
        from mcp.server.mcpserver import MCPServer as Server
    except ImportError:  # mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server
    server = Server("dsr-sanitizer",
                    instructions="Sanitize documents before sharing them with an AI, and restore "
                                 "them afterwards. Never read the original files or the .dsr/ "
                                 "and keys/ folders (logs are in .dsr/logs/); work only on sanitized outputs. "
                                 "Nothing opens a page or waits for the user: ask the user in "
                                 "the chat before calling suggest with approved=true.")
    for name, fn, desc in TOOLS:
        server.add_tool(fn, name=name, description=desc)
    return server


def main() -> None:
    build_server().run()


_ = Any

if __name__ == "__main__":
    main()
