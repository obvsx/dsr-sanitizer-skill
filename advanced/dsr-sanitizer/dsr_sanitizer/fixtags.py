"""Apply an agent's case decisions to flagged codes in a coded file.

`fixes` is `[{"id": "<flag id from restore --check>", "tag": "loc"}]`. Every id
must resolve, or nothing is written.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from . import formats
from .engine import flag_id
from .restore import VALID_TAGS, considered_tokens
from .vault import format_token


class FixError(ValueError):
    def __init__(self, message: str, unknown: list[str] | None = None):
        super().__init__(message)
        self.unknown = unknown or []


def fix_tags(path, fixes: list[dict]) -> int:
    """Rewrite the flagged tokens in place. Returns the number of tokens fixed."""
    path = Path(path)
    wanted: dict[str, str] = {}
    for item in fixes:
        if not isinstance(item, dict) or "id" not in item or "tag" not in item:
            raise FixError("each fix needs an 'id' and a 'tag'")
        tag = str(item["tag"]).strip().lower()
        if tag not in VALID_TAGS:
            raise FixError(f"invalid tag '{item['tag']}' (use one of: {' '.join(sorted(VALID_TAGS))})")
        wanted[str(item["id"])] = tag
    fmt = formats.for_path(path)
    doc = fmt.load(path)
    ordinals: Counter = Counter()
    applied: set[str] = set()

    def fn(text, location, form=None, cross=None, after=None):
        if not text:
            return text
        out, pos = [], 0
        for tok, n in considered_tokens(text, location, cross, ordinals, after=after or ""):
            fid = flag_id(path.name, location, n, tok.raw)
            if fid not in wanted:
                continue
            applied.add(fid)
            new = format_token(tok.code, wanted[fid], 1, "safe" if form in ("safe", "sheet") else
                               "name" if form == "name" else "paren")
            out.append(text[pos:tok.start])
            out.append(new)
            pos = tok.end
        if not out:
            return text
        out.append(text[pos:])
        return "".join(out)

    fmt.transform(doc, fn)
    unknown = sorted(set(wanted) - applied)
    if unknown:
        raise FixError("unknown flag id(s): " + ", ".join(unknown) +
                       " — the file changed since `restore --check`; run it again. Nothing was written.",
                       unknown)
    fmt.save(doc, path)
    return len(applied)
