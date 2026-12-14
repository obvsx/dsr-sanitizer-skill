"""Helpers shared by the Word, Excel and PowerPoint adapters."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..xmlutil import local
from .ooxml import A, C, FLAVOURS, Ctx, Package, natural_key

CHART_PART = re.compile(r"^(word|xl|ppt)/charts/chart[^/]*\.xml$")
DIAGRAM_PART = re.compile(r"^(word|xl|ppt)/diagrams/(data|drawing)[^/]*\.xml$")
PACKAGE_REL = "/package"

INVALID_SHEET_CHARS = re.compile(r"[\\/*?:\[\]]")
MAX_SHEET_TITLE = 31


@dataclass
class OfficeDoc:
    pkg: Package
    kind: str
    sheet_map: dict = field(default_factory=dict)
    name_map: dict = field(default_factory=dict)
    notices: list = field(default_factory=list)


def sorted_parts(pkg: Package, pattern) -> list[str]:
    rx = re.compile(pattern) if isinstance(pattern, str) else pattern
    return sorted((n for n in pkg.parts() if rx.match(n)), key=natural_key)


def part_label(name: str) -> str:
    """`ppt/slides/slide3.xml` → `slide3`."""
    base = name.rsplit("/", 1)[-1]
    return base[:-4] if base.endswith(".xml") else base


# --------------------------------------------------------------------------- #
# Sheet names and formulas
# --------------------------------------------------------------------------- #

def legal_sheet_title(title: str, taken: set) -> str:
    """Excel's rules (v1): no \\ / * ? : [ ], at most 31 characters, unique (case-insensitive)."""
    title = INVALID_SHEET_CHARS.sub("_", title).strip().strip("'")
    if not title:
        title = "Sheet"
    title = title[:MAX_SHEET_TITLE]
    if title.casefold() not in taken:
        return title
    i = 2
    while True:
        suffix = f"_{i}"
        candidate = title[:MAX_SHEET_TITLE - len(suffix)] + suffix
        if candidate.casefold() not in taken:
            return candidate
        i += 1


_PLAIN_SHEET = re.compile(r"^[^\W\d][\w.]*$")


def quote_sheet(name: str) -> str:
    if _PLAIN_SHEET.match(name) and not re.match(r"^[A-Za-z]{1,3}\d+$", name):
        return name
    return "'" + name.replace("'", "''") + "'"


def rewrite_formula(f: str, map_sheet, map_name, literal) -> str:
    """Rewrite a formula: string literals through `literal`, sheet references
    through `map_sheet`, defined-name identifiers through `map_name`."""
    out = []
    i, n = 0, len(f)
    while i < n:
        c = f[i]
        if c == '"':
            j, buf = i + 1, []
            while j < n:
                if f[j] == '"':
                    if j + 1 < n and f[j + 1] == '"':
                        buf.append('"')
                        j += 2
                        continue
                    break
                buf.append(f[j])
                j += 1
            inner = "".join(buf)
            new = literal(inner) if inner else inner
            out.append('"' + new.replace('"', '""') + '"' if new != inner else f[i:j + 1])
            i = j + 1
        elif c == "'":
            j, buf = i + 1, []
            while j < n:
                if f[j] == "'":
                    if j + 1 < n and f[j + 1] == "'":
                        buf.append("'")
                        j += 2
                        continue
                    break
                buf.append(f[j])
                j += 1
            name = "".join(buf)
            if j + 1 < n and f[j + 1] == "!":
                parts = name.split(":")
                mapped = ":".join(map_sheet(p) for p in parts)
                out.append(f[i:j + 1] if mapped == name else "'" + mapped.replace("'", "''") + "'")
            else:
                out.append(f[i:j + 1])
            i = j + 1
        elif c == "[":
            depth, j = 0, i
            while j < n:
                if f[j] == "[":
                    depth += 1
                elif f[j] == "]":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            inner = f[i + 1:j]
            new = literal(inner) if inner and not inner.isdigit() else inner
            out.append("[" + new + ("]" if j < n else ""))
            i = j + 1
        elif c.isalnum() or c in "_\\.":
            j = i
            while j < n and (f[j].isalnum() or f[j] in "_\\."):
                j += 1
            word = f[i:j]
            m3d = re.match(r":([\w.]+)!", f[j:])
            if j < n and f[j] == "!":
                mapped = map_sheet(word)
                out.append(word if mapped == word else quote_sheet(mapped))
            elif m3d:
                a, b = map_sheet(word), map_sheet(m3d.group(1))
                if a == word and b == m3d.group(1):
                    out.append(f[i:j + len(m3d.group(0)) - 1])
                else:
                    out.append("'" + (a + ":" + b).replace("'", "''") + "'")
                j += len(m3d.group(0)) - 1
            else:
                mapped = map_name(word) if map_name else None
                out.append(mapped or word)
            i = j
        else:
            out.append(c)
            i += 1
    return "".join(out)


