"""Minimal .xlsx reader/writer (standard library) for the dictionary and key files."""

from __future__ import annotations

import posixpath
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from . import xmlutil

S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
PKG_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def _col_index(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref.upper())
    n = 0
    for ch in letters.group(0) if letters else "A":
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _text_of(el) -> str:
    """Text of an `si` / `is` element: plain `t` plus rich-text runs, no phonetics."""
    parts = []

    def walk(node):
        for child in node:
            name = xmlutil.local(child.tag)
            if name == "rPh":
                continue
            if name == "t":
                parts.append(child.text or "")
            else:
                walk(child)

    walk(el)
    return "".join(parts)


def _number_text(v: str) -> str:
    if re.fullmatch(r"-?\d+\.0+", v):
        return v.split(".")[0]
    return v


def read_sheets(path) -> dict[str, list[list[str]]]:
    """Every sheet as rows of strings (shared, inline and numeric cells all as text)."""
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        wb = xmlutil.fromstring(zf.read("xl/workbook.xml"))
        rels = {}
        rels_name = "xl/_rels/workbook.xml.rels"
        if rels_name in names:
            for rel in xmlutil.fromstring(zf.read(rels_name)):
                target = rel.get("Target", "")
                if target.startswith("/"):
                    target = target[1:]
                else:
                    target = posixpath.normpath(posixpath.join("xl", target))
                rels[rel.get("Id")] = target
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in xmlutil.fromstring(zf.read("xl/sharedStrings.xml")).iter(S + "si"):
                shared.append(_text_of(si))
        result: dict[str, list[list[str]]] = {}
        sheets_el = wb.find(S + "sheets")
        for sheet in (sheets_el if sheets_el is not None else []):
            name = sheet.get("name")
            target = rels.get(sheet.get(R_ID))
            if not target or target not in names:
                result[name] = []
                continue
            root = xmlutil.fromstring(zf.read(target))
            rows: list[list[str]] = []
            data = root.find(S + "sheetData")
            for row in (data if data is not None else []):
                rnum = int(row.get("r", len(rows) + 1)) - 1
                while len(rows) < rnum:
                    rows.append([])
                cells: list[str] = []
                for pos, c in enumerate(row.iter(S + "c")):
                    col = _col_index(c.get("r")) if c.get("r") else pos
                    t = c.get("t")
                    if t == "inlineStr":
                        is_el = c.find(S + "is")
                        val = _text_of(is_el) if is_el is not None else ""
                    else:
                        v = c.find(S + "v")
                        raw = v.text if v is not None and v.text is not None else ""
                        if t == "s":
                            val = shared[int(raw)] if raw.strip().isdigit() and int(raw) < len(shared) else ""
                        elif t in ("str", "e"):
                            val = raw
                        elif t == "b":
                            val = "TRUE" if raw == "1" else "FALSE"
                        else:
                            val = _number_text(raw)
                    while len(cells) < col:
                        cells.append("")
                    cells.append(val)
                rows.append(cells)
            result[name] = rows
    return result


_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    '{sheets}</Types>'
)
_SHEET_CT = ('<Override PartName="/xl/worksheets/sheet{n}.xml" '
             'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>')
_ROOT_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    '</Relationships>'
)
_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    '</styleSheet>'
)

_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _sheet_xml(rows: list[list[str]], bold_header: bool) -> str:
    out = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
           '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">']
    if rows:
        out.append('<sheetViews><sheetView workbookViewId="0">'
                   '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
                   '</sheetView></sheetViews>')
    width = max((len(r) for r in rows), default=0)
    if width:
        out.append(f'<cols><col min="1" max="{width}" width="24" customWidth="1"/></cols>')
    out.append("<sheetData>")
    for ri, row in enumerate(rows, start=1):
        out.append(f'<row r="{ri}">')
        for ci, value in enumerate(row):
            if value is None or value == "":
                continue
            ref = f"{_col_letter(ci)}{ri}"
            style = ' s="1"' if bold_header and ri == 1 else ""
            text = _ILLEGAL.sub("", str(value))
            space = ' xml:space="preserve"' if text != text.strip() or "\n" in text else ""
            out.append(f'<c r="{ref}" t="inlineStr"{style}><is><t{space}>{escape(text)}</t></is></c>')
        out.append("</row>")
    out.append("</sheetData></worksheet>")
    return "".join(out)


