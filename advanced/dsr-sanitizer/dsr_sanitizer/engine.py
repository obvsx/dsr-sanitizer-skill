"""The run: scan → (optional review callback) → scrub → replace → write → key file → leak check → report."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import __version__, addons, formats
from .encode import encode_text
from .encode_generic import encode_generic
from .find.dictionary import Dictionary, Entry, add_entries
from .find.columns import column_terms
from .find.matcher import Matcher
from .keyfile import read_key, write_key
from .media import MediaCount, count_media, warning_lines
from .project import Project
from .restore import Flag, residue_flags, restore_text
from .scan import (Choices, Decisions, ScanResult, UnknownIds, default_decisions, file_sha256,
                   is_auto, scan_file, unknown_ids)
from .scrub import scrub
from .vault import Vault, locked
from .verify import Leak, LeakStats, leak_check

MARK = " (sntzd)"
MARK_RE = re.compile(r" \(sntzd(?: LEAKS)?\)$")
GENERIC_NOTICE = "Generic mode: this output cannot be restored."
NO_CODES = "no codes found — was this file sanitized in generic mode?"


class Cancelled(Exception):
    """A caller's `review=` callback returned None (the user said no). The CLI and
    MCP pass no callback, so they never raise it."""


class DsrError(Exception):
    pass


@dataclass
class RunPlan:
    entries: list
    kept: set
    leak_entries: list
    auto_detected: Counter
    possible_leaks: Counter
    new_rows: list


@dataclass
class RunResult:
    input: Path
    output: Path
    key_file: Path | None
    mode: str
    counts: dict
    leaks: list
    log: Path | None
    media: MediaCount = field(default_factory=MediaCount)
    scrubbed: list = field(default_factory=list)
    codes: list = field(default_factory=list)
    protected: int = 0
    kept: int = 0
    kept_terms: int = 0
    possible_leaks: dict = field(default_factory=dict)
    auto_detected: dict = field(default_factory=dict)
    auto_not_replaced: dict = field(default_factory=dict)  # category → items found, not replaced
    skipped_items: int = 0  # dictionary items left unchanged by the user's choice
    notices: list = field(default_factory=list)
    agreement: list = field(default_factory=list)
    exact_only: int = 0
    nothing_to_replace: bool = False
    project: Project | None = None
    leak_hits: list = field(default_factory=list)  # (location, surface): local log only
    suspicious: list = field(default_factory=list)  # (location, word): local log only

    @property
    def leak_count(self) -> int:
        return sum(lk.count for lk in self.leaks)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


@dataclass
class RestoreResult:
    input: Path
    output: Path | None
    restored: int
    flags: list
    no_codes: bool = False
    comparison: str | None = None
    differing: int = 0
    project: Project | None = None


# --------------------------------------------------------------------------- #
# Planning
# --------------------------------------------------------------------------- #

def build_plan(dictionary: Dictionary, scan: ScanResult, decisions: Decisions) -> RunPlan:
    sel = set(decisions.selected_ids)
    changes = decisions.category_changes or {}

    def cat_of(c):
        return changes.get(c.id, c.category)

    dict_cands = {c.original: c for c in scan.candidates if c.source == "dictionary"}
    detected = [c for c in scan.candidates if c.source != "dictionary"]
    entries: list[Entry] = []
    kept: set[str] = set()
    for e in dictionary.entries:
        c = dict_cands.get(e.term)
        if c is not None and c.id not in sel:
            kept.add(e.term)
            continue
        if c is not None and cat_of(c) != e.category:
            e = replace(e, category=cat_of(c))
        entries.append(e)
    terms = {e.term for e in entries}
    extra_aliases: dict[str, list[str]] = {}
    auto: Counter = Counter()
    possible: Counter = Counter()
    new_rows: list[dict] = []
    covered = None
    for c in detected:
        if c.id not in sel:
            possible[cat_of(c)] += c.count
            continue
        auto[cat_of(c)] += c.count
        if c.source == "column":
            # Every value of the column becomes a term of this run (never a dictionary row);
            # a value that holds a dictionary name already gets that name's code.
            covered = covered or Matcher(dictionary)
            for v in column_terms(c.values, cat_of(c)):
                if v not in terms and not covered.find(v):
                    terms.add(v)
                    entries.append(Entry(term=v, category=cat_of(c), source="column"))
            continue
        if c.parent and c.parent in terms:
            extra_aliases.setdefault(c.parent, []).append(c.original)
            new_rows.append({"term": c.original, "parent": c.parent})
            continue
        entries.append(Entry(term=c.original, category=cat_of(c), source=c.source))
        if not c.common:  # one ordinary word never goes into the dictionary
            new_rows.append({"term": c.original, "category": cat_of(c)})
    entries = [replace(e, aliases=e.aliases + tuple(extra_aliases[e.term]))
               if e.term in extra_aliases else e for e in entries]
    leak_entries = entries + [e for e in dictionary.entries if e.term in kept]
    return RunPlan(entries, kept, leak_entries, auto, possible, new_rows)


# --------------------------------------------------------------------------- #
# Names
# --------------------------------------------------------------------------- #

_FS_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def output_name(stem: str, suffix: str, fn) -> str:
    new_stem = fn(stem)
    new_stem = _FS_BAD.sub("_", new_stem).strip() or "doc"
    if len(new_stem) > 150:
        new_stem = "doc-" + hashlib.sha256(stem.encode("utf-8")).hexdigest()[:8]
    return new_stem + MARK + suffix


def unique_path(path: Path) -> Path:
    """A free path: 'name.xlsx' → 'name (1).xlsx' → 'name (2).xlsx' …"""
    if not path.exists():
        return path
    n = 1
    while True:
        candidate = path.with_name(f"{path.stem} ({n}){path.suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def key_path(keys_dir: Path, output: Path) -> Path:
    """The key file of `output`: `<output name with extension>.key.xlsx` (so `t.xlsx`
    and `t.pptx` don't share one). One output, one key: a re-run that rewrites the
    output rewrites its key (see `write_run_key`)."""
    return Path(keys_dir) / f"{Path(output).name}.key.xlsx"


def _legacy_keys(key: Path) -> list[Path]:
    """Numbered keys of the same output from older versions (`….key (1).xlsx`)."""
    stem = key.name[:-len(".xlsx")]
    rx = re.compile(re.escape(stem) + r" \(\d+\)\.xlsx$")
    return sorted(p for p in key.parent.glob(f"{stem} (*).xlsx") if rx.fullmatch(p.name)) \
        if key.parent.is_dir() else []


def write_run_key(key: Path, used: list, meta: dict) -> int:
    """Write the one key of an output. Codes of the earlier key(s) of the same output
    that this run no longer uses are kept (codes are stable per name, so an AI reply
    to an earlier version still restores). Older numbered keys of this output are
    merged in and removed. Returns how many earlier key files were replaced."""
    entries = {e.code.upper(): e for e in used}
    old = ([key] if key.exists() else []) + _legacy_keys(key)
    for p in old:
        try:
            for code, e in read_key(p).entries.items():
                entries.setdefault(code, e)
        except (OSError, ValueError):
            continue
    write_key(key, list(entries.values()), meta)
    for p in old:
        if p != key:
            try:
                p.unlink()
            except OSError:
                pass
    return len(old)


def restored_name(stem: str, suffix: str, fn) -> str:
    new_stem = MARK_RE.sub("", fn(stem))
    new_stem = _FS_BAD.sub("_", new_stem).strip() or "doc"
    return new_stem + " (restored)" + suffix


# --------------------------------------------------------------------------- #
# Decisions memory (ids only, no originals) for `python3 -m dsr_sanitizer suggest` re-runs
# --------------------------------------------------------------------------- #

def _decisions_path(project: Project) -> Path:
    return project.dsr / "decisions.json"


def save_decisions(project: Project, sha: str, d: Decisions,
                   choices: Choices | None = None) -> None:
    path = _decisions_path(project)
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            data = {}
    data[sha] = {"selected": sorted(d.selected_ids), "categories": d.category_changes}
    if choices is not None:
        data[sha]["choices"] = choices.to_json()
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")


def load_decisions(project: Project, sha: str) -> Decisions | None:
    path = _decisions_path(project)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8")).get(sha)
    except ValueError:
        return None
    if not data:
        return None
    return Decisions(set(data.get("selected", [])), dict(data.get("categories", {})))


def load_choices(project: Project, sha: str) -> Choices | None:
    """The skip/add choices of the last `sanitize` of this file (ids only), so a
    `suggest --yes` re-run keeps what the user excluded or added."""
    path = _decisions_path(project)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8")).get(sha)
    except ValueError:
        return None
    if not data or "choices" not in data:
        return None
    return Choices.from_json(data["choices"])


def rerun_decisions(project: Project, scan: ScanResult, approved_ids) -> Decisions:
    """Decisions for a `suggest --yes` re-run: the last run's choices on the current
    scan (dictionary terms minus skips, plus items the user added), plus the newly
    approved items."""
    prev = load_decisions(project, scan.sha256)
    choices = load_choices(project, scan.sha256)
    if prev is not None and choices is None:
        sel = set(prev.selected_ids)  # an older run without stored choices
    else:
        sel = set(default_decisions(scan, choices=choices).selected_ids)
        if prev is not None:
            # Items added in an earlier run (auto-found, or approved second-opinion items).
            ids = scan.by_id()
            sel |= {i for i in prev.selected_ids if i in ids and is_auto(ids[i])}
    sel |= set(approved_ids)
    return Decisions(sel, dict(prev.category_changes) if prev else {})


# --------------------------------------------------------------------------- #
# Sanitize
# --------------------------------------------------------------------------- #

def sanitize_file(path, project: Project, out: Path | None = None, mode: str | None = None,
                  categories=None, decisions: Decisions | None = None,
                  scan: ScanResult | None = None, keep_metadata: bool = False,
                  review=None, extra=(), unique_output: bool = False,
                  choices: Choices | None = None) -> RunResult:
    path = Path(path).resolve()
    if not path.is_file():
        raise DsrError(f"input not found: {path.name}")
    explicit = decisions is not None
    kind = formats.kind_of(path)
    fmt = formats.for_path(path)
    settings = project.settings()
    mode = (mode or settings.mode or "codes").lower()
    if mode not in ("codes", "generic"):
        raise DsrError(f"unknown mode: {mode} (use codes or generic)")
    project.ensure_folders()
    dictionary = project.dictionary()
    if scan is None:
        scan = scan_file(path, project, mode=mode, extra=extra, settings=settings)
    if decisions is None:
        if review is not None and scan.candidates:
            decisions = review(scan)
            if decisions is None:
                raise Cancelled("review cancelled — nothing was written")
        else:
            if choices is not None:
                bad = unknown_ids(choices, scan.by_id())
                if bad:
                    raise UnknownIds(bad)
            decisions = default_decisions(scan, categories, choices)
    elif categories:
        cats = {c.upper() for c in categories}
        by_id = scan.by_id()
        decisions = Decisions({i for i in decisions.selected_ids
                               if i in by_id and by_id[i].category in cats},
                              decisions.category_changes, decisions.add_to_dictionary)
    plan = build_plan(dictionary, scan, decisions)
    matcher = Matcher(Dictionary(entries=plan.entries, protect=dictionary.protect), plan.entries)
    leak_matcher = Matcher(Dictionary(entries=plan.leak_entries, protect=dictionary.protect),
                           plan.leak_entries)
    notices = list(scan.notices)
    sha_in = scan.sha256 or file_sha256(path)
    counts: Counter = Counter()
    agreement: list = []
    key_file = None
    codes: list[str] = []

    with locked(project.lock_path):
        vault = Vault.load(project.vault_path) if mode == "codes" else None
        if vault is not None:
            vault.begin_document()
        doc = fmt.load(path)
        scrubbed: list[str] = []
        if kind != "text" and not keep_metadata:
            scrubbed = scrub(doc.pkg, kind)

        def fn(text, location, form=None, cross=None):
            if mode == "generic":
                return encode_generic(text, matcher, counts, agreement, location)
            if form == "sheet":
                return _sheet_token(text, matcher, vault, counts)
            if form == "name":
                spaced = text.replace("_", " ")
                coded = encode_text(spaced, matcher, vault, counts, form="name")
                return text if coded == spaced else coded.replace(" ", "_")
            return encode_text(text, matcher, vault, counts, form=form)

        fmt.transform(doc, fn)
        notices += getattr(doc, "notices", [])
        name_counts: Counter = Counter()
        if mode == "generic":
            name = output_name(path.stem, path.suffix,
                               lambda s: encode_generic(s, matcher, name_counts, [], "file name"))
        else:
            name = output_name(path.stem, path.suffix,
                               lambda s: encode_text(s, matcher, vault, name_counts, form="safe"))
        output = Path(out) if out else (path.parent if project.file_mode else project.output) / name
        if output.exists() and output.is_dir():
            output = output / name
        if unique_output:
            output = unique_path(output)
        if output.resolve() == path:
            raise DsrError("refusing to overwrite the input file")
        output.parent.mkdir(parents=True, exist_ok=True)
        fmt.save(doc, output)
        sha_out = file_sha256(output)
        if vault is not None:
            used = vault.used_entries()
            codes = [e.code for e in used]
            key_file = key_path(output.parent if project.file_mode else project.keys, output)
            if write_run_key(key_file, used, {
                "source file": path.name, "sha256": sha_in, "output file": output.name,
                "output sha256": sha_out, "date": datetime.now().isoformat(timespec="seconds"),
            }):
                notices.append("the key file of this output was updated in place (one output, "
                               "one key; the earlier version's codes are kept in it)")
            vault.add_document({"input": path.name, "output": output.name, "sha256_in": sha_in,
                                "sha256_out": sha_out, "mode": mode,
                                "key_file": key_file.name,
                                "at": datetime.now().isoformat(timespec="seconds")})
            vault.save()

    stats = LeakStats()
    leaks, hits = leak_check(output, leak_matcher, kept=plan.kept, stats=stats,
                             check_meta=not keep_metadata)
    media = count_media(path)
    if choices is None and explicit:
        choices = load_choices(project, sha_in)  # a re-run keeps the stored choices
    if choices is None and categories:
        choices = Choices(categories=frozenset(c.upper() for c in categories))
    save_decisions(project, sha_in, decisions, choices or Choices())
    sel = decisions.selected_ids
    auto_not: Counter = Counter(decisions.category_changes.get(c.id, c.category)
                                for c in scan.candidates if is_auto(c) and c.id not in sel)
    if decisions.add_to_dictionary and plan.new_rows and project.dictionary_path.exists():
        added = add_entries(project.dictionary_path, plan.new_rows)
        if added:
            notices.append(f"added {added} approved item(s) to the dictionary")
    if mode == "generic":
        notices.append(GENERIC_NOTICE)
    result = RunResult(
        input=path, output=output, key_file=key_file, mode=mode, counts=dict(counts),
        leaks=leaks, log=None, media=media, scrubbed=scrubbed, codes=codes,
        protected=stats.protected, kept=stats.kept, kept_terms=len(plan.kept),
        possible_leaks=dict(plan.possible_leaks), auto_detected=dict(plan.auto_detected),
        auto_not_replaced=dict(auto_not),
        skipped_items=sum(1 for c in scan.candidates if not is_auto(c) and c.id not in sel),
        notices=notices, agreement=agreement, exact_only=scan.exact_only,
        nothing_to_replace=not scan.candidates, project=project, leak_hits=hits,
        suspicious=list(stats.suspicious))
    result.log = write_sanitize_log(project, result, plan, scan, decisions)
    return result


MAX_SHEET_TITLE = 31


def _sheet_token(text: str, matcher: Matcher, vault: Vault, counts: Counter) -> str:
    """A sheet name in safe form. When the codes don't fit Excel's 31 characters,
    the whole name gets one code of its own (its stored surface is the complete
    original name), so restore rebuilds it instead of meeting a cut code."""
    coded = encode_text(text, matcher, vault, counts, form="safe")
    if coded == text or len(coded) <= MAX_SHEET_TITLE:
        return coded
    from .find.matcher import Match
    first = matcher.find(text)[0]
    whole = Entry(term=text, category=first.entry.category, source="sheet name")
    return vault.token_for(Match(0, len(text), text, whole, "inv"), form="safe")


def write_sanitize_log(project: Project, r: RunResult, plan: RunPlan, scan: ScanResult,
                       decisions: Decisions) -> Path:
    """Full local log (may contain originals; stays in .dsr/logs/)."""
    project.logs.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    log = project.logs / f"{now:%Y-%m-%d_%H%M%S}_sanitize_{r.output.stem[:80]}.log"
    sel = decisions.selected_ids
    lines = [
        f"Run:      {now:%Y-%m-%d %H:%M:%S}",
        f"Tool:     dsr-sanitizer {__version__} · {addons.backends_line()}",
        f"Mode:     {r.mode}",
        f"Input:    {r.input}",
        f"Output:   {project.rel(r.output)}",
        f"Key file: {project.rel(r.key_file) if r.key_file else '— (generic mode)'}",
        f"Total replacements: {r.total}",
        "",
        "Replacements by category: " + (", ".join(f"{k} {v}" for k, v in sorted(r.counts.items())) or "none"),
        "",
        "Items (✓ replaced, · not replaced):",
    ]
    for c in scan.candidates:
        mark = "✓" if c.id in sel else "·"
        cat = decisions.category_changes.get(c.id, c.category)
        extra = f" (variant of {c.parent})" if c.parent else ""
        lines.append(f"  {mark} [{cat}] {c.original}{extra} — {c.count} × · {c.source}")
    lines.append("")
    lines.append(f"Leak check: {r.leak_count} leak(s)" + (" — LEAKS" if r.leak_count else " — clean"))
    for loc, surface in r.leak_hits:
        lines.append(f"  {loc}: {surface}")
    if r.suspicious:
        lines.append(f"Words derived from dictionary terms (check by hand, not counted as leaks): "
                     f"{len(r.suspicious)}")
        for loc, word in r.suspicious:
            lines.append(f"  {loc}: {word}")
    if r.kept:
        lines.append(f"Kept by your choice: {r.kept}")
    if r.protected:
        lines.append(f"Protected look-alikes: {r.protected}")
    if r.scrubbed:
        lines.append("Metadata cleared: " + ", ".join(r.scrubbed))
    lines += [""] + warning_lines(r.media)
    for n in r.notices:
        lines.append(f"Note: {n}")
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sidecar = log.with_suffix(".json")
    sidecar.write_text(json.dumps({
        "auto_detected": [{"term": c.original, "category": decisions.category_changes.get(c.id, c.category),
                           "parent": c.parent, "common": c.common} for c in scan.candidates
                          if c.source != "dictionary" and c.id in sel],
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    return log


# --------------------------------------------------------------------------- #
# Restore
# --------------------------------------------------------------------------- #

def flag_id(file_name: str, location: str, ordinal: int, token: str) -> str:
    return hashlib.sha1(f"{file_name}|{location}|{ordinal}|{token}".encode("utf-8")).hexdigest()[:12]


def assign_flag_ids(flags: list[Flag], file_name: str) -> None:
    """id = sha1(file + location + ordinal + token); `offset` holds the ordinal."""
    for f in flags:
        f.file = file_name
        f.id = flag_id(file_name, f.location, f.offset, f.token)


def load_key(key_path: Path | None, project: Project | None):
    if key_path:
        return read_key(Path(key_path))
    if project is None:
        raise DsrError("restore needs --key FILE or a project (--project DIR)")
    if not project.vault_path.exists():
        # Nothing was sanitized with codes here yet: any code is reported as unknown
        # (and a generic-mode file gets the "no codes found" notice).
        return Vault()
    return Vault.load(project.vault_path)


def neutral_restored_name(stem: str, suffix: str) -> str:
    """`<coded stem> (restored).ext`: the input's own (coded) name, no originals.
    Used when an agent asked for the restore, so the name it sees holds no names."""
    new_stem = MARK_RE.sub("", stem)
    new_stem = _FS_BAD.sub("_", new_stem).strip() or "doc"
    return new_stem + " (restored)" + suffix


def restore_file(path, key, out: Path | None = None, project: Project | None = None,
                 check: bool = False, verify_against: Path | None = None,
                 unique_output: bool = False, neutral_name: bool = False) -> RestoreResult:
    path = Path(path).resolve()
    if not path.is_file():
        raise DsrError(f"input not found: {path.name}")
    fmt = formats.for_path(path)
    doc = fmt.load(path)
    flags: list[Flag] = []
    stats: Counter = Counter()
    ordinals: Counter = Counter()

    def fn(text, location, form=None, cross=None, before=None, after=None):
        return restore_text(text, key, location, flags, cross=cross, stats=stats,
                            ordinals=ordinals, before=before or "", after=after or "")

    fmt.transform(doc, fn)
    for location, text in fmt.texts(doc):
        flags += residue_flags(text, location)
    name_flags: list[Flag] = []
    if neutral_name:
        name = neutral_restored_name(path.stem, path.suffix)
    else:
        name = restored_name(path.stem, path.suffix,
                             lambda s: restore_text(s, key, "file name", name_flags, stats=stats))
    assign_flag_ids(flags, path.name)
    result = RestoreResult(input=path, output=None, restored=stats["restored"], flags=flags,
                           no_codes=stats["restored"] == 0 and not flags, project=project)
    if check:
        return result
    if out:
        output = Path(out)
        if output.is_dir():
            output = output / name
    elif project is not None and not project.file_mode:
        project.ensure_folders()
        output = project.output / name
    else:
        output = path.parent / name
    if unique_output:
        output = unique_path(output)
    if output.resolve() == path:
        raise DsrError("refusing to overwrite the input file")
    if verify_against and Path(verify_against).resolve() == output.resolve():
        raise DsrError("refusing to overwrite the original")
    output.parent.mkdir(parents=True, exist_ok=True)
    fmt.save(doc, output)
    result.output = output
    if verify_against:
        result.differing = compare_texts(output, Path(verify_against))
        result.comparison = "identical" if result.differing == 0 else \
            f"differs in {result.differing} segments"
    if project is not None:
        write_restore_log(project, result)
    return result


def compare_texts(a: Path, b: Path) -> int:
    """Number of text segments that differ between two documents of the same type."""
    fa, fb = formats.for_path(a), formats.for_path(b)
    # Custom XML is metadata: the cleanup may drop SharePoint parts on purpose.
    ta = [t for loc, t in fa.texts(fa.load(a)) if loc != "custom XML"]
    tb = [t for loc, t in fb.texts(fb.load(b)) if loc != "custom XML"]
    diff = sum(1 for x, y in zip(ta, tb) if x != y)
    return diff + abs(len(ta) - len(tb))


def write_restore_log(project: Project, r: RestoreResult) -> Path:
    project.logs.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    log = project.logs / f"{now:%Y-%m-%d_%H%M%S}_restore_{r.input.stem[:80]}.log"
    lines = [f"Run:      {now:%Y-%m-%d %H:%M:%S}", "Mode:     restore",
             f"Input:    {project.rel(r.input)}",
             f"Output:   {project.rel(r.output) if r.output else '—'}",
             f"Restored: {r.restored}", f"Flags:    {len(r.flags)}"]
    for f in r.flags:
        lines.append(f"  [{f.reason}] {f.location} {f.code}: {f.context}")
    if r.comparison:
        lines.append(f"Compared with the original: {r.comparison}")
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return log


# --------------------------------------------------------------------------- #
# Verify
# --------------------------------------------------------------------------- #

def verify_file(path, project: Project, stats: LeakStats | None = None):
    """Leak check of any file against the project dictionary and vault surfaces."""
    path = Path(path)
    dictionary = project.dictionary()
    entries = list(dictionary.entries)
    terms = {e.term for e in entries}
    if project.vault_path.exists():
        for ve in Vault.load(project.vault_path).entries:
            surfaces = tuple(dict.fromkeys(s for vs in ve.forms.values() for s in vs
                                           if s and s != ve.lemma))
            if ve.lemma and ve.lemma not in terms:
                entries.append(Entry(term=ve.lemma, category=ve.category, aliases=surfaces,
                                     source=ve.source))
                terms.add(ve.lemma)
    matcher = Matcher(Dictionary(entries=entries, protect=dictionary.protect), entries)
    return leak_check(path, matcher, stats=stats)


_ = (MediaCount, Leak)
