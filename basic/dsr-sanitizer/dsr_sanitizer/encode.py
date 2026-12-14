"""Codes mode: replace matches with case-tagged random codes."""

from __future__ import annotations

from collections import Counter

from .find.matcher import Matcher
from .vault import Vault


def encode_text(text: str, matcher: Matcher, vault: Vault, counts: Counter,
                safe: bool = False, form: str | None = None) -> str:
    """Replace every match with its token. `counts` is keyed by category."""
    if not text:
        return text
    matches = matcher.find(text)
    if not matches:
        return text
    # Tokens are assigned left to right, so variant numbers follow the document.
    tokens = [vault.token_for(m, safe=safe, form=form) for m in matches]
    out = []
    pos = 0
    for m, tok in zip(matches, tokens):
        out.append(text[pos:m.start])
        out.append(tok)
        pos = m.end
        counts[m.entry.category] += 1
    out.append(text[pos:])
    return "".join(out)
