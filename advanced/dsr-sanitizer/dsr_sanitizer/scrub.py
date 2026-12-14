"""Always-on, one-way metadata clean-up for Word, Excel and PowerPoint (spec §7.10a).

Runs before the text pass, so author names never become codes.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from .formats import office
from .formats.ooxml import P, W, Package
from .xmlutil import local, ns_of

_W = f"{{{W}}}"
CORE_BLANK = ("creator", "lastModifiedBy", "revision", "keywords", "description", "subject",
              "category", "contentStatus")
APP_BLANK = ("Company", "Manager", "Template", "HyperlinkBase")

USER_PATH = re.compile(
    r"(?:(?<=file://)|(?<![\w.:/\\-]))(?:/Users|/home)/[^/\s\"'<>]+(?:/[^\s\"'<>]*)?"
    r"|(?<![\w])[A-Za-z]:\\Users\\[^\\\s\"'<>]+(?:\\[^\s\"'<>]*)?",
    re.IGNORECASE)
PATH_MARKERS = (b"/Users/", b"/home/", b"\\Users\\", b"\\\\Users\\\\")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Authors:
    """Stable `Author N` per file, in order of first appearance."""

    def __init__(self):
        self.names: dict[str, int] = {}

    def __call__(self, name: str) -> str:
        if name not in self.names:
            self.names[name] = len(self.names) + 1
        return f"Author {self.names[name]}"

    def initials(self, name: str) -> str:
        return f"A{self(name).split()[-1]}"


def scrub(pkg: Package, kind: str, recurse: bool = True) -> list[str]:
    """Clean the package in place; returns labels of what was cleared."""
    cleared: list[str] = []
    authors = _Authors()

    # docProps/core.xml
    if pkg.has("docProps/core.xml"):
        root = pkg.read_xml("docProps/core.xml")
        changed = False
        for el in root:
            ln = local(el.tag)
            if ln in CORE_BLANK and (el.text or "").strip():
                el.text = ""
                cleared.append(f"core: {ln}")
                changed = True
            elif ln in ("created", "modified"):
                el.text = _now()
                changed = True
        if changed:
            pkg.write_xml("docProps/core.xml")

    # docProps/app.xml
    if pkg.has("docProps/app.xml"):
        root = pkg.read_xml("docProps/app.xml")
        changed = False
        for el in root:
            ln = local(el.tag)
            if ln in APP_BLANK and (el.text or "").strip():
                el.text = ""
                cleared.append(f"app: {ln}")
                changed = True
            elif ln == "TotalTime" and (el.text or "").strip() not in ("", "0"):
                el.text = "0"
                cleared.append("app: TotalTime")
                changed = True
        if changed:
            pkg.write_xml("docProps/app.xml")

    if pkg.has("docProps/custom.xml"):
        pkg.remove("docProps/custom.xml")
        cleared.append("custom properties")
    for name in [n for n in pkg.parts() if re.match(r"^docProps/thumbnail\.", n)]:
        pkg.remove(name)
        cleared.append("thumbnail")

    n_authors = 0
    if kind == "docx":
        n_authors += _word(pkg, authors, cleared)
    elif kind == "xlsx":
        n_authors += _excel(pkg, authors, cleared)
    elif kind == "pptx":
        n_authors += _powerpoint(pkg, authors, cleared)
    if authors.names:
        cleared.append(f"comment authors: {len(authors.names)}")

    n = _sharepoint_items(pkg)
    if n:
        cleared.append(f"SharePoint metadata parts: {n}")

    # User paths in any XML part.
    count = 0
    for name in pkg.parts():
        if not name.endswith((".xml", ".rels")):
            continue
        data = pkg.read_bytes(name)
        if not any(m in data for m in PATH_MARKERS):
            continue
        root = pkg.read_xml(name)
        changed = False
        repl = "removed-path" if name.endswith(".rels") else "<path>"
        for el in root.iter():
            if el.text and USER_PATH.search(el.text):
                el.text, k = USER_PATH.subn(repl, el.text)
                count += k
                changed = True
            for attr, v in list(el.attrib.items()):
                if USER_PATH.search(v):
                    new, k = USER_PATH.subn(repl, v)
                    el.set(attr, new)
                    count += k
                    changed = True
        if changed:
            pkg.write_xml(name)
    if count:
        cleared.append(f"user paths: {count}")

    # Chart data workbooks carry their own properties.
    if recurse:
        for chart in office.sorted_parts(pkg, office.CHART_PART):
            for rel in pkg.relationships(chart):
                target = rel["part"]
                if target and pkg.has(target) and target.lower().endswith((".xlsx", ".xlsm")):
                    sub = Package.from_bytes(pkg.read_bytes(target))
                    if scrub(sub, "xlsx", recurse=False):
                        pkg.write_bytes(target, sub.to_bytes())
    return cleared


SHAREPOINT_NS = ("http://schemas.microsoft.com/office/2006/metadata/properties",
                 "http://schemas.microsoft.com/office/2006/metadata/contentType",
                 "http://schemas.microsoft.com/office/2006/metadata/longProperties",
                 "http://schemas.microsoft.com/office/2006/metadata/customXsn")
_DS = "{http://schemas.openxmlformats.org/officeDocument/2006/customXml}"


def _sharepoint_items(pkg: Package) -> int:
    """Remove `customXml/item*.xml` parts that only SharePoint uses (owner, e-mail,
    site, columns), with their properties part and relationships. Kept when a
    content control is bound to the item (its storeItemID is used)."""
    bound = b""
    for name in pkg.parts():
        if name.endswith(".xml") and not name.startswith("customXml/"):
            data = pkg.read_bytes(name)
            if b"storeItemID" in data:
                bound += data
    removed = 0
    for name in office.sorted_parts(pkg, r"^customXml/item\d+\.xml$"):
        try:
            root = pkg.read_xml(name)
        except Exception:
            continue
        if ns_of(root.tag) not in SHAREPOINT_NS:
            continue
        props = [r["part"] for r in pkg.relationships(name)
                 if r["Type"].endswith("/customXmlProps") and r["part"] and pkg.has(r["part"])]
        ids = [pkg.read_xml(pp).get(_DS + "itemID", "") for pp in props]
        if any(i and i.encode() in bound for i in ids):
            continue
        for pp in props:
            pkg.remove(pp)
        pkg.remove(name)
        removed += 1
    return removed


def _word(pkg: Package, authors: _Authors, cleared: list[str]) -> int:
    changed_any = 0
    rsid_removed = False
    for name in pkg.parts():
        if not (name.startswith("word/") and name.endswith(".xml")):
            continue
        root = pkg.read_xml(name)
        changed = False
        for el in root.iter():
            for attr in list(el.attrib):
                if ns_of(attr) != W:
                    continue
                ln = local(attr)
                if ln.startswith("rsid"):
                    del el.attrib[attr]
                    rsid_removed = True
                    changed = True
                elif ln == "author":
                    el.set(attr, authors(el.attrib[attr]))
                    changed = True
                    changed_any += 1
                elif ln == "initials":
                    el.set(attr, "A")
                    changed = True
        if name == "word/settings.xml":
            for tag in ("rsids", "attachedTemplate", "docVars"):
                for el in list(root.iter(_W + tag)):
                    _remove_child(root, el)
                    changed = True
                    if tag == "attachedTemplate":
                        cleared.append("attached template")
                    elif tag == "docVars":
                        cleared.append("document variables")
        if changed:
            pkg.write_xml(name)
    # Numbered initials need the final author numbering: second pass.
    for name in pkg.parts():
        if name.startswith("word/") and name.endswith(".xml"):
            root = pkg.read_xml(name)
            changed = False
            for el in root.iter():
                a = el.get(_W + "author")
                if a and el.get(_W + "initials") is not None:
                    el.set(_W + "initials", "A" + a.split()[-1])
                    changed = True
            if changed:
                pkg.write_xml(name)
    if rsid_removed:
        cleared.append("revision ids")
    if pkg.has("word/people.xml"):
        pkg.remove("word/people.xml")
        cleared.append("people.xml")
    # The template path in settings rels (attachedTemplate target).
    for rel in pkg.relationships("word/settings.xml"):
        if rel["Type"].endswith("/attachedTemplate"):
            _drop_rel(pkg, "word/settings.xml", rel["Id"])
    return changed_any


def _excel(pkg: Package, authors: _Authors, cleared: list[str]) -> int:
    n = 0
    # x15ac:absPath: the folder the workbook was saved in (network shares, user names).
    if pkg.has("xl/workbook.xml"):
        root = pkg.read_xml("xl/workbook.xml")
        dropped = False
        for parent in list(root.iter()):
            for child in list(parent):
                if local(child.tag) == "absPath" or (
                        local(child.tag) == "AlternateContent"
                        and any(local(d.tag) == "absPath" for d in child.iter())):
                    parent.remove(child)
                    dropped = True
        if dropped:
            pkg.write_xml("xl/workbook.xml")
            cleared.append("workbook: absPath")
    for name in office.sorted_parts(pkg, r"^xl/(?:comments[^/]*|comments/[^/]+)\.xml$"):
        root = pkg.read_xml(name)
        changed = False
        for el in root.iter():
            if local(el.tag) == "author" and el.text:
                el.text = authors(el.text)
                changed = True
                n += 1
        if changed:
            pkg.write_xml(name)
    for name in office.sorted_parts(pkg, r"^xl/persons/[^/]+\.xml$"):
        root = pkg.read_xml(name)
        changed = False
        for el in root.iter():
            if local(el.tag) == "person":
                if el.get("displayName"):
                    el.set("displayName", authors(el.get("displayName")))
                    changed = True
                    n += 1
                for attr in ("userId", "providerId"):
                    if el.get(attr):
                        el.set(attr, "None" if attr == "providerId" else "")
                        changed = True
        if changed:
            pkg.write_xml(name)
    # Legacy VML note shapes carry no author; drawings carry none either.
    externals = office.sorted_parts(pkg, r"^xl/externalLinks/_rels/[^/]+\.rels$")
    for rels in externals:
        root = pkg.read_xml(rels)
        changed = False
        for rel in root:
            if rel.get("TargetMode") == "External" and rel.get("Target") != "removed-path":
                rel.set("Target", "removed-path")
                changed = True
        if changed:
            pkg.write_xml(rels)
            if "external link paths" not in cleared:
                cleared.append("external link paths")
    for name in office.sorted_parts(pkg, r"^xl/externalLinks/[^/]+\.xml$"):
        root = pkg.read_xml(name)
        changed = False
        for el in root.iter():
            if local(el.tag) == "file" and el.get("href"):
                el.set("href", "removed-path")
                changed = True
        if changed:
            pkg.write_xml(name)
    for name in [p for p in pkg.parts() if re.match(r"^xl/printerSettings/printerSettings\d*\.bin$", p)]:
        pkg.remove(name)
        if "printer settings" not in cleared:
            cleared.append("printer settings")
    if pkg.has("xl/workbook.xml"):
        root = pkg.read_xml("xl/workbook.xml")
        for el in root.iter():
            if local(el.tag) == "fileSharing" and el.get("userName") is not None:
                del el.attrib["userName"]
                pkg.write_xml("xl/workbook.xml")
                cleared.append("file sharing user")
    if pkg.has("xl/connections.xml"):
        root = pkg.read_xml("xl/connections.xml")
        changed = False
        for el in root.iter():
            for attr in ("connection", "command", "sourceFile", "url", "odcFile"):
                if el.get(attr):
                    el.set(attr, "<removed>")
                    changed = True
        if changed:
            pkg.write_xml("xl/connections.xml")
            cleared.append("connection strings")
    return n


def _powerpoint(pkg: Package, authors: _Authors, cleared: list[str]) -> int:
    n = 0
    if pkg.has("ppt/commentAuthors.xml"):
        root = pkg.read_xml("ppt/commentAuthors.xml")
        for el in root.iter():
            if local(el.tag) == "cmAuthor":
                el.set("name", authors(el.get("name", "")))
                el.set("initials", "A" + el.get("name").split()[-1])
                n += 1
        pkg.write_xml("ppt/commentAuthors.xml")
    if pkg.has("ppt/authors.xml"):
        root = pkg.read_xml("ppt/authors.xml")
        for el in root.iter():
            if local(el.tag) == "author":
                el.set("name", authors(el.get("name", "")))
                el.set("initials", "A" + el.get("name").split()[-1])
                if el.get("userId") is not None:
                    el.set("userId", el.get("name"))
                if el.get("providerId") is not None:
                    el.set("providerId", "None")
                n += 1
        pkg.write_xml("ppt/authors.xml")
    for name in ("ppt/presProps.xml", "ppt/viewProps.xml"):
        if pkg.has(name):
            root = pkg.read_xml(name)
            changed = False
            for el in root.iter():
                for attr in list(el.attrib):
                    if local(attr) in ("userId", "userName", "providerId", "author"):
                        del el.attrib[attr]
                        changed = True
            if changed:
                pkg.write_xml(name)
                cleared.append("presentation user names")
    return n


def _remove_child(root, target) -> None:
    for parent in root.iter():
        for child in list(parent):
            if child is target:
                parent.remove(child)
                return


def _drop_rel(pkg: Package, part: str, rid: str) -> None:
    name = Package.rels_name(part)
    if not pkg.has(name):
        return
    root = pkg.read_xml(name)
    for rel in list(root):
        if rel.get("Id") == rid:
            root.remove(rel)
            pkg.write_xml(name)


_ = P
