"""XML parsing and writing for Office parts (standard library; defusedxml when available).

ElementTree drops namespace declarations it doesn't need for element names, but
Office relies on them (`mc:Ignorable="w14 wp14"` names prefixes that must stay
declared). `serialize` therefore puts every declaration of the original root
back, and keeps the original prefixes.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET

from . import addons

XML_NS = "http://www.w3.org/XML/1998/namespace"
_DECL = b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'


class XMLError(ValueError):
    pass


def _check(data: bytes) -> None:
    head = data[:4096]
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise XMLError("XML with a DTD/entities is not accepted")


def parse(data: bytes):
    """(root, namespace declarations of the whole part as [(prefix, uri)], root declarations)."""
    _check(data)
    dx = addons.get("defusedxml")
    nsdecls: list[tuple[str, str]] = []
    root_decls: list[tuple[str, str]] = []
    iterparse = dx.iterparse if dx is not None else ET.iterparse
    depth_started = False
    for event, item in iterparse(io.BytesIO(data), events=("start-ns", "start")):
        if event == "start-ns":
            nsdecls.append(item)
            if not depth_started:
                root_decls.append(item)
        else:
            depth_started = True
    root = dx.fromstring(data) if dx is not None else ET.fromstring(data)
    return root, nsdecls, root_decls


def fromstring(data: bytes):
    _check(data)
    dx = addons.get("defusedxml")
    return dx.fromstring(data) if dx is not None else ET.fromstring(data)


def _register(nsdecls) -> None:
    for prefix, uri in nsdecls:
        if not prefix or re.match(r"ns\d+$", prefix) or prefix == "xml":
            continue
        try:
            ET.register_namespace(prefix, uri)
        except ValueError:
            pass


def serialize(root, nsdecls, root_decls) -> bytes:
    """Bytes of the part with the original prefixes and root declarations."""
    _register(nsdecls)
    default = [uri for prefix, uri in root_decls if prefix == ""]
    text = ET.tostring(root, encoding="unicode")
    if default:
        text = _restore_default_ns(text, default[0], root)
    # Re-add declarations that ElementTree dropped.
    m = re.match(r"<([^\s>/]+)([^>]*?)(/?)>", text)
    if m:
        attrs = m.group(2)
        missing = []
        for prefix, uri in root_decls:
            name = "xmlns" if prefix == "" else "xmlns:" + prefix
            if not re.search(r"\s" + re.escape(name) + r"=", attrs):
                missing.append(f' {name}="{_esc_attr(uri)}"')
        if missing:
            text = text[:m.end(2)] + "".join(missing) + text[m.end(2):]
    return _DECL + text.encode("utf-8")


_TAG_PREFIX = r"(</?){p}:"


def _restore_default_ns(text: str, uri: str, root) -> str:
    """Give elements of the original default namespace no prefix again.

    ElementTree's `default_namespace` refuses parts with unqualified attributes
    (`<c r="A1">`, `<Override PartName=…>`), so it writes `<ns0:Types …>`.
    Valid XML, but Office expects the original form (`[Content_Types].xml` in
    particular). Rewrites the prefix ElementTree chose for `uri` back to the
    default namespace; attributes in that namespace (rare) keep the prefix,
    which stays declared."""
    if any(isinstance(el.tag, str) and not el.tag.startswith("{") for el in root.iter()):
        return text  # an element in no namespace: a default namespace would capture it
    head = re.match(r"<[^>]*>", text)
    if not head:
        return text
    m = re.search(r'\sxmlns:([\w.-]+)="' + re.escape(_esc_attr(uri)) + '"', head.group(0))
    if not m:
        return text
    prefix = m.group(1)
    body = re.sub(_TAG_PREFIX.format(p=re.escape(prefix)), r"\1", text)
    still_used = re.search(r"\s" + re.escape(prefix) + r":[\w.-]+=", body) is not None
    decl = f' xmlns="{_esc_attr(uri)}"'
    if still_used:
        decl += f' xmlns:{prefix}="{_esc_attr(uri)}"'
    # Swap the prefixed declaration in the root start tag for the default one.
    head2 = re.match(r"<[^>]*>", body).group(0)
    new_head = head2.replace(m.group(0), decl, 1)
    return new_head + body[len(head2):]


def _esc_attr(s: str) -> str:
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


def local(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def ns_of(tag) -> str:
    if isinstance(tag, str) and tag.startswith("{"):
        return tag[1:].split("}", 1)[0]
    return ""
