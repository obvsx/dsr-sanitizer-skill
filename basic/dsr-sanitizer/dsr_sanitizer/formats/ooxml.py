"""OOXML part rewriter and the two-pass paragraph processor.

`Package` opens an Office zip, lets callers rewrite individual parts and copies
every other entry byte for byte (same name, order and compression type), so
nothing we don't parse (shapes, macros, pivot caches, images) is lost.

`process_paragraphs` keeps v1's logic for any `w:p` / `a:p` (and Excel's `si`):
first every text node on its own (keeps run formatting), then the joined
paragraph text, for matches that straddle nodes; such a match collapses into the
first node. A text node belongs to its nearest paragraph only.
"""

from __future__ import annotations

import inspect
import io
import posixpath
import re
import zipfile
from pathlib import Path
from typing import Callable, Iterator

from .. import xmlutil
from ..xmlutil import XML_NS, local

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"

NS = {"w": W, "a": A, "s": S}
# (paragraph tags, text tags, subtrees to skip) per flavour.
FLAVOURS = {
    "w": ({f"{{{W}}}p"}, {f"{{{W}}}t"}, set()),
    "a": ({f"{{{A}}}p"}, {f"{{{A}}}t"}, set()),
    "s": ({f"{{{S}}}si", f"{{{S}}}is", f"{{{S}}}text"}, {f"{{{S}}}t"}, {f"{{{S}}}rPh"}),
}


# --------------------------------------------------------------------------- #
# Calling the text function
# --------------------------------------------------------------------------- #

# Keyed by the function's code object, never by id(fn): text functions are
# closures made per call, and a freed closure's id is reused by the next one,
# which then got the old function's parameters (the `cross` keyword went missing).
_accepts_cache: dict[object, object] = {}


def _accepts(fn) -> object:
    key = getattr(fn, "__code__", None)
    if key is not None and key in _accepts_cache:
        return _accepts_cache[key]
    try:
        params = inspect.signature(fn).parameters.values()
        if any(p.kind == p.VAR_KEYWORD for p in params):
            result: object = "*"
        else:
            result = {p.name for p in params}
    except (TypeError, ValueError):
        result = set()
    if key is not None:
        if len(_accepts_cache) > 256:
            _accepts_cache.clear()
        _accepts_cache[key] = result
    return result


def call_fn(fn, text: str, location: str, **kw) -> str:
    """fn(text, location, …) passing only the keywords fn accepts (`form`, `cross`)."""
    acc = _accepts(fn)
    use = {k: v for k, v in kw.items() if v is not None and (acc == "*" or k in acc)}
    return fn(text, location, **use)


# --------------------------------------------------------------------------- #
# Package
# --------------------------------------------------------------------------- #

class FormatError(ValueError):
    """A file that can't be opened as an Office document (encrypted, corrupt, empty)."""


OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def unreadable_message(name: str, blob: bytes) -> str:
    if blob.startswith(OLE_MAGIC):
        return (f"{name}: password-protected or encrypted (or an old binary Office file) — "
                f"save it without a password as .docx/.xlsx/.pptx and try again")
    if not blob:
        return f"{name}: the file is empty"
    return f"{name}: not a valid Office file (corrupt, or renamed from another format)"


