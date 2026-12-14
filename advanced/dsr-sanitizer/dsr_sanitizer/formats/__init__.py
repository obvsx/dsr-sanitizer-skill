"""Format adapters. Each exposes a document as text segments with write-back:

    load(path) -> doc
    texts(doc) -> Iterator[(location, text)]
    transform(doc, fn)   # fn(text, location[, form=…, cross=…]) -> new text
    save(doc, path)
"""

from __future__ import annotations

from pathlib import Path

from .ooxml import call_fn  # noqa: F401  (re-export)

TEXT_EXTS = (".txt", ".md", ".csv", ".json")
OFFICE_EXTS = (".docx", ".xlsx", ".xlsm", ".pptx")
SUPPORTED = OFFICE_EXTS + TEXT_EXTS


def kind_of(path) -> str:
    ext = Path(path).suffix.lower()
    if ext in TEXT_EXTS:
        return "text"
    if ext == ".docx":
        return "docx"
    if ext in (".xlsx", ".xlsm"):
        return "xlsx"
    if ext == ".pptx":
        return "pptx"
    raise ValueError(f"unsupported file type: {ext or '(none)'} "
                     f"(use {' '.join(SUPPORTED)}; legacy .doc/.xls/.ppt and PDF are not supported)")


def for_path(path):
    kind = kind_of(path)
    if kind == "text":
        from . import text
        return text
    if kind == "docx":
        from . import docx
        return docx
    if kind == "xlsx":
        from . import xlsx
        return xlsx
    from . import pptx
    return pptx