def write_workbook(path, sheets: dict[str, list[list[str]]], bold_header: bool = True) -> None:
    """A minimal valid .xlsx with inline strings and a frozen header row."""
    path = Path(path)
    names = list(sheets) or ["Sheet1"]
    wb = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
          '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
          'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>']
    rels = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">']
    for i, name in enumerate(names, start=1):
        wb.append(f'<sheet name="{escape(name, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>')
        rels.append(f'<Relationship Id="rId{i}" '
                    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                    f'Target="worksheets/sheet{i}.xml"/>')
    n = len(names)
    rels.append(f'<Relationship Id="rId{n + 1}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
                'Target="styles.xml"/>')
    wb.append("</sheets></workbook>")
    rels.append("</Relationships>")
    ct = _CONTENT_TYPES.replace("{sheets}", "".join(_SHEET_CT.format(n=i) for i in range(1, n + 1)))
    tmp = path.with_name(path.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct)
        zf.writestr("_rels/.rels", _ROOT_RELS)
        zf.writestr("xl/workbook.xml", "".join(wb))
        zf.writestr("xl/_rels/workbook.xml.rels", "".join(rels))
        zf.writestr("xl/styles.xml", _STYLES)
        for i, name in enumerate(names, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", _sheet_xml(sheets.get(name, []), bold_header))
    tmp.replace(path)


def update_cells(path, sheet_name: str, changes: dict) -> None:
    """Write text into single cells of an existing workbook, in place.

    `changes`: {(row index, column index) (0-based): text}. Every other part of
    the workbook (other cells and their formulas, drop-down lists, column widths,
    styles) is kept: only the changed cells become inline strings."""
    import xml.etree.ElementTree as ET

    from .formats.ooxml import Package
    path = Path(path)
    pkg = Package.open(path)
    wb = pkg.read_xml("xl/workbook.xml")
    rels = {r["Id"]: r["part"] for r in pkg.relationships("xl/workbook.xml")}
    sheets_el = wb.find(S + "sheets")
    part = None
    for sh in (sheets_el if sheets_el is not None else []):
        if sh.get("name") == sheet_name:
            part = rels.get(sh.get(R_ID))
    if not part or not pkg.has(part):
        raise ValueError(f"{path.name}: no sheet '{sheet_name}'")
    root = pkg.read_xml(part)
    data = root.find(S + "sheetData")
    if data is None:
        data = ET.SubElement(root, S + "sheetData")
    rows = {}
    for r in data.findall(S + "row"):
        if r.get("r"):
            rows[int(r.get("r"))] = r
    for (ri, ci), value in sorted(changes.items()):
        rnum = ri + 1
        row = rows.get(rnum)
        if row is None:
            row = ET.Element(S + "row", {"r": str(rnum)})
            after = [n for n in rows if n < rnum]
            pos = list(data).index(rows[max(after)]) + 1 if after else 0
            data.insert(pos, row)
            rows[rnum] = row
        ref = f"{_col_letter(ci)}{rnum}"
        cells = list(row.findall(S + "c"))
        cell = next((c for c in cells if c.get("r") == ref), None)
        if cell is None:
            cell = ET.Element(S + "c", {"r": ref})
            later = [i for i, c in enumerate(list(row)) if c.tag == S + "c" and c.get("r")
                     and _col_index(c.get("r")) > ci]
            row.insert(later[0] if later else len(list(row)), cell)
        else:
            style = cell.get("s")
            for child in list(cell):
                cell.remove(child)
            cell.attrib.clear()
            cell.set("r", ref)
            if style:
                cell.set("s", style)
        text = _ILLEGAL.sub("", str(value))
        if not text:
            continue
        cell.set("t", "inlineStr")
        t = ET.SubElement(ET.SubElement(cell, S + "is"), S + "t")
        t.text = text
        if text != text.strip() or "\n" in text:
            t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    dim = root.find(S + "dimension")
    if dim is not None and changes:
        last_row = max(rows) if rows else 1
        last_col = max([ci for _, ci in changes] + [_col_index(dim.get("ref", "A1").split(":")[-1])])
        dim.set("ref", f"A1:{_col_letter(last_col)}{last_row}")
    pkg.write_xml(part)
    pkg.save(path)
