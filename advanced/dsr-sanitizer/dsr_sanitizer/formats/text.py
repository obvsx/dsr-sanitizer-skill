"""Plain-text adapter (.txt, .md, .csv, .json): one segment per file.

JSON is handled as text, so the layout is kept. Letters written as \\uXXXX escapes are decoded on
load (a name spelled that way would otherwise pass both the matcher and the leak check), and a
file that was valid JSON must still be valid JSON when saved.

The encoding (UTF-8, UTF-16 or UTF-32 with their BOM, plain UTF-8, else the
best-reading of cp1251, KOI8-R and Mac Cyrillic) and the line endings are kept,
so an untouched file round-trips byte for byte.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from .ooxml import call_fn


@dataclass
class TextDoc:
    text: str
    encoding: str
    bom: bool
    json: bool = False  # the file was valid JSON: it must stay valid


# \uXXXX not preceded by an odd number of backslashes; decoded only when it is a letter or digit,
# so quotes, backslashes, control characters and surrogate pairs stay escaped.
_JSON_ESCAPE = re.compile(r"(?<!\\)((?:\\\\)*)\\u([0-9a-fA-F]{4})")


def _unescape_letters(text: str) -> str:
    def one(m):
        ch = chr(int(m.group(2), 16))
        return m.group(1) + ch if ch.isalnum() else m.group(0)
    return _JSON_ESCAPE.sub(one, text)


BOMS = (  # longest first: the UTF-32 LE BOM starts with the UTF-16 LE one
    (b"\xff\xfe\x00\x00", "utf-32-le"), (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"),
)
SINGLE_BYTE = ("cp1251", "koi8_r", "mac_cyrillic")
_COMMON = set("оеаинтсрвлкмдпуяыьгзбчйжшхюцэщф")
# Letters a Russian text doesn't have: what a wrong code page turns capitals into.
_NOT_RUSSIAN = set("ЂЃЉЊЌЋЏђѓљњќћџЎўЈҐЄЇІіґєїјЅѕ‰†‡€™")


def _plausibility(text: str) -> int:
    """How much `text` looks like Russian: common lower-case letters count up,
    upper-case letters inside words and replacement characters count down."""
    score = 0
    prev = ""
    for ch in text:
        if ch in _COMMON:
            score += 1
        elif "А" <= ch <= "Я" and prev.isalpha() and prev.islower():
            score -= 3
        elif ch == "\ufffd" or ch in _NOT_RUSSIAN:
            score -= 5
        elif "А" <= ch <= "Я" and not prev.isalpha():
            score += 2  # a capital at the start of a word
        prev = ch
    return score


def decode(data: bytes) -> tuple[str, str, bool]:
    """(text, encoding, has BOM). UTF-8/16/32 by BOM, else UTF-8, else the
    single-byte Cyrillic code page (cp1251, KOI8-R, Mac) whose text reads best."""
    for bom, enc in BOMS:
        if data.startswith(bom):
            return data[len(bom):].decode(enc, errors="replace"), enc, True
    if len(data) >= 4 and data.count(b"\x00") * 3 >= len(data):
        # BOM-less UTF-16: every other byte is zero for Latin and Cyrillic-free text.
        enc = "utf-16-le" if data[1:2] == b"\x00" or data[1::2].count(0) > data[::2].count(0) else "utf-16-be"
        return data.decode(enc, errors="replace"), enc, False
    try:
        return data.decode("utf-8"), "utf-8", False
    except UnicodeDecodeError:
        pass
    best = None
    for enc in SINGLE_BYTE:
        text = data.decode(enc, errors="replace")
        score = _plausibility(text)
        if best is None or score > best[0]:
            best = (score, text, enc)
    return best[1], best[2], False


def load(path: Path) -> TextDoc:
    text, encoding, bom = decode(Path(path).read_bytes())
    is_json = False
    if Path(path).suffix.lower() == ".json":
        try:
            json.loads(text)
            is_json = True
        except ValueError:
            pass  # not valid JSON: treated as plain text
        else:
            text = _unescape_letters(text)
    return TextDoc(text, encoding, bom, is_json)


def texts(doc: TextDoc) -> Iterator[tuple[str, str]]:
    yield "file", doc.text


def transform(doc: TextDoc, fn: Callable[[str, str], str]) -> None:
    doc.text = call_fn(fn, doc.text, "file")


def save(doc: TextDoc, path: Path) -> None:
    if doc.json:
        try:
            json.loads(doc.text)
        except ValueError as exc:
            raise ValueError(f"{Path(path).name}: the result is no longer valid JSON ({exc}); "
                             "nothing was written") from None
    strict = doc.encoding.startswith("utf")
    data = doc.text.encode(doc.encoding, errors="strict" if strict else "replace")
    if doc.bom:
        data = dict((enc, bom) for bom, enc in BOMS)[doc.encoding] + data
    path = Path(path)
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