def sheet_mapper(ctx: Ctx, sheet_map: dict, location: str):
    def map_sheet(name: str) -> str:
        if name in sheet_map:
            return sheet_map[name]
        new = ctx.text(name, location, form="sheet")
        if new == name:
            return name
        return legal_sheet_title(new, set())
    return map_sheet


def formula(ctx: Ctx, text: str | None, location: str, sheet_map: dict, name_map: dict) -> str | None:
    if not text:
        return text
    if ctx.collecting:  # detection sees the string literals ("Позвонить Смирнову")
        rewrite_formula(text, lambda s: s, None, lambda lit: ctx.text(lit, location) or lit)
        return text
    return rewrite_formula(
        text, sheet_mapper(ctx, sheet_map, location),
        lambda w: name_map.get(w),
        lambda lit: ctx.text(lit, location))


# --------------------------------------------------------------------------- #
# Shared parts
# --------------------------------------------------------------------------- #

CNVPR = {"cNvPr", "docPr"}


def shape_attributes(ctx: Ctx, root, location: str) -> bool:
    """Alt text and names of shapes/pictures (`descr`, `title`, `name`)."""
    changed = False
    for el in root.iter():
        if local(el.tag) in CNVPR:
            for attr in ("name", "descr", "title"):
                v = el.get(attr)
                if v:
                    new = ctx.text(v, f"{location} alt text")
                    if new != v:
                        el.set(attr, new)
                        changed = True
    return changed


def drawing_part(ctx: Ctx, pkg: Package, name: str, location: str) -> None:
    """Any DrawingML part: `a:p` paragraphs plus shape alt text."""
    root = pkg.read_xml(name)
    para, text, skip = FLAVOURS["a"]
    changed = ctx.paragraphs(root, location, para, text, skip) > 0
    changed = shape_attributes(ctx, root, location) or changed
    if changed:
        pkg.write_xml(name)


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def charts(ctx: Ctx, doc: OfficeDoc, xlsx_walk) -> None:
    """Chart parts: rich text, cached labels (`c:v`), sheet references (`c:f`), and
    the embedded workbook the chart refreshes from (processed recursively)."""
    pkg = doc.pkg
    for name in sorted_parts(pkg, CHART_PART):
        label = part_label(name)
        sheet_map = dict(doc.sheet_map) if doc.kind == "xlsx" else {}
        for rel in pkg.relationships(name):
            target = rel["part"]
            if rel["Type"].endswith(PACKAGE_REL) and target and pkg.has(target) \
                    and target.lower().endswith((".xlsx", ".xlsm")):
                sub = OfficeDoc(Package.from_bytes(pkg.read_bytes(target)), "xlsx")
                xlsx_walk(sub, ctx, prefix=f"{label} data/")
                if not ctx.collecting:
                    pkg.write_bytes(target, sub.pkg.to_bytes())
                sheet_map.update(sub.sheet_map)
        root = pkg.read_xml(name)
        para, text, skip = FLAVOURS["a"]
        changed = ctx.paragraphs(root, label, para, text, skip) > 0
        for el in root.iter(f"{{{C}}}v"):
            if el.text and not _is_number(el.text):
                new = ctx.text(el.text, f"{label} labels")
                if new != el.text:
                    el.text = new
                    changed = True
        if not ctx.collecting:
            for el in root.iter(f"{{{C}}}f"):
                new = formula(ctx, el.text, f"{label} ref", sheet_map, {})
                if new != el.text:
                    el.text = new
                    changed = True
        if changed:
            pkg.write_xml(name)


