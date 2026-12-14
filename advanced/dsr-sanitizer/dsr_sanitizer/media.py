"""Count pictures, embedded objects and macros: text replacement can't touch them."""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

from . import formats

WARNING = "⚠ WARNING: THE SANITIZER DOES NOT SANITIZE IMAGES."
NO_IMAGES = "No images found in this file."
MACROS = "⚠ MACROS ARE NOT SANITIZED — THIS FILE CONTAINS VBA CODE."

_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_HTML_IMG = re.compile(r"<img\b", re.IGNORECASE)


@dataclass
class MediaCount:
    images: int = 0
    embedded: int = 0
    macros: bool = False

    def add(self, other: "MediaCount") -> "MediaCount":
        return MediaCount(self.images + other.images, self.embedded + other.embedded,
                          self.macros or other.macros)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def warning_lines(m: MediaCount, scope: str = "THIS FILE") -> list[str]:
    lines = []
    if m.images or m.embedded:
        lines.append(WARNING)
        what = _plural(m.images, "IMAGE", "IMAGES")
        if m.embedded:
            what += " AND " + _plural(m.embedded, "EMBEDDED OBJECT", "EMBEDDED OBJECTS")
        lines.append(f"⚠ {scope} CONTAINS {what} — CHECK THEM BY HAND BEFORE SHARING.")
    else:
        lines.append(NO_IMAGES if scope == "THIS FILE" else "No images found in these files.")
    if m.macros:
        lines.append(MACROS)
    return lines


def count_media(path: Path) -> MediaCount:
    path = Path(path)
    kind = formats.kind_of(path)
    if kind == "text":
        if path.suffix.lower() != ".md":
            return MediaCount()
        from .formats.text import decode
        text, _, _ = decode(path.read_bytes())
        return MediaCount(images=len(_MD_IMAGE.findall(text)) + len(_HTML_IMG.findall(text)))
    from .formats.office import is_chart_data
    from .formats.ooxml import Package
    with zipfile.ZipFile(path) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
    images = sum(1 for n in names if re.match(r"^(word|xl|ppt)/media/", n))
    macros = any(n.lower().endswith("vbaproject.bin") for n in names)
    embedded_names = [n for n in names if re.match(r"^(word|xl|ppt)/embeddings/", n)]
    embedded = 0
    if embedded_names:
        pkg = Package.open(path)
        embedded = sum(1 for n in embedded_names if not is_chart_data(pkg, n))
    return MediaCount(images=images, embedded=embedded, macros=macros)
