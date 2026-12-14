"""The project dictionary: terms with categories, aliases, generic words and a protect list.

Columns (header names, any order, letter case and spaces ignored):
    term (required) | category | aliases | generic | protect | nom gen dat acc ins loc | nom.pl …

A v1 rules file (`find` / `replace`) loads as dictionary rows: `find` → term,
`replace` → generic word (used only in generic mode).
"""

from __future__ import annotations

import csv
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .. import xlsx_lite
from ..morph import CASES, PLURAL_TAGS

CATEGORIES = ("PER", "LOC", "ORG", "UNIT", "ROLE", "BRAND", "TERM", "ID")
CASE_COLUMNS = CASES + PLURAL_TAGS
HEADER = ["term", "category", "aliases", "generic", "protect"]


@dataclass(frozen=True)
class Entry:
    term: str
    category: str = "TERM"
    aliases: tuple[str, ...] = ()
    generic: str | None = None
    # Per-case forms from the dictionary columns; they override generated forms.
    forms: dict = field(default_factory=dict, compare=False, hash=False)
    # Where the entry comes from: dictionary, pattern, ner, variant, llm.
    source: str = field(default="dictionary", compare=False)


@dataclass
class Dictionary:
    entries: list[Entry] = field(default_factory=list)
    protect: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    path: Path | None = None


