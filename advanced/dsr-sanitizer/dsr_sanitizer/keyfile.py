"""Per-run Excel key file: everything needed to restore one document.

Sheet `key`: code | category | original | nom gen dat acc ins loc |
nom.pl … loc.pl | inv. Several spellings of one form are joined by ` ¦ `
(variant n = position n). Sheet `meta`: source file, sha256, date, tool version.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import __version__, xlsx_lite
from .morph import CASES, PLURAL_TAGS
from .vault import VaultEntry

FORM_COLUMNS = list(CASES) + list(PLURAL_TAGS) + ["inv"]
COLUMNS = ["code", "category", "original"] + FORM_COLUMNS
SEP = " ¦ "
KIND = "dsr-sanitizer.key"


@dataclass
class KeyFile:
    path: Path | None = None
    entries: dict[str, VaultEntry] = field(default_factory=dict)
    meta: dict[str, str] = field(default_factory=dict)

    def get(self, code: str) -> VaultEntry | None:
        return self.entries.get(code.upper())


def write_key(path: Path, entries: list[VaultEntry], meta: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [list(COLUMNS)]
    for e in entries:
        row = [e.code, e.category, e.lemma]
        for tag in FORM_COLUMNS:
            row.append(SEP.join(e.forms.get(tag, [])))
        rows.append(row)
    meta_rows = [["field", "value"], ["kind", KIND], ["tool version", __version__]]
    for k, v in meta.items():
        meta_rows.append([str(k), str(v)])
    xlsx_lite.write_workbook(path, {"key": rows, "meta": meta_rows})
    try:
        path.chmod(0o600)
    except OSError:
        pass


def read_key(path: Path) -> KeyFile:
    path = Path(path)
    sheets = xlsx_lite.read_sheets(path)
    if "key" not in sheets:
        raise ValueError(f"{path.name} is not a DSR-sanitizer key file (no 'key' sheet)")
    rows = sheets["key"]
    if not rows:
        raise ValueError(f"{path.name}: the key sheet is empty")
    header = [c.strip().lower() for c in rows[0]]
    if "code" not in header:
        raise ValueError(f"{path.name}: the key sheet has no 'code' column")
    kf = KeyFile(path=path)

    def cell(row, name):
        if name not in header:
            return ""
        i = header.index(name)
        return row[i] if i < len(row) else ""

    for row in rows[1:]:
        code = cell(row, "code").strip()
        if not code:
            continue
        forms = {}
        for tag in FORM_COLUMNS:
            value = cell(row, tag)
            if value:
                forms[tag] = value.split(SEP)
        kf.entries[code.upper()] = VaultEntry(
            code=code, category=cell(row, "category") or code.split("-")[0],
            lemma=cell(row, "original"), source="key", forms=forms)
    for row in sheets.get("meta", [])[1:]:
        if row and row[0]:
            kf.meta[row[0]] = row[1] if len(row) > 1 else ""
    return kf
