"""Per-project key (`.dsr/vault.json`): random codes, stable per term, with every
surface form seen, so restored text is byte-identical."""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol

from . import morph

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ2345679"
ID_LENGTH = 8


def new_id(taken: set[str]) -> str:
    while True:
        candidate = "".join(secrets.choice(ALPHABET) for _ in range(ID_LENGTH))
        if candidate not in taken:
            return candidate


def format_token(code: str, tag: str, variant: int = 1, form: str = "paren") -> str:
    """`(ORG-K7F3M9QX:gen#2)`; safe form `(ORG-K7F3M9QX.gen.2)`; name form `ORG_K7F3M9QX_gen_v2`."""
    if form == "safe":
        return f"({code}.{tag}" + (f".{variant}" if variant > 1 else "") + ")"
    if form == "name":
        return code.replace("-", "_") + "_" + tag.replace(".", "_") + (f"_v{variant}" if variant > 1 else "")
    return f"({code}:{tag}" + (f"#{variant}" if variant > 1 else "") + ")"


@dataclass
class VaultEntry:
    code: str
    category: str
    lemma: str
    source: str = "dictionary"
    forms: dict[str, list[str]] = field(default_factory=dict)
    first_seen: str = ""

    def first_form(self) -> str:
        for tag in ("nom", "inv"):
            if self.forms.get(tag):
                return self.forms[tag][0]
        if self.lemma:
            return self.lemma
        for variants in self.forms.values():
            if variants:
                return variants[0]
        return self.lemma


def _canonical_spelling(term: str, category: str, surface: str) -> str | None:
    """The surface in the term's own casing, when the surface is a case form of the
    term (not an alias or abbreviation) written in ALL CAPS or lower case."""
    if not term or not surface:
        return None
    letters = [c for c in surface if c.isalpha()]
    term_letters = [c for c in term if c.isalpha()]
    if len(letters) < 2 or not term_letters:
        return None
    all_caps = all(c.isupper() for c in letters) and not all(c.isupper() for c in term_letters)
    all_low = all(c.islower() for c in letters) and not all(c.islower() for c in term_letters)
    if not (all_caps or all_low):
        return None
    key = " ".join(morph.normalize(surface).split())
    forms = {" ".join(morph.normalize(f).split()) for _, f in morph.match_forms(term, category)}
    if key not in forms and key != " ".join(morph.normalize(term).split()):
        return None
    canonical = morph.copy_casing(term, surface)
    return canonical if canonical != surface else None


class KeySource(Protocol):
    def get(self, code: str) -> VaultEntry | None: ...


def _lemma_key(lemma: str) -> str:
    return " ".join(morph.normalize(lemma).split())


class Vault:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else None
        self.entries: list[VaultEntry] = []
        self.documents: list[dict] = []
        self._by_code: dict[str, VaultEntry] = {}
        # Codes are keyed by name and category; `_by_lemma_any` serves lookups
        # without a category (restore side, previews).
        self._by_lemma: dict[tuple[str, str], VaultEntry] = {}
        self._by_lemma_any: dict[str, VaultEntry] = {}
        self.used: list[str] = []

    # -- persistence ---------------------------------------------------- #

    @classmethod
    def load(cls, path: Path) -> "Vault":
        v = cls(path)
        path = Path(path)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("kind") != "dsr-sanitizer.vault":
                raise ValueError(f"{path} is not a DSR-sanitizer vault")
            for e in data.get("entries", []):
                v._add(VaultEntry(
                    code=e["code"], category=e.get("category", e["code"].split("-")[0]),
                    lemma=e.get("lemma", ""), source=e.get("source", "dictionary"),
                    forms={k: list(vs) for k, vs in e.get("forms", {}).items()},
                    first_seen=e.get("first_seen", ""),
                ))
            v.documents = list(data.get("documents", []))
        return v

    def save(self) -> None:
        if self.path is None:
            raise ValueError("vault has no path")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "kind": "dsr-sanitizer.vault", "version": 1,
            "entries": [asdict(e) for e in self.entries],
            "documents": self.documents,
        }
        fd, tmp = tempfile.mkstemp(prefix=".vault.", suffix=".tmp", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        os.chmod(self.path, 0o600)

    # -- lookups -------------------------------------------------------- #

    def _add(self, ve: VaultEntry) -> None:
        self.entries.append(ve)
        self._by_code[ve.code.upper()] = ve
        key = _lemma_key(ve.lemma)
        self._by_lemma.setdefault((key, (ve.category or "").upper()), ve)
        self._by_lemma_any.setdefault(key, ve)

    def get(self, code: str) -> VaultEntry | None:
        return self._by_code.get(code.upper())

    def find_lemma(self, lemma: str, category: str | None = None) -> VaultEntry | None:
        """The entry for (lemma, category); with no category, the first entry with
        that lemma."""
        if category is None:
            return self._by_lemma_any.get(_lemma_key(lemma))
        return self._by_lemma.get((_lemma_key(lemma), category.upper()))

    def entry_for(self, term: str, category: str, source: str = "dictionary") -> VaultEntry:
        ve = self.find_lemma(term, category)
        if ve is None:
            taken = {e.code.split("-", 1)[-1] for e in self.entries}
            ve = VaultEntry(code=f"{category}-{new_id(taken)}", category=category, lemma=term,
                            source=source, forms={}, first_seen=date.today().isoformat())
            self._add(ve)
        return ve

    # -- encoding ------------------------------------------------------- #

    def begin_document(self) -> None:
        self.used = []

    def token_for(self, m, safe: bool = False, form: str | None = None) -> str:
        """The token for a match; assigns the code and records the surface if new."""
        ve = self.entry_for(m.entry.term, m.entry.category, m.entry.source)
        variants = ve.forms.setdefault(m.tag, [])
        if not variants:
            canonical = _canonical_spelling(m.entry.term, m.entry.category, m.surface)
            if canonical:
                # Slot 1 (what a plain `(CODE:tag)` restores to) gets the dictionary
                # casing; the odd spelling seen here (ALL CAPS, lower case) is #2.
                variants.append(canonical)
        if m.surface not in variants:
            variants.append(m.surface)
        n = variants.index(m.surface) + 1
        if ve.code not in self.used:
            self.used.append(ve.code)
        return format_token(ve.code, m.tag, n, form or ("safe" if safe else "paren"))

    def used_entries(self) -> list[VaultEntry]:
        return [self._by_code[c.upper()] for c in self.used]

    def add_document(self, record: dict) -> None:
        self.documents.append(record)


# --------------------------------------------------------------------------- #
# Cross-process lock around a whole run (vault read → write)
# --------------------------------------------------------------------------- #

_local = threading.local()


@contextlib.contextmanager
def locked(lock_path: Path):
    """Exclusive lock on `lock_path`; waits (never fails) while another run holds it."""
    lock_path = Path(lock_path)
    held = getattr(_local, "held", None)
    if held is None:
        held = _local.held = {}
    key = os.path.abspath(lock_path)
    if held.get(key):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock_path, "a+")
    try:
        try:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            unlock = lambda: fcntl.flock(f.fileno(), fcntl.LOCK_UN)  # noqa: E731
        except ImportError:  # Windows
            import msvcrt
            import time
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.1)
            unlock = lambda: msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)  # noqa: E731
        held[key] = 1
        try:
            yield
        finally:
            held[key] = 0
            unlock()
    finally:
        f.close()
