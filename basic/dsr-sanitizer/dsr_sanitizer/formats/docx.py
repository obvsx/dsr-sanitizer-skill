"""Word (.docx) adapter on the OOXML rewriter.

Covers the body (tables, text boxes, hyperlinks, fields), every header and
footer, footnotes, endnotes, comments, the glossary, deleted text of tracked
changes, field instructions, picture alt text, charts (with their embedded
workbooks), SmartArt, style names, document properties and hyperlink targets.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Callable, Iterator

from . import office
from .ooxml import FLAVOURS, W, Ctx, Package

_W = f"{{{W}}}"
PARTS = [
    (re.compile(r"^word/document\.xml$"), "body"),
    (re.compile(r"^word/header\d*\.xml$"), None),
    (re.compile(r"^word/footer\d*\.xml$"), None),
    (re.compile(r"^word/footnotes\.xml$"), "footnotes"),
    (re.compile(r"^word/endnotes\.xml$"), "endnotes"),
    (re.compile(r"^word/comments\.xml$"), "comments"),
    (re.compile(r"^word/glossary/document\.xml$"), "glossary"),
]


def load(path: Path) -> office.OfficeDoc:
    return office.OfficeDoc(Package.open(path), "docx")


def _text_parts(pkg: Package):
    out = []
    for rx, label in PARTS:
        for name in office.sorted_parts(pkg, rx):
            out.append((name, label or office.part_label(name)))
    return out


_WORD = re.compile(r"[\w.]+")


def _bookmarks(pkg: Package, ctx: Ctx, prefix: str) -> dict:
    """Bookmark names (name form, like defined names): old → new, for every text part."""
    mapping: dict[str, str] = {}
    for name, label in _text_parts(pkg):
        root = pkg.read_xml(name)
        changed = False
        for el in root.iter(_W + "bookmarkStart"):
            v = el.get(_W + "name")
            if not v or v.startswith("_"):  # hidden ones (_Toc…, _GoBack) are Word's own
                continue
            if ctx.collecting:
                ctx.text(v.replace("_", " "), f"{prefix}{label} bookmark")
                continue
            new = mapping.get(v) or ctx.text(v, f"{prefix}{label} bookmark", form="name")
            if new != v:
                mapping[v] = new
                el.set(_W + "name", new)
                changed = True
        if changed:
            pkg.write_xml(name)
    return mapping


def _map_words(text: str | None, mapping: dict) -> str | None:
    if not text or not mapping:
        return text
    return _WORD.sub(lambda m: mapping.get(m.group(0), m.group(0)), text)


def walk(doc: office.OfficeDoc, ctx: Ctx, prefix: str = "") -> None:
    pkg = doc.pkg
    para, text, skip = FLAVOURS["w"]
    marks = _bookmarks(pkg, ctx, prefix)
    for name, label in _text_parts(pkg):
        root = pkg.read_xml(name)
        table_label = "table" if label == "body" else f"{label} table"
        changed = ctx.paragraphs(root, prefix + label, para, text, skip,
                                 table_tag=_W + "tbl", table_location=prefix + table_label) > 0
        # Deleted text (tracked changes) and field instructions, node by node.
        for tag in ("delText", "instrText"):
            for el in root.iter(_W + tag):
                new = ctx.text(el.text, f"{prefix}{label} {tag}")
                if tag == "instrText":
                    new = _map_words(new, marks)  # REF / PAGEREF bookmark names
                if new != el.text:
                    el.text = new
                    changed = True
        for el in root.iter(_W + "fldSimple"):
            v = el.get(_W + "instr")
            new = _map_words(ctx.text(v, f"{prefix}{label} field"), marks)
            if new != v:
                el.set(_W + "instr", new)
                changed = True
        for el in root.iter(_W + "hyperlink"):  # internal links to a bookmark
            v = el.get(_W + "anchor")
            if v and v in marks:
                el.set(_W + "anchor", marks[v])
                changed = True
        # Content controls: the title (alias) and the tag hold free text.
        for el in root.iter(_W + "sdtPr"):
            for child in el:
                if child.tag in (_W + "alias", _W + "tag"):
                    v = child.get(_W + "val")
                    new = ctx.text(v, f"{prefix}{label} content control")
                    if v and new != v:
                        child.set(_W + "val", new)
                        changed = True
        changed = office.shape_attributes(ctx, root, prefix + label) or changed
        if changed:
            pkg.write_xml(name)
    if pkg.has("word/styles.xml") and not ctx.collecting:
        root = pkg.read_xml("word/styles.xml")
        changed = False
        for style in root.iter(_W + "style"):
            name_el = style.find(_W + "name")
            if name_el is not None and style.get(_W + "customStyle") == "1":
                v = name_el.get(_W + "val")
                new = ctx.text(v, "style name")
                if new != v:
                    name_el.set(_W + "val", new)
                    changed = True
        if changed:
            pkg.write_xml("word/styles.xml")
    from . import xlsx
    office.charts(ctx, doc, xlsx.walk)
    office.diagrams(ctx, doc)
    office.docprops(ctx, doc)
    office.external_links(ctx, doc)
    office.custom_xml(ctx, doc)


def transform(doc: office.OfficeDoc, fn: Callable[[str, str], str]) -> None:
    walk(doc, Ctx(fn))


def texts(doc: office.OfficeDoc) -> Iterator[tuple[str, str]]:
    sink: list = []
    walk(doc, Ctx(sink=sink))
    yield from sink


def save(doc: office.OfficeDoc, path: Path) -> None:
    doc.pkg.save(path)