class Package:
    def __init__(self):
        self.infos: list[zipfile.ZipInfo] = []
        self.data: dict[str, bytes] = {}
        self._xml: dict[str, tuple] = {}
        self._dirty: set[str] = set()

    @classmethod
    def open(cls, path) -> "Package":
        with open(path, "rb") as f:
            blob = f.read()
        try:
            return cls.from_bytes(blob)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, KeyError) as exc:
            raise FormatError(unreadable_message(Path(path).name, blob)) from exc

    @classmethod
    def from_bytes(cls, blob: bytes) -> "Package":
        pkg = cls()
        with zipfile.ZipFile(io.BytesIO(blob)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                pkg.infos.append(info)
                pkg.data[info.filename] = zf.read(info.filename)
        return pkg

    def parts(self) -> list[str]:
        return [i.filename for i in self.infos if i.filename in self.data]

    def has(self, name: str) -> bool:
        return name in self.data

    def read_bytes(self, name: str) -> bytes:
        if name in self._dirty and name in self._xml:
            self._flush(name)
        return self.data[name]

    def write_bytes(self, name: str, data: bytes) -> None:
        if name not in self.data:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            self.infos.append(info)
        self.data[name] = data
        self._xml.pop(name, None)
        self._dirty.discard(name)

    def read_xml(self, name: str):
        if name not in self._xml:
            root, nsdecls, root_decls = xmlutil.parse(self.data[name])
            self._xml[name] = (root, nsdecls, root_decls)
        return self._xml[name][0]

    def write_xml(self, name: str, root=None) -> None:
        """Mark a part (read with `read_xml`) as changed; it is serialized on save."""
        if root is not None and name in self._xml and self._xml[name][0] is not root:
            _, nsdecls, root_decls = self._xml[name]
            self._xml[name] = (root, nsdecls, root_decls)
        elif root is not None and name not in self._xml:
            self._xml[name] = (root, [], [])
        self._dirty.add(name)

    def _flush(self, name: str) -> None:
        root, nsdecls, root_decls = self._xml[name]
        self.data[name] = xmlutil.serialize(root, nsdecls, root_decls)
        self._dirty.discard(name)

    # -- relationships ---------------------------------------------------- #

    @staticmethod
    def rels_name(part: str) -> str:
        d, base = posixpath.split(part)
        return posixpath.join(d, "_rels", base + ".rels")

    @staticmethod
    def source_of_rels(rels: str) -> str:
        d, base = posixpath.split(rels)
        parent = posixpath.dirname(d)
        return posixpath.join(parent, base[:-len(".rels")]) if base != ".rels" else ""

    @staticmethod
    def resolve(source: str, target: str) -> str:
        if target.startswith("/"):
            return target[1:]
        base = posixpath.dirname(source)
        return posixpath.normpath(posixpath.join(base, target))

    def relationships(self, part: str) -> list[dict]:
        """Relationships of a part: Id, Type, Target, TargetMode, and the resolved part name."""
        name = self.rels_name(part) if part else "_rels/.rels"
        if name not in self.data:
            return []
        out = []
        for rel in self.read_xml(name):
            target = rel.get("Target", "")
            mode = rel.get("TargetMode", "")
            out.append({
                "Id": rel.get("Id"), "Type": rel.get("Type", ""), "Target": target,
                "TargetMode": mode,
                "part": None if mode == "External" else self.resolve(part, target),
            })
        return out

    def remove(self, name: str) -> None:
        """Delete a part, its Override content type, the relationships to it
        (and r:id attributes that used them) and its own .rels."""
        if name not in self.data:
            return
        self.data.pop(name, None)
        self._xml.pop(name, None)
        self._dirty.discard(name)
        self.infos = [i for i in self.infos if i.filename != name]
        own = self.rels_name(name)
        if own in self.data:
            self.remove(own)
        if "[Content_Types].xml" in self.data:
            ct = self.read_xml("[Content_Types].xml")
            for el in list(ct):
                if el.get("PartName", "").lstrip("/") == name:
                    ct.remove(el)
                    self.write_xml("[Content_Types].xml")
        for rels in [n for n in self.parts() if n.endswith(".rels")]:
            source = self.source_of_rels(rels)
            root = self.read_xml(rels)
            dropped = []
            for rel in list(root):
                if rel.get("TargetMode") == "External":
                    continue
                if self.resolve(source, rel.get("Target", "")) == name:
                    root.remove(rel)
                    dropped.append(rel.get("Id"))
            if dropped:
                self.write_xml(rels)
                if source and source in self.data and source.endswith(".xml"):
                    self._drop_rid_refs(source, set(dropped))

    def _drop_rid_refs(self, part: str, ids: set[str]) -> None:
        root = self.read_xml(part)
        changed = False
        for el in root.iter():
            for attr in list(el.attrib):
                if attr.startswith("{" + R + "}") and el.attrib[attr] in ids:
                    del el.attrib[attr]
                    changed = True
        if changed:
            self.write_xml(part)

    # -- saving ------------------------------------------------------------ #

    def to_bytes(self) -> bytes:
        for name in list(self._dirty):
            if name in self._xml:
                self._flush(name)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            for info in self.infos:
                if info.filename not in self.data:
                    continue
                zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                zi.compress_type = info.compress_type
                zi.external_attr = info.external_attr
                zi.create_system = info.create_system
                zf.writestr(zi, self.data[info.filename])
        return buf.getvalue()

    def save(self, path) -> None:
        path = Path(path)
        blob = self.to_bytes()
        tmp = path.with_name("." + path.name + ".tmp")
        tmp.write_bytes(blob)
        tmp.replace(path)


# --------------------------------------------------------------------------- #
# Paragraph processing
# --------------------------------------------------------------------------- #

def _nodes_of(p, para_tags, text_tags, skip_tags) -> list:
    nodes = []

    def walk(el):
        for child in el:
            if child.tag in para_tags or child.tag in skip_tags:
                continue  # nested paragraph: processed on its own
            if child.tag in text_tags:
                nodes.append(child)
            walk(child)

    walk(p)
    return nodes


def _preserve(node) -> None:
    text = node.text or ""
    if local(node.tag) == "t" and xmlutil.ns_of(node.tag) in (W, S) and text != text.strip():
        node.set(f"{{{XML_NS}}}space", "preserve")


class Ctx:
    """Applies a text function to Office content, or (with `sink`) collects the texts."""

    def __init__(self, fn: Callable | None = None, sink: list | None = None):
        self.fn = fn
        self.sink = sink

    @property
    def collecting(self) -> bool:
        return self.sink is not None

    def text(self, value: str | None, location: str, form: str | None = None) -> str | None:
        if not value:
            return value
        if self.sink is not None:
            self.sink.append((location, value))
            return value
        return call_fn(self.fn, value, location, form=form)

    def paragraphs(self, root, location, para_tags, text_tags, skip_tags=frozenset(),
                   table_tag: str | None = None, table_location: str | None = None) -> int:
        """Two-pass processing of every paragraph under `root`. Returns paragraphs changed."""
        changed = 0
        counter = [0]

        def visit(el, in_table):
            nonlocal changed
            for child in el:
                if child.tag in para_tags:
                    counter[0] += 1
                    label = (table_location if in_table and table_location else location)
                    if self._paragraph(child, f"{label}:{counter[0]}", para_tags, text_tags, skip_tags):
                        changed += 1
                visit(child, in_table or (table_tag is not None and child.tag == table_tag))

        if root.tag in para_tags:
            counter[0] += 1
            if self._paragraph(root, f"{location}:{counter[0]}", para_tags, text_tags, skip_tags):
                changed += 1
        visit(root, False)
        return changed

    def _paragraph(self, p, loc, para_tags, text_tags, skip_tags) -> bool:
        nodes = _nodes_of(p, para_tags, text_tags, skip_tags)
        if not nodes:
            return False
        if self.sink is not None:
            full = "".join(n.text or "" for n in nodes)
            if full:
                self.sink.append((loc, full))
            return False
        changed = False
        texts = [n.text or "" for n in nodes]
        before = ""
        for i, n in enumerate(nodes):  # pass 1: node by node, formatting kept
            if n.text:
                after = "".join(texts[i + 1:]) if len(nodes) > 1 else None
                new = call_fn(self.fn, n.text, loc, before=before or None, after=after or None)
                if new != n.text:
                    n.text = new
                    _preserve(n)
                    changed = True
            before += n.text or ""
        if len(nodes) == 1:
            return changed
        full = "".join(n.text or "" for n in nodes)
        if not full:
            return changed
        bounds, pos = [], 0
        for n in nodes[:-1]:
            pos += len(n.text or "")
            bounds.append(pos)
        new_full = call_fn(self.fn, full, loc, cross=bounds)  # pass 2: across nodes
        if new_full != full:
            nodes[0].text = new_full
            for n in nodes[1:]:
                n.text = ""
            _preserve(nodes[0])
            changed = True
        return changed


def process_paragraphs(root, fn: Callable[[str, str], str], location: str, ns: str = "w") -> int:
    """Two-pass replacement over every `w:p` / `a:p` (or `si` for ns="s")."""
    para, text, skip = FLAVOURS[ns]
    return Ctx(fn).paragraphs(root, location, para, text, skip)


def paragraph_texts(root, ns: str = "w") -> Iterator[str]:
    para, text, skip = FLAVOURS[ns]
    sink: list = []
    Ctx(sink=sink).paragraphs(root, "x", para, text, skip)
    for _, t in sink:
        yield t


def natural_key(name: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]
