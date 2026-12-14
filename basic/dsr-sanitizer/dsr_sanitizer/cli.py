"""`dsr` command line.

Exit codes: 0 ok · 2 usage/config error · 3 leaks found · 4 restore left flags ·
1 cancelled (only when a caller passes its own `review=` callback to the engine).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, addons, formats
from .launcher import cmd, command

EXIT_OK, EXIT_CANCELLED, EXIT_USAGE, EXIT_LEAKS, EXIT_FLAGS = 0, 1, 2, 3, 4
SKIP_DIRS = {".dsr", "output", "keys", "logs", "processed", "failed", ".git"}


class UsageError(Exception):
    pass


def _file_errors():
    from .engine import DsrError
    from .formats.ooxml import FormatError
    from .xmlutil import XMLError
    return (FormatError, XMLError, DsrError, UnicodeError, OSError)


def _safe_error(exc, path, with_name: bool = True) -> str:
    """Error text for output: the message, never a traceback. Without the name
    (agent JSON: the original file name may hold real names)."""
    msg = str(exc) or exc.__class__.__name__
    if not with_name:
        return msg.replace(path.name + ": ", "").replace(path.name, "the file")
    return msg if path.name in msg else f"{path.name}: {msg}"


def _print_json(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=1))


def _expand(paths) -> list[Path]:
    out = []
    for p in paths:
        p = Path(p).expanduser()
        if p.is_dir():
            for f in sorted(p.rglob("*")):
                if any(part in SKIP_DIRS or part.startswith(".") for part in f.relative_to(p).parts[:-1]):
                    continue
                if f.is_file() and f.suffix.lower() in formats.SUPPORTED and \
                        not f.name.startswith(("~$", ".")):
                    out.append(f)
        elif p.exists():
            out.append(p)
        else:
            raise UsageError(f"not found: {p}")
    if not out:
        raise UsageError("no supported files found (" + " ".join(formats.SUPPORTED) + ")")
    return out


INLINE_JSON_START = ("[", "{")
SELF_DELETING_SUFFIX = ".dsr.json"


def _read_json(source):
    """JSON given as the argument itself (`'[{"term": …}]'`), from stdin for `-`, or from a file.

    Agents pass the JSON as the argument: no heredoc, no inline script, no temporary file. Where a
    harness refuses that, the agent writes `<name>.dsr.json` in the system temp folder; such a
    file is deleted once it has been read, so nothing is left behind."""
    text = str(source)
    if text == "-":
        return json.loads(sys.stdin.read())
    if text.lstrip().startswith(INLINE_JSON_START):
        return json.loads(text)
    path = Path(text)
    data = json.loads(path.read_text(encoding="utf-8"))
    if path.name.endswith(SELF_DELETING_SUFFIX):
        path.unlink(missing_ok=True)
    return data


def _project(paths, explicit):
    from .project import find_project
    start = Path(paths[0]) if paths else None
    return find_project(start, Path(explicit) if explicit else None)


def _categories(value):
    if not value:
        return None
    from .find.dictionary import CATEGORIES
    cats = [c.strip().upper() for c in value.split(",") if c.strip()]
    bad = [c for c in cats if c not in CATEGORIES]
    if bad:
        raise UsageError(f"unknown categories: {', '.join(bad)} (use {' '.join(CATEGORIES)})")
    return cats


def _ids(value) -> list[str]:
    return [i.strip() for i in (value or "").split(",") if i.strip()]


def _choices(args):
    """The user's answer to the final list (`--skip`, `--skip-categories`, `--add`,
    `--add-categories`, `--categories`) as a `Choices`."""
    from .scan import Choices
    add = _ids(getattr(args, "add", None))
    add_all = any(a.lower() == "all" for a in add)
    return Choices(skip=frozenset(_ids(getattr(args, "skip", None))),
                   skip_categories=frozenset(_categories(getattr(args, "skip_categories", None)) or ()),
                   add=frozenset(a for a in add if a.lower() != "all"), add_all=add_all,
                   add_categories=frozenset(_categories(getattr(args, "add_categories", None)) or ()),
                   categories=frozenset(_categories(getattr(args, "categories", None)) or ()))


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def cmd_init(args) -> int:
    from .project import V1_RULES, init_project
    root = Path(args.dir or ".")
    import_v1 = args.import_v1
    v1 = root.expanduser().resolve() / V1_RULES
    if v1.exists() and not import_v1 and not args.no_import and sys.stdin.isatty():
        answer = input(f"Found v1 rules at {V1_RULES}. Import them as the dictionary? [y/N] ")
        import_v1 = answer.strip().lower() in ("y", "yes", "д", "да")
    project, notices = init_project(root, import_v1=import_v1)
    print(f"Project ready: {project.root}")
    print(f"  dictionary: {project.rel(project.dictionary_path)}")
    print("  folders: input-sanitize/ input-restore/ output/ keys/ (logs in .dsr/logs/)")
    for n in notices:
        print(f"  {n}")
    return EXIT_OK


def cmd_scan(args) -> int:
    from .project import has_consent
    from .scan import (agent_summary, default_decisions, final_list, is_auto, list_id, list_items,
                       scan_file, uncovered_json, unknown_ids)
    files = _expand(args.paths)
    choices = _choices(args)
    project = _project(files, args.project)
    # Root-like words not covered yet: names only when the agent may see them.
    with_words = has_consent(project.settings()) or not args.json
    results = []
    errors: list[dict] = []
    for i, f in enumerate(files, 1):
        try:
            s = scan_file(f, project)
        except _file_errors() as exc:
            if len(files) == 1:
                raise
            # One unreadable file (encrypted, corrupt) is skipped, as sanitize skips it.
            errors.append({"file": f"file {i}", "error": _safe_error(exc, f, with_name=False)})
            continue
        summary = agent_summary(s)
        summary["file"] = project.rel(f) if args.json is False else f"file {len(results) + 1}"
        summary["uncovered"] = uncovered_json(s, with_words)
        if args.list:
            # The final list: names only when the agent may see them.
            summary["items"] = list_items(s, with_words)
            summary["names_shown"] = with_words
        results.append((f, s, summary))
    scans = [r[1] for r in results]
    lid = list_id(scans, choices)
    final = numbers = None
    if args.list:
        known = {c.id for s in scans for c in s.candidates}
        bad = unknown_ids(choices, known)
        if bad:
            raise UsageError("unknown item id(s): " + ", ".join(sorted(bad)))
        final, numbers = final_list(scans, choices, lang=args.lang, names_shown=with_words)
        for _, s, summary in results:
            sel = default_decisions(s, choices=choices).selected_ids
            for row in summary["items"]:
                row["n"] = numbers.get(row["id"])
                row["selected"] = row["id"] in sel
    if args.json:
        out = [r[2] for r in results]
        if args.list:
            # Show the full list to the user; after their yes, pass this to sanitize --confirmed.
            if len(out) == 1 and not errors:
                out[0]["list_id"] = lid
                out[0]["final_list"] = final
            else:
                out = {"files": out, "list_id": lid, "final_list": final}
        if isinstance(out, list):
            out = out[0] if len(out) == 1 and not errors else {"files": out}
        if errors:
            out["errors"] = errors
        _print_json(out)
    else:
        for f, s, summary in results:
            print(f"{f.name}: {summary['candidates']} candidates")
            for c in s.candidates:
                print(f"  {c.id} [{c.category}] {c.original} ×{c.count} ({c.source}"
                      f"{', not replaced unless added' if is_auto(c) else ''})")
            unc = summary["uncovered"]
            if unc["count"]:
                words = ", ".join(f"{w['word']} ×{w['count']}" for w in unc.get("words", []))
                print(f"  Not covered yet: {words or unc['count']}")
            for line in summary["images_warning"]:
                print(f"  {line}")
        if args.list:
            print()
            print(final)
            print()
            print(f"List id: {lid} (sanitize --confirmed {lid}, with the same --skip/--add)")
    return EXIT_OK


def cmd_sanitize(args) -> int:
    from . import report
    from .engine import Cancelled, sanitize_file
    from .media import MediaCount, warning_lines
    files = _expand(args.paths)
    from .scan import default_decisions, scan_file, unknown_ids
    project = _project(files, args.project)
    choices = _choices(args)
    if args.output and len(files) > 1 and not Path(args.output).is_dir():
        raise UsageError("-o must be a folder when sanitizing several files")
    results = []
    errors: list[dict] = []
    # Scan first: unknown ids stop the run before anything is written.
    scans: dict = {}
    for i, f in enumerate(files, 1):
        try:
            scans[f] = scan_file(f, project, mode=args.mode)
        except _file_errors() as exc:
            if len(files) == 1:
                raise
            errors.append({"file": f"file {i}", "error": _safe_error(exc, f, with_name=False)})
            if not args.json:
                print(f"dsr: skipped — {_safe_error(exc, f)}", file=sys.stderr)
    known = {c.id for s in scans.values() for c in s.candidates}
    bad = unknown_ids(choices, known)
    if bad:
        raise UsageError("unknown item id(s): " + ", ".join(sorted(bad))
                         + f" (run {cmd('scan')} \"<file>\" --json --list for the current ids)")
    from .scan import list_id
    if args.json or args.confirmed:
        # An agent may replace only after the user saw the full final list and said yes.
        current = list_id(list(scans.values()), choices)
        if args.confirmed != current:
            what = "no --confirmed" if not args.confirmed else "the list changed since it was shown"
            raise UsageError(f"{what}: show the user the full final list first "
                             f"({cmd('scan')} \"<file>\" --json --list: every category and every "
                             f"term), wait for their explicit yes, then run sanitize with "
                             f"--confirmed <list_id> from that scan")
    for i, f in enumerate(files, 1):
        if f not in scans:
            continue
        try:
            r = sanitize_file(f, project, out=Path(args.output) if args.output else None,
                              mode=args.mode, scan=scans[f],
                              decisions=default_decisions(scans[f], choices=choices),
                              choices=choices, keep_metadata=args.keep_metadata)
        except Cancelled as exc:
            if args.json:
                _print_json({"cancelled": True, "message": str(exc)})
            else:
                print(str(exc), file=sys.stderr)
            return EXIT_CANCELLED
        except _file_errors() as exc:
            if len(files) == 1:
                raise
            # One unreadable file (encrypted, corrupt) never stops a folder run.
            errors.append({"file": f"file {i}", "error": _safe_error(exc, f, with_name=False)})
            if not args.json:
                print(f"dsr: skipped — {_safe_error(exc, f)}", file=sys.stderr)
            continue
        results.append(r)
    leaks = sum(r.leak_count for r in results)
    if args.json:
        out = [report.agent_json(r) for r in results]
        if len(out) == 1 and not errors:
            _print_json(out[0])
        else:
            total = MediaCount()
            for r in results:
                total = total.add(r.media)
            _print_json({"files": out, "leaks": leaks,
                         "images": total.images, "embedded_objects": total.embedded,
                         "images_warning": warning_lines(total, scope="THESE FILES"),
                         **({"errors": errors} if errors else {})})
    else:
        for r in results:
            print(report.human(r))
            print()
        if len(results) > 1 or errors:
            total = MediaCount()
            for r in results:
                total = total.add(r.media)
            print(f"{len(results)} files · {sum(r.total for r in results)} replacements · {leaks} leaks"
                  + (f" · {len(errors)} not processed (see above)" if errors else ""))
            for line in warning_lines(total, scope="THESE FILES"):
                print(line)
    if leaks:
        return EXIT_LEAKS
    return EXIT_USAGE if errors else EXIT_OK


def cmd_restore(args) -> int:
    from . import report
    from .engine import load_key, restore_file
    from .project import ProjectError
    if args.paths == ["-"]:
        return _restore_stdin(args)
    files = _expand(args.paths)
    project = None
    try:
        project = _project(files, args.project)
    except ProjectError:
        if not args.key:
            raise
    key = load_key(Path(args.key) if args.key else None, project)
    results = []
    for f in files:
        results.append(restore_file(f, key, out=Path(args.output) if args.output else None,
                                    project=project, check=args.check,
                                    verify_against=Path(args.verify_against) if args.verify_against else None,
                                    neutral_name=args.json))
    flags = sum(len(r.flags) for r in results)
    if args.json:
        out = [report.restore_json(r) for r in results]
        if args.check:
            _print_json({"flags": [fl for o in out for fl in o["flags"]],
                         "restorable": sum(o["restored"] for o in out),
                         **({"notice": out[0]["notice"]} if len(out) == 1 and "notice" in out[0] else {})})
        else:
            _print_json(out[0] if len(out) == 1 else {"files": out})
    else:
        for r in results:
            print(report.human_restore(r, check=args.check))
    differing = sum(r.differing for r in results)
    if flags:
        return EXIT_FLAGS
    if differing:
        return EXIT_FLAGS
    return EXIT_OK


def _restore_stdin(args) -> int:
    """`python3 -m dsr_sanitizer restore -`: pasted text on stdin → restored text on stdout. Flags go to
    stderr (or into the JSON with --json). Nothing is written to disk."""
    from collections import Counter

    from .engine import assign_flag_ids, load_key
    from .project import ProjectError
    from .restore import residue_flags, restore_text
    project = None
    try:
        project = _project([Path.cwd()], args.project)
    except ProjectError:
        if not args.key:
            raise
    key = load_key(Path(args.key) if args.key else None, project)
    data = sys.stdin.buffer.read()
    from .formats.text import decode
    text, _, _ = decode(data)
    flags: list = []
    stats: Counter = Counter()
    out = restore_text(text, key, "stdin", flags, stats=stats, ordinals=Counter())
    flags += residue_flags(out, "stdin")
    assign_flag_ids(flags, "stdin")
    if args.json:
        _print_json({"restored": stats["restored"], "flagged": len(flags),
                     "flags": [{"id": f.id, "location": f.location, "code": f.code,
                                "reason": f.reason, "context": f.context} for f in flags]})
        if not args.check:
            print("dsr: --json with stdin reports the flags only; run without --json for the "
                  "restored text", file=sys.stderr)
    elif args.check:
        print(f"Check: {stats['restored']} code(s) restorable, {len(flags)} flagged")
        for f in flags:
            print(f"  [{f.reason}] {f.code}: {f.context}")
    else:
        sys.stdout.write(out)
        sys.stdout.flush()
        for f in flags:
            print(f"dsr: [{f.reason}] {f.code}: {' '.join(f.context.split())}", file=sys.stderr)
    return EXIT_FLAGS if flags else EXIT_OK


def cmd_prompt(args) -> int:
    """Print the instruction for the AI (and a legend of the file's codes)."""
    from .prompt import build
    path = Path(args.file) if args.file else None
    key = None
    if path is not None:
        if not path.is_file():
            raise UsageError(f"not found: {path}")
        from .engine import load_key
        from .project import ProjectError
        try:
            key = load_key(None, _project([path], args.project))
        except ProjectError:
            key = None
    print(build(path, key, english=args.en))
    return EXIT_OK


def cmd_review(args) -> int:
    """Text of a sanitized output for the second opinion: codes shown as [CAT]."""
    from .project import ProjectError
    from .review_text import NotSanitized, render, review
    path = Path(args.file)
    if not path.is_file():
        raise UsageError(f"not found: {path}")
    try:
        project = _project([path], args.project)
    except ProjectError:
        project = None
    try:
        result = review(path, project, keep_codes=args.keep_codes, highlight=args.highlight)
    except NotSanitized as exc:
        raise UsageError(str(exc))
    if args.json:
        _print_json(result)
    else:
        sys.stdout.write(render(result))
    return EXIT_OK


def cmd_verify(args) -> int:
    from .engine import verify_file
    from .verify import LeakStats
    path = Path(args.file)
    if not path.exists():
        raise UsageError(f"not found: {path}")
    project = _project([path], args.project)
    stats = LeakStats()
    leaks, hits = verify_file(path, project, stats=stats)
    total = sum(lk.count for lk in leaks)
    if args.json:
        _print_json({"leaks": total, "status": "LEAKS" if total else "clean",
                     "leak_locations": [{"location": lk.location, "category": lk.category,
                                         "count": lk.count} for lk in leaks],
                     "protected_lookalikes": stats.protected})
    else:
        if total:
            print(f"LEAKS: {total}")
            for lk in leaks:
                print(f"  {lk.location}: {lk.category} ×{lk.count}")
        else:
            print("Leak check: 0 leaks")
    return EXIT_LEAKS if total else EXIT_OK


def cmd_fix_tags(args) -> int:
    from .fixtags import FixError, fix_tags
    try:
        fixes = _read_json(args.fixes)
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read fixes: {exc}")
    if not isinstance(fixes, list):
        raise UsageError("fixes must be a JSON list of {\"id\", \"tag\"}")
    try:
        n = fix_tags(Path(args.file), fixes)
    except FixError as exc:
        if args.json:
            _print_json({"fixed": 0, "error": str(exc), "unknown_ids": exc.unknown})
        else:
            print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    if args.json:
        _print_json({"fixed": n})
    else:
        print(f"Fixed {n} code(s). Now run: {cmd('restore')} {args.file}")
    return EXIT_OK


def cmd_suggest(args) -> int:
    """Second opinion (or variants) over the files of one run: dry run lists what would
    be replaced; `--yes --confirmed ID` adds the approved items to the dictionary (so
    they apply to every file and every later run) and sanitizes each file again."""
    from . import report
    from .engine import Cancelled
    from .suggest import apply_review, preview_id, review_preview, variant_items
    paths = [Path(f) for f in args.file]
    for p in paths:
        if not p.is_file():
            raise UsageError(f"not found: {p}")
    project = _project(paths, args.project)
    source = args.from_review or args.variants
    try:
        items = _read_json(source)
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read the suggestions: {exc}")
    if not isinstance(items, list):
        raise UsageError("the suggestions must be a JSON list")
    if args.from_review:
        found, codes, _ = review_preview(project, paths, items, mode=args.mode)
    else:
        settings = project.settings()
        if settings.llm_variants != "agent" or not settings.llm_variants_consent:
            raise UsageError(f"agent variant suggestions need consent first: {cmd('consent llm-variants --yes')}")
        from .scan import scan_file
        cands = variant_items(items, project.dictionary())
        ids = {c.id for c in cands}
        found_d: dict = {}
        for p in paths:
            for c in scan_file(p, project, mode=args.mode, extra=cands).candidates:
                if c.id in ids:
                    found_d.setdefault(c.id, c)
        found, codes = list(found_d.values()), 0
    pid = preview_id(found)
    if not args.yes:
        # Dry run: the agent shows this list in the chat, the user says yes, and the
        # agent re-runs with --yes --confirmed <preview_id>. Nothing is written here.
        # Only the agent's own texts are listed, never anything read from the original.
        preview = {"preview": True, "suggested": len(items), "ignored_codes": codes,
                   "would_replace": [{"text": c.original, "category": c.category,
                                      **({"variant_of": c.parent} if c.parent else {})}
                                     for c in found],
                   "preview_id": pid,
                   "notice": "nothing was written; show this full list to the user. After their "
                             "yes re-run with --yes --confirmed " + pid + ": the items go into the "
                             "dictionary (every file and every later run hides them) and these "
                             "files are sanitized again"}
        if args.json:
            _print_json(preview)
        else:
            print(f"Would replace {len(found)} item(s) (nothing written):")
            for c in found:
                print(f"  [{c.category}] {c.original}")
            if found:
                print(f"Re-run with --yes --confirmed {pid} to apply.")
        return EXIT_OK
    if args.confirmed != pid:
        raise UsageError("suggest --yes needs --confirmed <preview_id> from the dry run the user "
                         "approved (" + ("missing" if not args.confirmed else "the list changed") + ")")
    summary = {"suggested": len(items), "ignored_codes": codes, "approved": len(found)}
    if not found:
        summary["notice"] = "nothing approved — the output was not changed"
        _print_json(summary) if args.json else print(json.dumps(summary, indent=1))
        return EXIT_OK
    try:
        runs, added, stale = apply_review(project, paths, found, mode=args.mode)
    except Cancelled:
        return EXIT_CANCELLED
    summary["added_to_dictionary"] = added
    if stale:
        summary["other_outputs_to_redo"] = stale
        summary["notice"] = ("these other sanitized outputs still show approved items: offer the "
                             "user to sanitize their originals again (the dictionary has them now)")
    if args.json:
        runs_json = [report.agent_json(r) for r in runs]
        summary["run"] = runs_json[0] if len(runs_json) == 1 else {"files": runs_json}
        _print_json(summary)
    else:
        print(f"Suggestions: {len(items)} sent, {len(found)} approved, {added} added to the dictionary.")
        for r in runs:
            print(report.human(r))
        for name in stale:
            print(f"Still shows approved items (sanitize its original again): {name}")
    return EXIT_LEAKS if any(r.leak_count for r in runs) else EXIT_OK


def _require_consent(project) -> None:
    """Commands that show real names to the agent need the per-project consent."""
    from .project import has_consent
    if not has_consent(project.settings()):
        raise UsageError("this command shows real names to the agent and needs the user's consent "
                         "first (only if the agent's provider is covered by an agreement, e.g. an NDA). "
                         f"Ask the user; if they agree, run: {cmd('consent llm-variants --yes')}")


def cmd_propose(args) -> int:
    """Candidate table for the dictionary, built from the user's roots."""
    from .find.roots import RootError, context, propose
    from .scan import document_segments
    files = _expand(args.file)
    path = files[0]
    project = _project(files, args.project)
    _require_consent(project)
    roots = [r.strip() for r in (args.roots or "").split(",") if r.strip()]
    # Several files: one table, so short forms, transliterations and derived names that
    # occur only in another file of the set are found before the first sanitize.
    segments: list = []
    file_of: list[int] = []
    for i, f in enumerate(files, 1):
        try:
            segs = document_segments(f)
        except _file_errors() as exc:
            raise UsageError(_safe_error(exc, f))
        if len(files) > 1:
            segs = [(f"file {i}: {loc}", t) for loc, t in segs]
        segments += segs
        file_of += [i] * len(segs)
    dictionary = project.dictionary()
    try:
        if args.context:
            examples = context(segments, roots, dictionary, args.context)
            if examples is None:
                raise UsageError(f"no row with id {args.context} for this file and these roots "
                                 f"(run {cmd('propose')} again for the current ids)")
            if args.json:
                _print_json({"id": args.context, "examples": examples})
            else:
                for e in examples:
                    print(e)
            return EXIT_OK
        result = propose(segments, roots, dictionary, limit=args.limit,
                         file_of=file_of if len(files) > 1 else None)
    except RootError as exc:
        raise UsageError(str(exc))
    where = {"file": path.name} if len(files) == 1 else {"files": [f.name for f in files]}
    if args.json:
        _print_json({**where, "roots": roots, **result})
        return EXIT_OK
    print(f"{', '.join(f.name for f in files)} · roots: {', '.join(roots)}")
    names = {"A": "A. root words", "B": "B. phrases around root words", "C": "C. other names"}
    for g in ("A", "B", "C"):
        rows = [r for r in result["rows"] if r["group"] == g]
        print(f"\n{names[g]}")
        if not rows:
            print("  (none)")
        for r in rows:
            flag = " (in dictionary)" if r["in_dictionary"] else ""
            term = f"  → term: {r['term']}" if r.get("term") and r["term"] != r["text"] else ""
            files_n = f" in {r['files']} files" if len(files) > 1 else ""
            brand = " (well-known brand: ask)" if r.get("well_known_brand") else ""
            print(f"  {r['id']}  {r['text']}  [{r['suggested_category']}]  ×{r['count']}{files_n}"
                  f"{flag}{brand}{term}")
        if result["more"][g]:
            print(f"  … {result['more'][g]} more (raise --limit)")
    for n in result["notices"]:
        print(f"note: {n}")
    return EXIT_OK


def cmd_consent(args) -> int:
    from .llm_variants import CONSENT_WARNING
    project = _project([Path.cwd()], args.project)
    settings = project.settings()
    if args.status:
        from .project import consent_status
        status = consent_status(settings)
        if args.json:
            _print_json(status)
        elif status["agent_may_see_names"]:
            print(f"Consent recorded on {status['since']}: the agent may see names in this project.")
        else:
            print("No consent recorded: the agent sees counts only. If the user agrees, run: "
                  + cmd("consent llm-variants --yes"))
        return EXIT_OK
    if args.what is None:
        raise UsageError(f"usage: {cmd('consent llm-variants --yes')} | --revoke, or {cmd('consent --status')}")
    if args.revoke:
        settings.llm_variants = "off"
        settings.llm_variants_consent = ""
        project.save_settings(settings)
        print("Consent revoked; llm_variants = off.")
        return EXIT_OK
    print(CONSENT_WARNING)
    if not args.yes:
        print("Nothing recorded. If the user agrees, run: " + cmd("consent llm-variants --yes"))
        return EXIT_USAGE
    from datetime import date
    settings.llm_variants = "agent"
    settings.llm_variants_consent = date.today().isoformat()
    project.save_settings(settings)
    print(f"Consent recorded on {settings.llm_variants_consent}; llm_variants = agent.")
    return EXIT_OK


def cmd_variants_prompt(args) -> int:
    from .llm_variants import CONSENT_WARNING, build_prompt
    project = _project([Path.cwd()], args.project)
    settings = project.settings()
    if settings.llm_variants != "agent" or not settings.llm_variants_consent:
        print(CONSENT_WARNING, file=sys.stderr)
        print("No consent recorded for this project. Ask the user first; if they agree, run: "
              + cmd("consent llm-variants --yes"), file=sys.stderr)
        return EXIT_USAGE
    print(build_prompt(project.dictionary()))
    return EXIT_OK


def cmd_dict(args) -> int:
    from .find.dictionary import add_entries
    project = _project([Path.cwd()], args.project)
    if args.action == "apply":
        return _dict_apply(args, project)
    if args.action != "learn":
        raise UsageError(f"usage: {cmd('dict learn LOG')} | {cmd('dict apply TABLE.json')}")
    log = Path(args.log)
    sidecar = log if log.suffix == ".json" else log.with_suffix(".json")
    if not sidecar.exists():
        raise UsageError(f"no run data next to {log.name} (expected {sidecar.name})")
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    items = data.get("auto_detected", [])
    from .find.detect import is_common_word
    # One ordinary word (`Почта`, `Лимит`) is never learned; a variant of a term
    # goes in as that term's alias.
    common = [i for i in items if not i.get("parent")
              and (i.get("common") or is_common_word(i.get("term", "")))]
    rows = [{"term": i["term"], "category": i.get("category", "TERM"), "parent": i.get("parent")}
            for i in items if i not in common]
    n = add_entries(project.dictionary_path, rows)
    print(f"Added {n} item(s) to {project.rel(project.dictionary_path)}."
          + (f" Skipped {len(common)} ordinary word(s)." if common else ""))
    return EXIT_OK


def _dict_apply(args, project) -> int:
    """`python3 -m dsr_sanitizer dict apply '[{...}]'`: write the agent's approved table into the dictionary."""
    from .find.dictionary import TableError, apply_table
    _require_consent(project)
    try:
        table = _read_json(args.log)
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read the table: {exc}")
    try:
        result = apply_table(project.dictionary_path, table)
    except TableError as exc:
        if args.json:
            _print_json({"applied": False, "error": str(exc), "problems": exc.problems})
        else:
            print(f"dsr: {exc}", file=sys.stderr)
            for p in exc.problems:
                if p != str(exc):
                    print(f"  - {p}", file=sys.stderr)
        return EXIT_USAGE
    result["backup"] = project.rel(result["backup"])
    if args.json:
        _print_json({"applied": True, **result})
    else:
        print(f"Dictionary {project.rel(project.dictionary_path)}: {result['added']} added, "
              f"{result['updated']} updated, {result['protect_added']} protect word(s) added. "
              f"Backup: {result['backup']}")
        for n in result["notes"]:
            print(f"  note: {n}")
    return EXIT_OK


def cmd_watch(args) -> int:
    from . import launchd
    from .project import ProjectError, find_project
    try:
        project = find_project(Path(args.project) if args.project else Path.cwd(),
                               Path(args.project) if args.project else None)
    except ProjectError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    if args.install_launchd:
        path = launchd.install(project)
        print(f"Installed and loaded {path}")
        return EXIT_OK
    if args.uninstall_launchd:
        path = launchd.uninstall(project)
        print(f"Removed {path}" if path else "No launchd agent installed for this project.")
        return EXIT_OK
    from .watch import watch
    watch(project, interval=args.interval, process_existing=args.process_existing, once=args.once)
    return EXIT_OK


# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=command(),
        description="Replace sensitive names in documents with case-tagged codes before sharing "
                    "them with an AI, and restore them afterwards. Everything stays on this machine.")
    p.add_argument("--version", action="store_true", help="show the version and the active backends")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    s = sub.add_parser("init", help="create a project folder (.dsr/, output/, keys/, drop folders)")
    s.add_argument("dir", nargs="?", help="project folder (default: current folder)")
    s.add_argument("--import-v1", action="store_true", help="import rules/rules_sanitation.xlsx as the dictionary")
    s.add_argument("--no-import", action="store_true", help="don't ask about v1 rules")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("scan", help="count dictionary hits and detected candidates per category")
    s.add_argument("paths", nargs="+")
    s.add_argument("--project")
    s.add_argument("--json", action="store_true", help="agent-safe JSON (counts only)")
    s.add_argument("--list", action="store_true",
                   help="the final list: one item per term (id, category, count, source "
                        "dictionary|auto|column; the text only with consent) and final_list, "
                        "the text to show the user")
    s.add_argument("--lang", choices=["en", "ru"], default="en", help="language of final_list")
    s.add_argument("--skip", metavar="ID[,ID…]", help="the user unchecked these items (as for sanitize)")
    s.add_argument("--skip-categories", metavar="CAT[,CAT…]", help="the user unchecked these categories")
    s.add_argument("--add", metavar="ID[,ID…]|all", help="the user checked these automatically found items")
    s.add_argument("--add-categories", metavar="CAT[,CAT…]", help="the user checked these categories")
    s.add_argument("--categories", help="only these categories, e.g. PER,LOC,ORG")
    s.set_defaults(func=cmd_scan)

    s = sub.add_parser("sanitize", help="replace terms; write output/, a key file in keys/, run the leak check")
    s.add_argument("paths", nargs="+", help="files or folders")
    s.add_argument("--project")
    s.add_argument("-o", "--output", help="output file or folder (default: <project>/output/)")
    s.add_argument("--mode", choices=["codes", "generic"], help="codes (reversible, default) or generic (one-way)")
    s.add_argument("--categories", help="replace only these categories, e.g. PER,LOC,ORG")
    s.add_argument("--skip", metavar="ID[,ID…]", help="leave these items unchanged (ids from scan --list)")
    s.add_argument("--skip-categories", metavar="CAT[,CAT…]",
                   help="leave whole categories unchanged, e.g. BRAND")
    s.add_argument("--add", metavar="ID[,ID…]|all",
                   help="also replace these automatically found items (all: every one)")
    s.add_argument("--add-categories", metavar="CAT[,CAT…]",
                   help="also replace the automatically found items of these categories")
    s.add_argument("--confirmed", metavar="LIST_ID",
                   help="the list_id of the scan --list the user approved (required with --json)")
    s.add_argument("--yes", "-y", action="store_true", help="kept for old scripts; nothing to confirm")
    s.add_argument("--keep-metadata", action="store_true", help="debugging only: don't clean document metadata")
    s.add_argument("--json", action="store_true", help="agent-safe JSON report (no originals)")
    s.set_defaults(func=cmd_sanitize)

    s = sub.add_parser("restore", help="put the originals back from the key file or the project vault")
    s.add_argument("paths", nargs="+", help="coded files or folders; - reads pasted text from "
                                            "stdin and prints the restored text")
    s.add_argument("--key", help="a key file (keys/….key.xlsx); nothing else is needed")
    s.add_argument("--project")
    s.add_argument("-o", "--output", help="output file or folder")
    s.add_argument("--check", action="store_true", help="write nothing; list flagged codes")
    s.add_argument("--verify-against", help="compare the restored text with this original")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_restore)

    s = sub.add_parser("prompt", help="print the instruction to give the AI with a coded file "
                                      "(keep codes, change only the case tag)")
    s.add_argument("file", nargs="?", help="a sanitized file: adds a legend of its codes")
    s.add_argument("--en", action="store_true", help="in English (default: Russian)")
    s.add_argument("--project")
    s.set_defaults(func=cmd_prompt)

    s = sub.add_parser("review", help="print a sanitized output as plain text (codes as [ORG]) for "
                                      "the second opinion; --highlight marks words that look like names")
    s.add_argument("file", help="a sanitized output (… (sntzd).ext)")
    s.add_argument("--highlight", action="store_true", help="mark ⟦suspicious names⟧ and list them")
    s.add_argument("--keep-codes", action="store_true", help="show the codes instead of [CAT]")
    s.add_argument("--json", action="store_true")
    s.add_argument("--project")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("verify", help="leak check of any file against the project dictionary and vault")
    s.add_argument("file")
    s.add_argument("--project")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_verify)

    s = sub.add_parser("fix-tags", help="apply case decisions to flagged codes (ids from restore --check)")
    s.add_argument("file")
    s.add_argument("--fixes", required=True, help='JSON text [{"id": "...", "tag": "loc"}], - for stdin, or a file')
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_fix_tags)

    s = sub.add_parser("suggest", help="add the agent's second opinion or variant suggestions, then re-run")
    s.add_argument("file", nargs="+", help="the original input file(s) of the run")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--from-review", help='JSON text [{"text", "category", "why"}] from reading the sanitized output, - or a file')
    g.add_argument("--variants", help='JSON: [{"term", "variant", "why"}] (needs consent)')
    s.add_argument("--project")
    s.add_argument("--mode", choices=["codes", "generic"])
    s.add_argument("--yes", "-y", action="store_true",
                   help="apply; without it nothing is written and the items are only listed "
                        "(show them to the user and re-run with --yes after they agree)")
    s.add_argument("--confirmed", metavar="PREVIEW_ID", help="the preview_id of the dry run the user approved")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_suggest, categories=None)

    s = sub.add_parser("consent", help="record consent for sending dictionary terms to the agent's model")
    s.add_argument("what", nargs="?", choices=["llm-variants"])
    s.add_argument("--yes", action="store_true", help="the user agreed")
    s.add_argument("--revoke", action="store_true")
    s.add_argument("--status", action="store_true", help="show whether the agent may see names")
    s.add_argument("--json", action="store_true")
    s.add_argument("--project")
    s.set_defaults(func=cmd_consent)

    s = sub.add_parser("propose", help="candidate table for the dictionary from roots (needs consent; "
                                       "writes nothing)")
    s.add_argument("file", nargs="+", help="one or more files or folders: one table for all")
    s.add_argument("--roots", required=True, help='comma-separated roots, e.g. "Лютик,Ромашк" (3+ letters)')
    s.add_argument("--limit", type=int, default=60, help="rows per group (default 60)")
    s.add_argument("--context", metavar="ID", help="up to 5 snippets for one row")
    s.add_argument("--json", action="store_true")
    s.add_argument("--project")
    s.set_defaults(func=cmd_propose)

    s = sub.add_parser("variants-prompt", help="print the variant-suggestion prompt (after consent)")
    s.add_argument("--project")
    s.set_defaults(func=cmd_variants_prompt)

    s = sub.add_parser("dict", help="dictionary helpers: dict learn LOG adds a run's auto-detected items; "
                                    "dict apply TABLE.json writes an approved table (needs consent)")
    s.add_argument("action", choices=["learn", "apply"])
    s.add_argument("log", metavar="LOG|TABLE", help="run log (learn); JSON text, - for stdin, or a file (apply)")
    s.add_argument("--json", action="store_true")
    s.add_argument("--project")
    s.set_defaults(func=cmd_dict)

    s = sub.add_parser("watch", help="drop-folder watcher: input-sanitize/ and input-restore/")
    s.add_argument("--project")
    s.add_argument("--interval", type=float, default=2.0)
    s.add_argument("--process-existing", action="store_true")
    s.add_argument("--once", action="store_true",
                   help="process the files in the drop folders now (existing ones included), then exit")
    s.add_argument("--install-launchd", action="store_true", help="macOS: run the watcher at login")
    s.add_argument("--uninstall-launchd", action="store_true")
    s.set_defaults(func=cmd_watch)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"dsr-sanitizer {__version__}")
        print(addons.backends_line())
        return EXIT_OK
    if not getattr(args, "func", None):
        parser.print_help()
        return EXIT_USAGE
    from .engine import DsrError
    from .project import ProjectError
    try:
        return args.func(args)
    except (UsageError, ProjectError, DsrError, ValueError, FileNotFoundError) as exc:
        print(f"dsr: {exc}", file=sys.stderr)
        return EXIT_USAGE


def entry() -> None:
    sys.exit(main())


if __name__ == "__main__":
    sys.exit(main())