def _read_rows(path: Path) -> tuple[list[list[str]], list[str]]:
    """(main sheet rows, protect-sheet values)."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as f:
            sample = f.read(4096)
            f.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
            except csv.Error:
                dialect = csv.excel
            return [list(r) for r in csv.reader(f, dialect)], []
    if suffix in (".xlsx", ".xlsm"):
        sheets = xlsx_lite.read_sheets(path)
        main = None
        protect: list[str] = []
        for name, rows in sheets.items():
            if name.strip().lower() == "protect":
                protect.extend(r[0].strip() for r in rows if r and r[0].strip())
            elif main is None:
                main = rows
        return main or [], protect
    raise ValueError(f"Unsupported dictionary file type: {path.suffix} (use .xlsx or .csv)")


def _split(value: str) -> list[str]:
    return [p.strip() for p in value.split(";") if p.strip()]


def load_dictionary(path: Path) -> Dictionary:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Dictionary not found: {path}")
    rows, protect_sheet = _read_rows(path)
    d = Dictionary(path=path)
    d.protect.extend(protect_sheet)

    header_at = next((i for i, r in enumerate(rows) if any(c.strip() for c in r)), None)
    if header_at is None:
        return d
    header = [c.strip().lower() for c in rows[header_at]]

    def col(name):
        return header.index(name) if name in header else None

    v1 = "term" not in header and "find" in header
    if "term" not in header and not v1:
        raise ValueError(f"{path.name}: the header row needs a 'term' column "
                         f"(or 'find'/'replace' for a v1 rules file)")
    if v1 and "desanitiz" in path.name.lower():
        d.notices.append(f"{path.name} is a v1 desanitization table; v2 restores from the key, "
                         f"so its rows are ignored.")
        return d
    if v1:
        d.notices.append(f"{path.name}: v1 rules file (find/replace) loaded as dictionary terms; "
                         f"'replace' is used only as the generic word in generic mode.")

    i_term = col("find") if v1 else col("term")
    i_cat, i_alias, i_gen = col("category"), col("aliases"), col("replace") if v1 else col("generic")
    i_prot = col("protect")
    case_cols = {name: col(name) for name in CASE_COLUMNS if col(name) is not None}

    def cell(row, i):
        if i is None or i >= len(row):
            return ""
        return (row[i] or "").strip()

    for n, row in enumerate(rows[header_at + 1:], start=header_at + 2):
        if i_prot is not None:
            d.protect.extend(_split(cell(row, i_prot)))
        term = cell(row, i_term)
        if not term:
            continue
        cat = cell(row, i_cat).upper() or "TERM"
        if cat not in CATEGORIES:
            raise ValueError(f"{path.name}, row {n}: unknown category '{cell(row, i_cat)}' "
                             f"(use one of {' '.join(CATEGORIES)})")
        forms = {tag: cell(row, i) for tag, i in case_cols.items() if cell(row, i)}
        d.entries.append(Entry(
            term=term,
            category=cat,
            aliases=tuple(_split(cell(row, i_alias))),
            generic=cell(row, i_gen) or None,
            forms=forms,
        ))
    # Deduplicate the protect list, keeping order.
    d.protect = list(dict.fromkeys(p for p in d.protect if p))
    return d


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #

def create_dictionary(path: Path, rows: list[dict]) -> None:
    """A new dictionary file with the standard header."""
    path = Path(path)
    data = [list(HEADER)] + [[r.get(h, "") or "" for h in HEADER] for r in rows]
    if path.suffix.lower() == ".csv":
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f).writerows(data)
    else:
        xlsx_lite.write_workbook(path, {"dictionary": data})


def _load_raw(path: Path):
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8-sig") as f:
            return {"dictionary": [list(r) for r in csv.reader(f)]}, "dictionary"
    sheets = xlsx_lite.read_sheets(path)
    main = next((n for n in sheets if n.strip().lower() != "protect"), None) or "dictionary"
    sheets.setdefault(main, [])
    return sheets, main


def _save_raw(path: Path, sheets, main, original=None) -> None:
    """Write the dictionary back. An existing .xlsx is edited cell by cell (with
    `original`, the rows as read), so drop-down lists, formulas and column widths
    stay; a .bak copy is kept."""
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    if path.suffix.lower() == ".csv":
        with path.open("w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f).writerows(sheets[main])
    elif original is not None and path.exists():
        changes = {}
        for ri, row in enumerate(sheets[main]):
            old = original[ri] if ri < len(original) else []
            for ci, value in enumerate(row):
                if (old[ci] if ci < len(old) else "") != value:
                    changes[(ri, ci)] = value
        xlsx_lite.update_cells(path, main, changes)
    else:
        xlsx_lite.write_workbook(path, sheets)


def add_entries(path: Path, rows: list[dict]) -> int:
    """Append rows (term, category, aliases, generic) and aliases of existing terms.

    A row with `parent` set adds its `term` as an alias of that dictionary term.
    Returns the number of terms/aliases added. A `.bak` copy is kept.
    """
    path = Path(path)
    sheets, main = _load_raw(path)
    rows_data = sheets[main]
    original = [list(r) for r in rows_data] if rows_data else None
    if not any(any((c or "").strip() for c in r) for r in rows_data):
        rows_data.append(list(HEADER))
    # The header is the first non-empty row (as load_dictionary reads it).
    h = next(i for i, r in enumerate(rows_data) if any((c or "").strip() for c in r))
    header = [(c or "").strip().lower() for c in rows_data[h]]
    for name in ("term", "category", "aliases", "generic"):
        if name not in header and not ("find" in header and name == "term"):
            header.append(name)
            rows_data[h].append(name)
    i_term = header.index("term") if "term" in header else header.index("find")
    i_alias = header.index("aliases")

    def norm(s):
        return s.strip().lower().replace("ё", "е")

    index = {}
    for k, r in enumerate(rows_data[1:], start=1):
        if i_term < len(r) and r[i_term].strip():
            index[norm(r[i_term])] = k
    added = 0
    for row in rows:
        term = (row.get("term") or "").strip()
        if not term:
            continue
        parent = row.get("parent")
        if parent and norm(parent) in index:
            r = rows_data[index[norm(parent)]]
            while len(r) <= i_alias:
                r.append("")
            current = _split(r[i_alias])
            if norm(term) not in {norm(a) for a in current} and norm(term) != norm(parent):
                current.append(term)
                r[i_alias] = "; ".join(current)
                added += 1
            continue
        if norm(term) in index:
            continue
        new = [""] * len(header)
        new[i_term] = term
        for name in ("category", "aliases", "generic"):
            if row.get(name):
                new[header.index(name)] = row[name]
        rows_data.append(new)
        index[norm(term)] = len(rows_data) - 1
        added += 1
    if added:
        _save_raw(path, sheets, main, original)
    return added


# --------------------------------------------------------------------------- #
# dict apply: the agent's approved table
# --------------------------------------------------------------------------- #

class TableError(ValueError):
    """`dict apply` refused; `problems` lists every reason. Nothing was written."""

    def __init__(self, message: str, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = list(problems) if problems else [message]


def _listify(value) -> list[str]:
    """A list, or a `;`-separated string (the dictionary's own convention)."""
    if value is None:
        return []
    if isinstance(value, str):
        return _split(value)
    if isinstance(value, (list, tuple)):
        out = []
        for v in value:
            if v is None:
                continue
            out.extend(_split(str(v)))
        return out
    return _split(str(value))


def _nkey(s: str) -> str:
    from ..morph import normalize
    return " ".join(normalize(s).split())


def _letter_count(s: str) -> int:
    return sum(1 for c in s if c.isalpha())


def _backup_path(path: Path, now) -> Path:
    stamp = now.strftime("%Y-%m-%d_%H%M")
    n = 1
    while True:
        tail = "" if n == 1 else f"_{n}"
        cand = path.with_name(f"{path.stem}.{stamp}{tail}.bak{path.suffix}")
        if not cand.exists():
            return cand
        n += 1


def _validate_table(table, existing: Dictionary) -> tuple[list[dict], list[str]]:
    """Clean rows and the list of problems (empty when the table can be applied)."""
    from .. import morph
    from .matcher import Matcher
    problems: list[str] = []
    if not isinstance(table, list):
        return [], ["the table must be a JSON list of rows {term, category, aliases, generic, protect}"]
    clean: list[dict] = []
    for n, row in enumerate(table, 1):
        if not isinstance(row, dict):
            problems.append(f"row {n}: not an object")
            continue
        term = " ".join(str(row.get("term") or "").split())
        cat = str(row.get("category") or "TERM").strip().upper()
        label = f"row {n} ({term})" if term else f"row {n}"
        if not term:
            problems.append(f"row {n}: empty term")
        elif _letter_count(term) < 2:
            problems.append(f"{label}: the term is shorter than 2 letters")
        if cat not in CATEGORIES:
            problems.append(f"{label}: unknown category '{row.get('category')}' "
                            f"(use one of {' '.join(CATEGORIES)})")
        aliases = [" ".join(a.split()) for a in _listify(row.get("aliases"))]
        for a in aliases:
            if _letter_count(a) < 2:
                problems.append(f"{label}: alias '{a}' is shorter than 2 letters")
        from .patterns import LEGAL, split_generic
        for sp in ([term] if term else []) + aliases:
            head, rest = split_generic(sp)
            if head and not rest:
                problems.append(f"{label}: '{sp}' is only generic words (job title, department, "
                                f"team, legal form…); generic words are never hidden — drop it")
            elif head and (head[:1].islower() or head.split()[0] in LEGAL):
                problems.append(f"{label}: '{sp}' starts with the generic word(s) '{head}', which "
                                f"stay in the text; use only the name: '{rest}'")
        protect = [" ".join(p.split()) for p in _listify(row.get("protect"))]
        generic = row.get("generic", None)
        if generic is not None:
            generic = " ".join(str(generic).split())
        clean.append({"term": term, "category": cat, "aliases": aliases, "protect": protect,
                      "generic": generic, "has_generic": generic is not None})
    if problems:
        return clean, problems

    # One surface text, one category (inside the incoming table).
    seen: dict[str, dict[str, str]] = {}
    for r in clean:
        for sp in [r["term"], *r["aliases"]]:
            seen.setdefault(_nkey(sp), {}).setdefault(r["category"], sp)
    for k, cats in seen.items():
        if len(cats) > 1:
            text = next(iter(cats.values()))
            problems.append(f"'{text}' is given two categories ({', '.join(sorted(cats))}); make one "
                            f"of them longer and specific (e.g. 'банк «{text}»' ORG, '{text} Иван' PER)")

    # An alias of an existing row can't come back under another category (a term
    # can: that is a category correction, see apply_table).
    alias_of: dict[str, Entry] = {}
    term_of: dict[str, list[Entry]] = {}
    for e in existing.entries:
        term_of.setdefault(_nkey(e.term), []).append(e)
        for a in e.aliases:
            if _nkey(a) != _nkey(e.term):
                alias_of.setdefault(_nkey(a), e)
    for r in clean:
        for i, sp in enumerate([r["term"], *r["aliases"]]):
            k = _nkey(sp)
            owner = alias_of.get(k)
            if owner is not None and owner.category != r["category"] and k not in term_of:
                problems.append(f"'{sp}' is already an alias of '{owner.term}' ({owner.category}); it "
                                f"can't also be {r['category']}. Change the category of '{owner.term}' "
                                f"instead, or make one of them longer and specific")
            elif i > 0 and k in term_of and k != _nkey(r["term"]) and \
                    all(e.category != r["category"] for e in term_of[k]):
                cats = ", ".join(sorted({e.category for e in term_of[k]}))
                problems.append(f"alias '{sp}' is already a dictionary term ({cats}); it can't also "
                                f"be {r['category']}. Make one of them longer and specific")

    # Protect words never hide a term, an alias or one of their forms.
    new_protect = [p for r in clean for p in r["protect"]]
    all_protect = list(dict.fromkeys(list(existing.protect) + new_protect))
    incoming = [Entry(r["term"], r["category"], tuple(r["aliases"])) for r in clean]
    entries = list(existing.entries) + incoming
    surfaces: list[tuple[str, str]] = []  # (spelling it belongs to, form)
    for e in entries:
        for sp in [e.term, *e.aliases]:
            surfaces.append((sp, sp))
            for _, form in morph.match_forms(sp, e.category):
                surfaces.append((sp, form))
    keys = Matcher(Dictionary(entries=entries, protect=[])).keys()
    new_keys = {_nkey(p) for p in new_protect}
    incoming_spellings = {_nkey(sp) for e in incoming for sp in [e.term, *e.aliases]}
    reported: set[tuple[str, str]] = set()
    for p in all_protect:
        pm = Matcher(Dictionary(protect=[p]))
        is_new = _nkey(p) in new_keys
        for sp, form in surfaces:
            if not is_new and _nkey(sp) not in incoming_spellings:
                continue  # an old protect word vs an old term: not this table's business
            if (_nkey(p) == _nkey(form) or pm.protected_spans(morph.normalize(form))) \
                    and (p, sp) not in reported:
                reported.add((p, sp))
                problems.append(f"protect word '{p}' would hide '{sp}' (the term, an alias or one of "
                                f"its forms); drop it or make it more specific")
        if is_new and _nkey(p) in keys and not any(rp == p for rp, _ in reported):
            reported.add((p, p))
            problems.append(f"protect word '{p}' is a form of a dictionary term")
    return clean, problems


def apply_table(path: Path, table: list[dict], now=None) -> dict:
    """Add or update dictionary rows from the agent's approved table.

    Rows are looked up by (term, category): the same pair is updated (aliases
    merged, `generic` replaced when given, `""` clears it, missing/null keeps it);
    a known term under another category is a correction: that row's category is
    changed (reported in `notes`, counted in `updated`); a new term is added as a
    row. An alias of an existing row given under another category is refused. Protect words go into the protect column.
    Everything is validated first; on any problem nothing is written. The
    workbook is edited cell by cell on a copy that replaces the file, after a
    dated backup (`dictionary.2026-12-10_1530.bak.xlsx`).
    """
    import os
    import tempfile
    from datetime import datetime

    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise TableError(f"dict apply writes .xlsx dictionaries only; convert {path.name} to .xlsx "
                         f"(open it in Excel, Save As .xlsx) and try again")
    if not path.exists():
        raise TableError(f"dictionary not found: {path}")
    existing = load_dictionary(path)
    clean, problems = _validate_table(table, existing)
    if problems:
        raise TableError(f"the table was not applied ({len(problems)} problem(s)); nothing was written",
                         problems)
    if not os.access(path, os.W_OK):
        raise TableError(f"{path.name} is not writable — close it in Excel and try again")

    sheets, main = _load_raw(path)
    rows_data = sheets[main]
    original = [list(r) for r in rows_data]
    if not any(any((c or "").strip() for c in r) for r in rows_data):
        rows_data.append(list(HEADER))
    # The header is the first non-empty row (as load_dictionary reads it).
    h = next(i for i, r in enumerate(rows_data) if any((c or "").strip() for c in r))
    header = [(c or "").strip().lower() for c in rows_data[h]]
    # A v1 rules file (find/replace) keeps its columns: `find` is the term,
    # `replace` the generic word.
    v1 = "term" not in header and "find" in header
    needed = ("category", "aliases", "replace" if v1 else "generic", "protect")
    for name in (() if v1 else ("term",)) + needed:
        if name not in header:
            header.append(name)
            rows_data[h].append(name)
    i_term = header.index("find" if v1 else "term")
    i_cat, i_alias = header.index("category"), header.index("aliases")
    i_gen = header.index("replace" if v1 else "generic")
    i_prot = header.index("protect")
    width = len(header)

    def cell(r, i):
        return (r[i] if i < len(r) else "") or ""

    def put(r, i, value):
        while len(r) <= i:
            r.append("")
        r[i] = value

    index: dict[tuple[str, str], int] = {}
    cats_of: dict[str, set[str]] = {}
    for k, r in enumerate(rows_data[h + 1:], start=h + 1):
        term = cell(r, i_term).strip()
        if term:
            cat = cell(r, i_cat).strip().upper() or "TERM"
            index.setdefault((_nkey(term), cat), k)
            cats_of.setdefault(_nkey(term), set()).add(cat)

    added = updated = protect_added = 0
    notes: list[str] = []
    for row in clean:
        key = (_nkey(row["term"]), row["category"])
        others = sorted(cats_of.get(key[0], set()) - {row["category"]})
        if key not in index and others:
            # The same term under another category: the user corrects the category.
            old_key = (key[0], others[0])
            k = index.pop(old_key)
            put(rows_data[k], i_cat, row["category"])
            index[key] = k
            cats_of[key[0]].discard(others[0])
            cats_of[key[0]].add(row["category"])
            notes.append(f"'{row['term']}': category changed from {others[0]} to {row['category']}")
            changed_cat = True
        else:
            changed_cat = False
        if key in index:
            r = rows_data[index[key]]
            before = list(r)
            current = _split(cell(r, i_alias))
            have = {_nkey(a) for a in current} | {key[0]}
            for a in row["aliases"]:
                if _nkey(a) not in have:
                    current.append(a)
                    have.add(_nkey(a))
            if current != _split(cell(r, i_alias)):
                put(r, i_alias, "; ".join(current))
            if row["has_generic"] and cell(r, i_gen) != row["generic"]:
                put(r, i_gen, row["generic"])
            if r != before or changed_cat:
                updated += 1
            continue
        new = [""] * width
        new[i_term] = row["term"]
        new[i_cat] = row["category"]
        if row["aliases"]:
            seen_a: list[str] = []
            for a in row["aliases"]:
                if _nkey(a) != key[0] and _nkey(a) not in {_nkey(x) for x in seen_a}:
                    seen_a.append(a)
            new[i_alias] = "; ".join(seen_a)
        if row["generic"]:
            new[i_gen] = row["generic"]
        rows_data.append(new)
        index[key] = len(rows_data) - 1
        cats_of.setdefault(key[0], set()).add(row["category"])
        added += 1

    # Protect words: one per cell of the protect column, filling empty cells top-down.
    have_protect = {_nkey(p) for p in existing.protect}
    free = [k for k in range(h + 1, len(rows_data)) if not cell(rows_data[k], i_prot).strip()]
    for row in clean:
        for p in row["protect"]:
            if _nkey(p) in have_protect:
                continue
            have_protect.add(_nkey(p))
            if free:
                put(rows_data[free.pop(0)], i_prot, p)
            else:
                new = [""] * width
                new[i_prot] = p
                rows_data.append(new)
            protect_added += 1

    when = now or datetime.now()
    backup = _backup_path(path, when)
    tmp = None
    try:
        shutil.copy2(path, backup)
        fd, tmp_name = tempfile.mkstemp(prefix=".dictionary.", suffix=path.suffix, dir=str(path.parent))
        os.close(fd)
        tmp = Path(tmp_name)
        shutil.copy2(path, tmp)
        changes = {}
        for ri, r in enumerate(rows_data):
            old = original[ri] if ri < len(original) else []
            for ci, value in enumerate(r):
                if (old[ci] if ci < len(old) else "") != value:
                    changes[(ri, ci)] = value
        if changes:
            xlsx_lite.update_cells(tmp, main, changes)
        os.replace(tmp, path)
        tmp = None
    except OSError as exc:
        raise TableError(f"{path.name} is not writable — close it in Excel and try again ({exc})") from exc
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()
    return {"added": added, "updated": updated, "protect_added": protect_added,
            "backup": str(backup), "notes": notes}
