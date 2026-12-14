"""Excel (.xlsx, .xlsm) adapter on the OOXML rewriter.

Covers cell text (shared and inline strings, rich text), cached formula
strings, sheet names (safe token form, formulas and defined names follow the
rename), formulas' string literals, defined names (name form), comments and
threaded comments, drawings and text boxes, charts, tables, pivot tables and
caches, hyperlinks, header/footer text, document properties. `vbaProject.bin`
is never touched.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Iterator

from ..xmlutil import local
from . import office
from .ooxml import FLAVOURS, R, S, Ctx, Package

_S = f"{{{S}}}"
_QUOTED = re.compile(r'"([^"]*)"')
_R_ID = f"{{{R}}}id"
# Header/footer control codes: section (&L &C &R), fields (&P &N &D &T &F &A &Z &G),
# styles (&B &I &U &E &S &X &Y &H &O), font (&"Arial,Bold"), size (&12),
# colour (&KFF0000, &K01+000) and a literal ampersand (&&).
HF_CODE = re.compile(r'&(?:"[^"]*"?|\d+|K(?:[0-9A-Fa-f]{6}|\d\d[S+-]\d{3})|.|$)', re.S)
HF_TAGS = ("oddHeader", "oddFooter", "evenHeader", "evenFooter", "firstHeader", "firstFooter")


def split_header_footer(value: str) -> list[tuple[bool, str]]:
    """`&L&"Arial,Bold"&12Лютик&CСтр. &P` → [(code?, piece), …]; the pieces join back."""
    out: list[tuple[bool, str]] = []
    pos = 0
    for m in HF_CODE.finditer(value):
        if m.start() > pos:
            out.append((False, value[pos:m.start()]))
        out.append((True, m.group(0)))
        pos = m.end()
    if pos < len(value):
        out.append((False, value[pos:]))
    return out


def header_footer_text(ctx: Ctx, value: str | None, location: str) -> str | None:
    """Run `ctx.text` on the text pieces of a header/footer; the codes stay as they are."""
    if not value or "&" not in value:
        return ctx.text(value, location)
    return "".join(piece if code else (ctx.text(piece, location) or piece)
                   for code, piece in split_header_footer(value))


def load(path: Path) -> office.OfficeDoc:
    return office.OfficeDoc(Package.open(path), "xlsx")


def _sheet_parts(pkg: Package) -> list[tuple[str, str]]:
    """(sheet name, part) in workbook order."""
    wb = pkg.read_xml("xl/workbook.xml")
    rels = {r["Id"]: r["part"] for r in pkg.relationships("xl/workbook.xml")}
    out = []
    sheets = wb.find(_S + "sheets")
    for sh in (sheets if sheets is not None else []):
        part = rels.get(sh.get(_R_ID))
        if part and pkg.has(part):
            out.append((sh.get("name"), part))
    return out


def rename_map(doc: office.OfficeDoc) -> dict[str, str]:
    """Old sheet name → new, from the last transform."""
    return dict(doc.sheet_map)


def walk(doc: office.OfficeDoc, ctx: Ctx, prefix: str = "") -> None:
    pkg = doc.pkg
    if not pkg.has("xl/workbook.xml"):
        return
    sheet_parts = _sheet_parts(pkg)  # before renaming: names as in the file
    wb = pkg.read_xml("xl/workbook.xml")
    wb_changed = False

    # 1. Sheet names (safe form); formulas follow through sheet_map.
    sheets_el = wb.find(_S + "sheets")
    sheet_map: dict[str, str] = {}
    sheets = list(sheets_el) if sheets_el is not None else []
    taken = {s.get("name", "").casefold() for s in sheets}
    for i, sh in enumerate(sheets, start=1):
        old = sh.get("name", "")
        new = ctx.text(old, f"{prefix}sheet name:{i}", form="sheet")
        if ctx.collecting or new == old:
            continue
        taken.discard(old.casefold())
        final = office.legal_sheet_title(new, taken)
        if final != new:
            doc.notices.append("a sheet name was shortened to fit Excel's 31-character limit")
        taken.add(final.casefold())
        sh.set("name", final)
        sheet_map[old] = final
        wb_changed = True
    doc.sheet_map = sheet_map

    # 2. Defined names (name form) and their formulas; table names join the map.
    name_map: dict[str, str] = {}
    dns = list(wb.iter(_S + "definedName"))
    if ctx.collecting:  # detection sees defined names and formula literals too
        for dn in dns:
            name = dn.get("name", "")
            if name and not name.startswith("_xlnm."):
                ctx.text(name.replace("_", " "), f"{prefix}defined name")
            office.formula(ctx, dn.text, f"{prefix}defined name", sheet_map, {})
    else:
        for dn in dns:
            name = dn.get("name", "")
            if name.startswith("_xlnm.") or not name:
                continue
            new = ctx.text(name, f"{prefix}defined name", form="name")
            if new != name:
                name_map[name] = new
                dn.set("name", new)
                wb_changed = True
        for name, part in sheet_parts:
            for rel in pkg.relationships(part):
                if rel["Type"].endswith("/table") and rel["part"] and pkg.has(rel["part"]):
                    troot = pkg.read_xml(rel["part"])
                    for attr in ("name", "displayName"):
                        v = troot.get(attr)
                        new = ctx.text(v, f"{prefix}table name", form="name")
                        if v and new != v:
                            name_map[v] = new
        for dn in dns:
            new = office.formula(ctx, dn.text, f"{prefix}defined name", sheet_map, name_map)
            if new != dn.text:
                dn.text = new
                wb_changed = True
    doc.name_map = name_map
    if wb_changed:
        pkg.write_xml("xl/workbook.xml")

    # 3. Shared strings (each `si` is one paragraph).
    para, text, skip = FLAVOURS["s"]
    if pkg.has("xl/sharedStrings.xml"):
        root = pkg.read_xml("xl/sharedStrings.xml")
        if ctx.paragraphs(root, f"{prefix}cells", para, text, skip) > 0:
            pkg.write_xml("xl/sharedStrings.xml")

    # 4. Worksheets: inline strings, cached string results, formulas, hyperlinks, header/footer.
    for i, (sheet_name, part) in enumerate(sheet_parts, start=1):
        root = pkg.read_xml(part)
        loc = f"{prefix}sheet{i}"
        changed = False
        for c in root.iter(_S + "c"):
            t = c.get("t")
            if t == "inlineStr":
                is_el = c.find(_S + "is")
                before = _si_text(is_el) if is_el is not None and not ctx.collecting else ""
                if is_el is not None and ctx.paragraphs(is_el, loc, para, text, skip) > 0:
                    changed = True
                    # Restore: a cell that held only a code and now holds a number was a
                    # number before sanitizing; it becomes a number again.
                    after = _si_text(is_el)
                    if _ONE_CODE.fullmatch(before.strip()) and _PLAIN_NUMBER.fullmatch(after):
                        c.remove(is_el)
                        del c.attrib["t"]
                        v_el = c.makeelement(_S + "v", {})
                        v_el.text = after
                        c.append(v_el)
            elif t == "str":
                v = c.find(_S + "v")
                if v is not None and v.text:
                    new = ctx.text(v.text, f"{loc} formula result")
                    if new != v.text:
                        v.text = new
                        changed = True
            elif t in (None, "n") and not ctx.collecting and c.find(_S + "f") is None:
                # A number (a passport or account number in a column the user chose to
                # hide): when it is replaced, the cell becomes text holding the code.
                v = c.find(_S + "v")
                if v is not None and v.text and len(v.text) >= 2:
                    new = ctx.text(v.text, f"{loc} number")
                    if new != v.text:
                        c.remove(v)
                        c.set("t", "inlineStr")
                        is_el = c.makeelement(_S + "is", {})
                        t_el = is_el.makeelement(_S + "t", {})
                        t_el.text = new
                        is_el.append(t_el)
                        c.append(is_el)
                        changed = True
        # (collecting mode: every call below only records the texts for detection)
        for el in root.iter():
            ln = local(el.tag)
            if ln in ("f", "formula", "formula1", "formula2") and el.text:
                new = office.formula(ctx, el.text, f"{loc} formula", sheet_map, name_map)
                if new != el.text:
                    el.text = new
                    changed = True
        for hl in root.iter(_S + "hyperlink"):
            for attr in ("display", "tooltip"):
                v = hl.get(attr)
                new = ctx.text(v, f"{loc} hyperlink")
                if v and new != v:
                    hl.set(attr, new)
                    changed = True
            v = hl.get("location")
            if v:
                new = office.formula(ctx, v, f"{loc} hyperlink", sheet_map, name_map)
                if new != v:
                    hl.set("location", new)
                    changed = True
        hf = root.find(_S + "headerFooter")
        if hf is not None:
            for el in hf:
                new = header_footer_text(ctx, el.text, f"{loc} header/footer")
                if new != el.text:
                    el.text = new
                    changed = True
        if changed:
            pkg.write_xml(part)

    # 5. Comments (legacy notes) and threaded comments.
    for name in office.sorted_parts(pkg, r"^xl/(?:comments[^/]*|comments/[^/]+)\.xml$"):
        root = pkg.read_xml(name)
        if ctx.paragraphs(root, f"{prefix}comments", para, text, skip) > 0:
            pkg.write_xml(name)
    for name in office.sorted_parts(pkg, r"^xl/threadedComments/[^/]+\.xml$"):
        root = pkg.read_xml(name)
        changed = False
        for el in root.iter():
            if local(el.tag) == "text" and el.text:
                new = ctx.text(el.text, f"{prefix}threaded comments")
                if new != el.text:
                    el.text = new
                    changed = True
        if changed:
            pkg.write_xml(name)

    # 6. Drawings (shapes, text boxes, alt text).
    for name in office.sorted_parts(pkg, r"^xl/drawings/drawing[^/]*\.xml$"):
        office.drawing_part(ctx, pkg, name, prefix + "drawing")

    # 7. Tables: names (name form) and column names (must equal the header cells).
    if not ctx.collecting:
        for name in office.sorted_parts(pkg, r"^xl/tables/[^/]+\.xml$"):
            root = pkg.read_xml(name)
            changed = False
            for attr in ("name", "displayName"):
                v = root.get(attr)
                if v and v in name_map:
                    root.set(attr, name_map[v])
                    changed = True
            for col in root.iter(_S + "tableColumn"):
                v = col.get("name")
                new = ctx.text(v, f"{prefix}table column")
                if v and new != v:
                    col.set("name", new)
                    changed = True
            for el in root.iter(_S + "calculatedColumnFormula"):
                new = office.formula(ctx, el.text, f"{prefix}table formula", sheet_map, name_map)
                if new != el.text:
                    el.text = new
                    changed = True
            if changed:
                pkg.write_xml(name)

        # 8. Pivot caches and pivot tables (field names, cached items).
        for name in office.sorted_parts(pkg, r"^xl/pivotCache/[^/]+\.xml$"):
            root = pkg.read_xml(name)
            changed = False
            for el in root.iter():
                ln = local(el.tag)
                if ln == "cacheField":
                    attrs = ("name", "caption")
                elif ln == "s":
                    attrs = ("v",)
                elif ln == "worksheetSource":
                    v = el.get("sheet")
                    if v:
                        new = sheet_map.get(v) or office.sheet_mapper(ctx, sheet_map, "pivot")(v)
                        if new != v:
                            el.set("sheet", new)
                            changed = True
                    attrs = ("name",)
                else:
                    continue
                for attr in attrs:
                    v = el.get(attr)
                    new = ctx.text(v, f"{prefix}pivot cache")
                    if v and new != v:
                        el.set(attr, new)
                        changed = True
            if changed:
                pkg.write_xml(name)
        for name in office.sorted_parts(pkg, r"^xl/pivotTables/[^/]+\.xml$"):
            root = pkg.read_xml(name)
            changed = False
            for el in root.iter():
                for attr in ("name", "caption", "n", "dataCaption"):
                    v = el.get(attr)
                    if v and not v.isdigit():
                        new = ctx.text(v, f"{prefix}pivot table")
                        if new != v:
                            el.set(attr, new)
                            changed = True
            if changed:
                pkg.write_xml(name)

    # 9. Number formats: quoted literal text in formatCode (`"Лютик" 0`).
    if pkg.has("xl/styles.xml"):
        root = pkg.read_xml("xl/styles.xml")
        changed = False
        for el in root.iter(_S + "numFmt"):
            v = el.get("formatCode")
            if v and '"' in v:
                new = _QUOTED.sub(lambda m: '"' + (ctx.text(m.group(1), f"{prefix}number format")
                                                   or m.group(1)).replace('"', "'") + '"', v)
                if new != v:
                    el.set("formatCode", new)
                    changed = True
        if changed:
            pkg.write_xml("xl/styles.xml")

    if not prefix:
        office.custom_xml(ctx, doc)
        office.charts(ctx, doc, walk)
        office.diagrams(ctx, doc)
        office.docprops(ctx, doc)
        office.external_links(ctx, doc)
    else:
        office.docprops(ctx, doc)


_CELL_REF = re.compile(r"([A-Z]+)(\d+)")
_NUMBER = re.compile(r"[-+]?[\d\s.,]+")
_ONE_CODE = re.compile(r"\([A-Z]+-[A-Za-z0-9]{8}(?::[a-z_]+)?\)")
_PLAIN_NUMBER = re.compile(r"-?(?:0|[1-9]\d{0,14})(?:\.\d+)?")


def _si_text(si) -> str:
    """A shared or inline string's text: plain and rich runs, without phonetic hints."""
    parts = []
    for ch in si:
        ln = local(ch.tag)
        if ln == "t":
            parts.append(ch.text or "")
        elif ln == "r":
            parts += [x.text or "" for x in ch.iter(_S + "t")]
    return "".join(parts)