def diagrams(ctx: Ctx, doc: OfficeDoc) -> None:
    for name in sorted_parts(doc.pkg, DIAGRAM_PART):
        drawing_part(ctx, doc.pkg, name, "diagram " + part_label(name))


CORE_TEXT = {"title"}  # the other text fields are blanked by the metadata cleanup


def docprops(ctx: Ctx, doc: OfficeDoc) -> None:
    """Title and other remaining property texts; sheet/slide titles in app.xml."""
    pkg = doc.pkg
    if ctx.collecting:
        # Detection sees the title (it is kept by the cleanup): a name that
        # appears only there must still be found (author fields are cleared anyway).
        if pkg.has("docProps/core.xml"):
            for el in pkg.read_xml("docProps/core.xml").iter():
                if local(el.tag) in CORE_TEXT and len(el) == 0 and (el.text or "").strip():
                    ctx.text(el.text, f"properties {local(el.tag)}")
        return
    if pkg.has("docProps/core.xml"):
        root = pkg.read_xml("docProps/core.xml")
        changed = False
        for el in root.iter():
            if len(el) == 0 and el.text and el.text.strip():
                if local(el.tag) in ("created", "modified", "lastPrinted"):
                    continue
                new = ctx.text(el.text, f"properties {local(el.tag)}")
                if new != el.text:
                    el.text = new
                    changed = True
        if changed:
            pkg.write_xml("docProps/core.xml")
    if pkg.has("docProps/app.xml"):
        root = pkg.read_xml("docProps/app.xml")
        changed = False
        for el in root.iter():
            if len(el) or not el.text or not el.text.strip() or _is_number(el.text):
                continue
            if el.text in doc.sheet_map:
                new = doc.sheet_map[el.text]
            elif el.text in doc.name_map:
                new = doc.name_map[el.text]
            else:
                new = ctx.text(el.text, f"properties {local(el.tag)}",
                               form="safe" if doc.kind == "xlsx" else None)
            if new != el.text:
                el.text = new
                changed = True
        if changed:
            pkg.write_xml("docProps/app.xml")


def external_links(ctx: Ctx, doc: OfficeDoc) -> None:
    """Targets of external hyperlinks (URLs and mailto: addresses often hold names)."""
    pkg = doc.pkg
    for rels in [n for n in pkg.parts() if n.endswith(".rels")]:
        root = pkg.read_xml(rels)
        changed = False
        for rel in root:
            if rel.get("TargetMode") == "External" and rel.get("Type", "").endswith("/hyperlink"):
                t = rel.get("Target", "")
                new = ctx.text(t, "hyperlink target")
                if new != t:
                    rel.set("Target", new)
                    changed = True
        if changed:
            pkg.write_xml(rels)


CUSTOM_XML_ITEM = re.compile(r"^customXml/item\d+\.xml$")


def custom_xml(ctx: Ctx, doc: OfficeDoc) -> None:
    """Text of `customXml/item*.xml` (SharePoint columns, bound content-control data,
    bibliography): every leaf element's text and the attribute values. The parts
    SharePoint alone uses are removed by the metadata cleanup (scrub)."""
    pkg = doc.pkg
    for name in sorted_parts(pkg, CUSTOM_XML_ITEM):
        try:
            root = pkg.read_xml(name)
        except Exception:
            continue
        changed = False
        for el in root.iter():
            if len(el) == 0 and el.text and el.text.strip():
                new = ctx.text(el.text, "custom XML")
                if new != el.text:
                    el.text = new
                    changed = True
        if changed:
            pkg.write_xml(name)


def is_chart_data(pkg: Package, name: str) -> bool:
    """Is this embedded part the data workbook of a chart?"""
    for chart in sorted_parts(pkg, CHART_PART):
        for rel in pkg.relationships(chart):
            if rel["part"] == name:
                return True
    return False


A_P = f"{{{A}}}p"
