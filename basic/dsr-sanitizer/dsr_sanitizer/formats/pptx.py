"""PowerPoint (.pptx) adapter on the OOXML rewriter.

Covers slides (shapes, grouped shapes, tables), speaker notes, layouts,
masters, notes/handout masters, legacy and modern comments, SmartArt, charts
with their embedded workbooks, alt text, document properties and hyperlinks.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Iterator

from ..xmlutil import local
from . import office
from .ooxml import FLAVOURS, Ctx, Package

PARTS = [
    (r"^ppt/slides/slide\d+\.xml$", "slide"),
    (r"^ppt/notesSlides/notesSlide\d+\.xml$", "notes"),
    (r"^ppt/slideLayouts/slideLayout\d+\.xml$", "layout"),
    (r"^ppt/slideMasters/slideMaster\d+\.xml$", "master"),
    (r"^ppt/notesMasters/notesMaster\d+\.xml$", "notes master"),
    (r"^ppt/handoutMasters/handoutMaster\d+\.xml$", "handout master"),
    (r"^ppt/comments/modernComment[^/]*\.xml$", "comments"),
]


def load(path: Path) -> office.OfficeDoc:
    return office.OfficeDoc(Package.open(path), "pptx")


def walk(doc: office.OfficeDoc, ctx: Ctx, prefix: str = "") -> None:
    pkg = doc.pkg
    for pattern, label in PARTS:
        for name in office.sorted_parts(pkg, pattern):
            num = "".join(ch for ch in office.part_label(name) if ch.isdigit())
            office.drawing_part(ctx, pkg, name, f"{label}{num}")
    # Legacy comments: p:cm/p:text.
    for name in office.sorted_parts(pkg, r"^ppt/comments/comment\d+\.xml$"):
        root = pkg.read_xml(name)
        changed = False
        for el in root.iter():
            if local(el.tag) == "text" and el.text:
                new = ctx.text(el.text, "comments")
                if new != el.text:
                    el.text = new
                    changed = True
        if changed:
            pkg.write_xml(name)
    # Section names (presentation.xml, p14:section) and tags (ppt/tags/*: p:tag val).
    if pkg.has("ppt/presentation.xml"):
        root = pkg.read_xml("ppt/presentation.xml")
        changed = False
        for el in root.iter():
            if local(el.tag) == "section" and el.get("name"):
                v = el.get("name")
                new = ctx.text(v, "section name")
                if new != v:
                    el.set("name", new)
                    changed = True
        if changed:
            pkg.write_xml("ppt/presentation.xml")
    for name in office.sorted_parts(pkg, r"^ppt/tags/[^/]+\.xml$"):
        root = pkg.read_xml(name)
        changed = False
        for el in root.iter():
            if local(el.tag) == "tag" and el.get("val"):
                v = el.get("val")
                new = ctx.text(v, "tags")
                if new != v:
                    el.set("val", new)
                    changed = True
        if changed:
            pkg.write_xml(name)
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


_ = FLAVOURS