def _cell_text(c, shared: list[str]) -> str:
    t = c.get("t")
    if t == "s":
        v = c.find(_S + "v")
        try:
            return shared[int(v.text)] if v is not None and v.text else ""
        except (ValueError, IndexError):
            return ""
    if t == "inlineStr":
        is_el = c.find(_S + "is")
        return _si_text(is_el) if is_el is not None else ""
    if t in ("b", "e"):
        return ""
    v = c.find(_S + "v")
    return v.text or "" if v is not None else ""


def columns(path: Path, header_rows: int = 10) -> list:
    """Columns whose header (in the first `header_rows` rows of a sheet) says the values are
    personal or identifying data, with their distinct values below the header."""
    from ..find.columns import Column, classify_header, fits, keep_value
    pkg = Package.open(path)
    if not pkg.has("xl/workbook.xml"):
        return []
    shared: list[str] = []
    if pkg.has("xl/sharedStrings.xml"):
        for si in pkg.read_xml("xl/sharedStrings.xml").iter(_S + "si"):
            shared.append(_si_text(si))
    out: list = []
    for sheet_name, part in _sheet_parts(pkg):
        cells: dict[str, list[tuple[int, str]]] = {}
        labels: dict[int, int] = {}  # row -> text cells that look like labels (not numbers)
        for c in pkg.read_xml(part).iter(_S + "c"):
            m = _CELL_REF.fullmatch(c.get("r") or "")
            if not m:
                continue
            text = _cell_text(c, shared).strip()
            if text:
                row = int(m.group(2))
                cells.setdefault(m.group(1), []).append((row, text))
                if row <= header_rows and c.get("t") in ("s", "inlineStr", "str") and not _NUMBER.fullmatch(text):
                    labels[row] = labels.get(row, 0) + 1
        # The header row: the first of the top rows with two or more labels (a one-cell
        # title row above the table is not a header).
        header = next((r for r in sorted(labels) if labels[r] >= 2), None)
        if header is None:
            continue
        for letter, col in cells.items():
            col.sort()
            head = next((txt for row, txt in col if row == header), None)
            category = classify_header(head) if head else None
            if not category:
                continue
            values: list[str] = []
            for row, txt in col:
                if row > header and keep_value(txt) and txt not in values:
                    values.append(txt)
            if values and fits(category, values):
                out.append(Column(sheet_name, letter, head, category, values))
    return out


def transform(doc: office.OfficeDoc, fn: Callable[[str, str], str]) -> None:
    walk(doc, Ctx(fn))


def texts(doc: office.OfficeDoc) -> Iterator[tuple[str, str]]:
    sink: list = []
    walk(doc, Ctx(sink=sink))
    yield from sink


def save(doc: office.OfficeDoc, path: Path) -> None:
    doc.pkg.save(path)


_ = re  # keep import for pattern helpers
