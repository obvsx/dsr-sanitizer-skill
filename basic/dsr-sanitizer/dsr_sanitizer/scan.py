"""Scan a document: dictionary hits plus detected candidates.

Candidates carry originals (local use only, never sent to the agent). `agent_summary` is the
agent-safe view: counts per category and source.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import formats, morph
from .find import detect, variants
from .find.candidate import Candidate, candidate_id, sentence_around
from .find.dictionary import CATEGORIES, Dictionary, Entry
from .find.matcher import Matcher
from .find.patterns import find_patterns
from .media import MediaCount, count_media
from .project import Project, Settings
from .vault import Vault

__all__ = ["Candidate", "candidate_id", "ScanResult", "Decisions", "Choices", "scan_file",
           "agent_summary", "list_items", "default_decisions"]

SOURCE_ORDER = {"dictionary": 0, "column": 0.5, "pattern": 1, "ner": 2, "variant": 3, "llm": 4}


@dataclass
class Decisions:
    selected_ids: set
    category_changes: dict = field(default_factory=dict)
    add_to_dictionary: bool = False


@dataclass
class ScanResult:
    path: Path
    candidates: list
    media: MediaCount
    notices: list = field(default_factory=list)
    sha256: str = ""
    mode: str = "codes"
    llm_note: str | None = None
    dropped: int = 0
    exact_only: int = 0
    # Root-like words the dictionary does not cover yet (surface → count); originals,
    # so the agent sees them only with consent.
    uncovered: Counter = field(default_factory=Counter)
    # Hits in the file name only (category → count): `sanitize` renames the file
    # but counts replacements in the document text, so the scan reports them apart.
    file_name_hits: dict = field(default_factory=dict)

    def by_id(self) -> dict:
        return {c.id: c for c in self.candidates}


def file_sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def document_segments(path: Path) -> list[tuple[str, str]]:
    fmt = formats.for_path(path)
    doc = fmt.load(path)
    return list(fmt.texts(doc)) + [("file name", Path(path).stem)]


def uncovered_words(segments: list[tuple[str, str]], matcher: Matcher) -> Counter:
    """Words that start with a stem of a dictionary term but are no form of it and
    not in the protect list (`Ромашковый`, `РомашкаПэй`): surface → count. The
    dictionary matches and protect words are masked first, then the leak check's
    stem regex runs on what is left."""
    from .verify import TOKEN_LIKE, stem_regex
    out: Counter = Counter()
    rx = stem_regex(matcher)
    if rx is None:
        return out
    for _, text in segments:
        if not text:
            continue
        norm = morph.normalize(text)
        spans = [(m.start, m.end) for m in matcher.find(text, include_protected=True)]
        spans += matcher.protected_spans(norm)
        if spans:
            chars = list(norm)
            for a, b in spans:
                chars[a:b] = "\x00" * (b - a)
            norm = "".join(chars)
        for m in rx.finditer(norm):
            if TOKEN_LIKE.search(text[max(0, m.start() - 12):m.end()]):
                continue  # inside a code already in the text
            out[text[m.start():m.end()]] += 1
    return out


def _recount(cands: list[Candidate], segments, dm: Matcher | None = None) -> list[Candidate]:
    """Count detected candidates in every case form, as replacement would.
    Hits inside a dictionary match or a protect word are skipped: the dictionary
    replaces that text first, so the detection never fires there."""
    if not cands:
        return []
    entries = [Entry(term=c.original, category=c.category, source=c.source) for c in cands]
    by_entry = {id(e): c for e, c in zip(entries, cands)}
    m = Matcher(Dictionary(entries=entries), entries)
    for c in cands:
        c.count = 0
    for loc, text in segments:
        taken = []
        if dm is not None:
            taken = [(h.start, h.end) for h in dm.find(text, include_protected=True)]
            taken += dm.protected_spans(morph.normalize(text))
        for hit in m.find(text):
            if any(hit.start < b and a < hit.end for a, b in taken):
                continue
            c = by_entry.get(id(hit.entry))
            if c is None:
                continue
            if c.count == 0 and not c.example:
                c.example = sentence_around(text, hit.start, hit.end)
            c.count += 1
    return [c for c in cands if c.count > 0]


def scan_file(path, project: Project, mode: str | None = None, extra=(),
              settings: Settings | None = None, llm_local: bool = True) -> ScanResult:
    path = Path(path)
    settings = settings or project.settings()
    mode = mode or settings.mode
    segments = document_segments(path)
    dictionary = project.dictionary()
    dm = Matcher(dictionary)
    vault = Vault.load(project.vault_path) if project.vault_path.exists() else Vault()
    notices = list(dictionary.notices)

    # Dictionary hits.
    per_entry: dict[str, Candidate] = {}
    spellings: dict[str, set] = {}
    for loc, text in segments:
        for m in dm.find(text):
            e = m.entry
            c = per_entry.get(e.term)
            if c is None:
                c = Candidate.make(e.term, e.category, "dictionary",
                                   example=sentence_around(text, m.start, m.end), count=0)
                per_entry[e.term] = c
            c.count += 1
            spellings.setdefault(e.term, set()).add(text[m.start:m.end].casefold())
    for term, c in per_entry.items():
        c.forms = max(1, len(spellings.get(term, ())))
    for c in per_entry.values():
        ve = vault.find_lemma(c.original, c.category)
        c.code_preview = ve.code if ve else None

    # Detection.
    dict_keys = dm.keys()
    detected: list[Candidate] = []
    for loc, text in segments:
        detected += find_patterns(text, loc)
        detected += detect.find_names(text, loc, dm, notices)
    detected += variants.find_variants(segments, dictionary, dict_keys)
    detected += variants.near_misses(segments, dictionary, dict_keys, dm._protect_re)

    llm_note = None
    if llm_local and settings.llm_variants == "local" and dictionary.entries:
        from .llm_variants import local_suggestions
        items, notice = local_suggestions(dictionary, settings.llm_endpoint, settings.llm_model)
        if notice:
            notices.append(notice)
        if items:
            llm_note = f"variants suggested by the local model ({settings.llm_model}) on {date.today()}"
            detected += variant_candidates(items, dictionary)
    for c in extra:
        detected.append(c)
        if c.source == "llm" and c.kind == "llm-variant" and llm_note is None:
            llm_note = f"variants suggested by the agent's model on {date.today()}"

    # Dictionary precedence; one candidate per spelling.
    kept: list[Candidate] = []
    seen_text: set[str] = set()
    seen_id: dict[str, Candidate] = {}
    _link_people(detected, dictionary)

    def order(c):
        # A spelling variant of a dictionary term beats the same text found by name
        # detection: it keeps the link to the term (one code per person).
        if c.source == "variant" and c.parent and c.kind != "near-miss":
            return 1.5
        return SOURCE_ORDER.get(c.source, 9)

    for c in sorted(detected, key=order):
        key = " ".join(morph.normalize(c.original).split())
        if c.id in seen_id or key in dict_keys or key in seen_text:
            continue
        if not c.parent and dm.find(c.original):
            continue
        seen_text.add(key)
        seen_id[c.id] = c
        kept.append(c)
    plain = [c for c in kept if c.source != "variant"]
    plain_ids = {id(c) for c in plain}
    counted_ids = {id(c) for c in _recount(plain, segments, dm)}
    detected_final = []
    missing_llm = 0
    for c in kept:
        if id(c) in plain_ids:
            if id(c) in counted_ids:
                detected_final.append(c)
            elif c.source == "llm":
                missing_llm += 1
        elif c.count > 0:
            detected_final.append(c)
    if missing_llm:
        notices.append(f"{missing_llm} suggested item(s) don't occur in this document")
    for c in detected_final:
        ve = vault.find_lemma(c.parent or c.original, c.category)
        c.code_preview = ve.code if ve else None

    cat_order = {cat: i for i, cat in enumerate(CATEGORIES)}
    dict_cands = sorted(per_entry.values(), key=lambda c: (cat_order.get(c.category, 9), -c.count))
    detected_final.sort(key=lambda c: (cat_order.get(c.category, 9), SOURCE_ORDER.get(c.source, 9), -c.count))
    cols = column_candidates(path)
    if cols:
        # A name the kept columns already hide is not listed again.
        from .find.columns import column_terms
        in_cols = {" ".join(morph.normalize(v).split()) for c in cols
                   for v in column_terms(c.values, c.category)}
        detected_final = [c for c in detected_final
                          if " ".join(morph.normalize(c.parent or c.original).split()) not in in_cols]
    candidates = dict_cands + cols + detected_final
    return ScanResult(path=path, candidates=candidates, media=count_media(path),
                      notices=notices, sha256=file_sha256(path), mode=mode, llm_note=llm_note,
                      exact_only=len(dm.exact_only), uncovered=uncovered_words(segments, dm),
                      file_name_hits=_file_name_hits(path, dictionary, detected_final))


def column_candidates(path: Path) -> list[Candidate]:
    """Spreadsheet columns whose header says personal or identifying data (`passport_number`,
    `ИНН`, `ФИО`): one item each; when kept, every value in the column is replaced."""
    if formats.kind_of(path) != "xlsx":
        return []
    from .formats.xlsx import columns
    out = []
    sheets: dict[str, int] = {}
    for col in columns(path):
        n = sheets.setdefault(col.sheet, len(sheets) + 1)
        c = Candidate(id=candidate_id("COL:" + col.category, f"{col.sheet}|{col.letter}|{col.header}"),
                      original=col.header, category=col.category, count=len(col.values),
                      example=f"{col.sheet}!{col.letter}", source="column", selected=True,
                      kind=f"sheet {n}, column {col.letter}", values=tuple(col.values))
        out.append(c)
    return out


def _file_name_hits(path: Path, dictionary: Dictionary, detected: list[Candidate]) -> dict:
    """Category → hits in the file name (dictionary terms and detected candidates)."""
    stem = Path(path).stem
    entries = list(dictionary.entries) + [Entry(term=c.original, category=c.category)
                                          for c in detected if not c.parent]
    if not entries or not stem:
        return {}
    out: dict[str, int] = {}
    for m in Matcher(Dictionary(entries=entries, protect=dictionary.protect), entries).find(stem):
        out[m.entry.category] = out.get(m.entry.category, 0) + 1
    return out


def uncovered_json(result: ScanResult, with_words: bool) -> dict:
    """The scan JSON `uncovered` value: the count only, or (with consent) the words."""
    out: dict = {"count": sum(result.uncovered.values())}
    if with_words:
        out["words"] = [{"word": w, "count": n}
                        for w, n in sorted(result.uncovered.items(), key=lambda x: (-x[1], x[0]))]
    return out


_PATRONYMIC = ("вич", "вна", "ична", "чна")


def _name_tokens(s: str) -> list[str]:
    return [t for t in morph.normalize(s).replace(".", " ").split() if t]


def _link_people(cands: list[Candidate], dictionary: Dictionary) -> None:
    """A detected person whose name is a form of a dictionary person (`Сидорова А. С.`,
    `Петров Иван`, `Иван Петрович Петров` for `Иван Петров`) becomes a variant of
    that person, so it shares the code instead of getting its own."""
    people = []
    for e in dictionary.entries:
        if e.category != "PER":
            continue
        words = _name_tokens(e.term)
        if 2 <= len(words) <= 3:
            people.append((e, words[-1], words[:-1]))
    if not people:
        return
    for c in cands:
        if c.source != "ner" or c.category != "PER" or c.parent:
            continue
        toks = _name_tokens(c.original)
        for e, surname, given in people:
            # Name detection may give the other gender's lemma (`Сидоров` for `Сидорова`).
            same = [t for t in toks if t == surname or t + "а" == surname or t == surname + "а"]
            if not same or len(toks) < 2:
                continue
            rest = list(toks)
            rest.remove(same[0])
            names = list(given)
            ok = True
            for t in rest:
                hit = next((g for g in names if t == g or (len(t) == 1 and g.startswith(t))), None)
                if hit is not None:
                    names.remove(hit)
                elif t.endswith(_PATRONYMIC) or len(t) == 1:
                    continue  # a patronymic or its initial the dictionary doesn't hold
                else:
                    ok = False
                    break
            if ok and len(names) < len(given):
                c.parent, c.kind, c.selected, c.common = e.term, "person", True, False
                break


def variant_candidates(items: list[dict], dictionary: Dictionary) -> list[Candidate]:
    """LLM-suggested variants of dictionary terms (unticked)."""
    terms = {morph.normalize(e.term): e for e in dictionary.entries}
    out = []
    for it in items:
        parent = terms.get(morph.normalize(str(it.get("term", ""))))
        variant = " ".join(str(it.get("variant", "")).split())
        if parent is None or not variant:
            continue
        out.append(Candidate.make(variant, parent.category, "llm", example="",
                                  selected=False, kind="llm-variant", parent=parent.term, count=0))
    return out


@dataclass
class Choices:
    """The user's answer to the final list: items or categories to leave unchanged,
    and automatically found items to replace too. Ids are candidate ids from
    `scan --list`. `categories` (the old `--categories`) replaces only these."""
    skip: frozenset = frozenset()
    skip_categories: frozenset = frozenset()
    add: frozenset = frozenset()
    add_all: bool = False
    add_categories: frozenset = frozenset()
    categories: frozenset = frozenset()

    def to_json(self) -> dict:
        return {"skip": sorted(self.skip), "skip_categories": sorted(self.skip_categories),
                "add": sorted(self.add), "add_all": self.add_all,
                "add_categories": sorted(self.add_categories),
                "categories": sorted(self.categories)}

    @classmethod
    def from_json(cls, data) -> "Choices":
        data = data or {}
        return cls(skip=frozenset(data.get("skip", ())),
                   skip_categories=frozenset(data.get("skip_categories", ())),
                   add=frozenset(data.get("add", ())), add_all=bool(data.get("add_all")),
                   add_categories=frozenset(data.get("add_categories", ())),
                   categories=frozenset(data.get("categories", ())))


class UnknownIds(ValueError):
    def __init__(self, ids):
        self.ids = sorted(ids)
        super().__init__("unknown item id(s): " + ", ".join(self.ids)
                         + " (run scan --json --list for the current ids)")


def unknown_ids(choices: Choices, known) -> set:
    return (set(choices.skip) | set(choices.add)) - set(known)


def is_auto(c: Candidate) -> bool:
    """Found automatically (pattern, name detection, variant, model suggestion), not
    a dictionary term: never replaced unless the user adds it."""
    return c.source != "dictionary"


def default_decisions(scan: ScanResult, categories=None, choices: Choices | None = None) -> Decisions:
    """The selection every run uses (CLI, the watcher, MCP): the dictionary terms only.
    Automatically found items are replaced only when the user adds them (`choices.add`,
    `add_all`, `add_categories`); `skip` / `skip_categories` leave items unchanged."""
    ch = choices or Choices()
    cats = {c.upper() for c in categories} if categories else None
    if ch.categories:
        cats = (cats or set(ch.categories)) & set(ch.categories)
    sel = set()
    for c in scan.candidates:
        if c.id in ch.skip or c.category in ch.skip_categories:
            continue
        if cats is not None and c.category not in cats:
            continue
        if not is_auto(c) or c.source == "column":  # a sensitive column is kept unless skipped
            sel.add(c.id)
        elif c.id in ch.add or ((ch.add_all or c.category in ch.add_categories) and not c.common):
            sel.add(c.id)
    return Decisions(selected_ids=sel)


def list_id(scans, choices: "Choices | None" = None) -> str:
    """Fingerprint of the final list the user saw (`scan --list`): the files and every
    item (id, category, source). `sanitize --json` needs it back (`--confirmed`), so
    an agent can't replace anything before showing the full list; a changed
    dictionary or file gives a new id."""
    h = hashlib.sha1()
    for s in sorted(scans, key=lambda s: s.sha256):
        h.update(s.sha256.encode())
        sel = default_decisions(s, choices=choices).selected_ids
        for c in sorted(s.candidates, key=lambda c: c.id):
            h.update(f"|{c.id}:{c.category}:{c.source}:{int(c.id in sel)}".encode())
        h.update(b"\n")
    return h.hexdigest()[:10]


# Widely known brands: in a document they are often a reference to another company
# (a competitor, a channel), not a name to hide. Marked so the user decides each one.
WELL_KNOWN = frozenset("""
telegram телеграм телеграмм whatsapp ватсап вотсап viber вайбер google гугл яндекс yandex
vk вконтакте facebook фейсбук instagram инстаграм youtube ютуб tiktok тикток apple эппл
microsoft майкрософт amazon амазон openai chatgpt сбер сбербанк sber тинькофф т-банк
tinkoff альфа-банк втб vtb ozon озон wildberries вайлдберриз авито avito mts мтс билайн
мегафон tele2 теле2 skype slack zoom teams jira confluence notion figma miro
""".split())


def is_well_known(text: str) -> bool:
    import re
    k = " ".join(morph.normalize(text).split())
    if not k:
        return False
    if k in WELL_KNOWN:
        return True
    # A case form or a compound part: `Телеграма`, `Telegram-канал`, `в Яндексе`.
    for tok in re.split(r"[\s_]+", k):
        if tok in WELL_KNOWN:
            return True
        if any(len(w) >= 4 and tok.startswith(w) and len(tok) <= len(w) + 3 for w in WELL_KNOWN):
            return True
        if "-" in tok and any(p in WELL_KNOWN for p in tok.split("-")):
            return True
    return False


def list_items(scan: ScanResult, with_text: bool) -> list[dict]:
    """The final list: one row per item that would be replaced (dictionary) or could be
    added (found automatically). `text` only when the agent may see names."""
    out = []
    for c in scan.candidates:
        auto = is_auto(c)
        row = {"id": c.id, "category": c.category, "count": c.count,
               "source": "auto" if auto else "dictionary", "selected": not auto}
        if c.source == "column":
            # The header is a label (`passport_number`), not a name: always shown.
            out.append({"id": c.id, "category": c.category, "source": "column", "selected": True,
                        "column": c.original, "where": c.kind, "values": c.count})
            continue
        if c.forms > 1:
            row["forms"] = c.forms
        if auto:
            row["found_by"] = c.source
            if c.common:
                row["common_word"] = True
        if is_well_known(c.parent or c.original):
            row["well_known_brand"] = True  # maybe another company: ask the user explicitly
        if with_text:
            row["text"] = c.original
            if c.parent:
                row["variant_of"] = c.parent
        out.append(row)
    return out


def agent_summary(result: ScanResult) -> dict:
    """Counts per category and source; never an original."""
    per_cat: dict[str, int] = {}
    per_source: dict[str, int] = {}
    hits: dict[str, int] = {}
    for c in result.candidates:
        per_cat[c.category] = per_cat.get(c.category, 0) + 1
        per_source[c.source] = per_source.get(c.source, 0) + 1
        hits[c.category] = hits.get(c.category, 0) + c.count
    # Document text only (as `sanitize` counts replacements); the file name apart.
    for cat, n in result.file_name_hits.items():
        if cat in hits:
            hits[cat] = max(0, hits[cat] - n)
            if hits[cat] == 0:
                del hits[cat]
    from .media import warning_lines
    return {
        "candidates": len(result.candidates),
        "by_category": per_cat,
        "hits_by_category": hits,
        "file_name_hits": sum(result.file_name_hits.values()),
        "by_source": per_source,
        "selected_by_default": sum(1 for c in result.candidates
                                   if not is_auto(c) or c.source == "column"),
        "auto_found": sum(1 for c in result.candidates if is_auto(c) and c.source != "column"),
        "images": result.media.images,
        "embedded_objects": result.media.embedded,
        "macros": result.media.macros,
        "images_warning": warning_lines(result.media),
    }


# --------------------------------------------------------------------------- final list

FINAL_LABELS = {
    "en": {"BRAND": "Brand names", "ORG": "Organizations", "UNIT": "Departments", "PER": "People",
           "LOC": "Places", "ROLE": "Job titles", "TERM": "Other terms", "ID": "Identifiers"},
    "ru": {"BRAND": "Бренды", "ORG": "Организации", "UNIT": "Подразделения", "PER": "Люди",
           "LOC": "Места", "ROLE": "Должности", "TERM": "Прочие термины", "ID": "Идентификаторы"},
}
FINAL_TEXT = {
    "en": {"head": "Here is the final list for replacement ([x] replaced, [ ] left as is):",
           "columns": "Excel columns (every value in the column is replaced)",
           "col": "{name}: {where}, {n} values → {cat}",
           "forms": lambda n: f" (& {n} form{'s' if n != 1 else ''})",
           "known": " (well-known brand: hide it?)",
           "auto": " (found automatically)",
           "hidden": "name hidden from the agent",
           "empty": "Nothing found to replace.",
           "how": "To change it, name the numbers to switch (\"uncheck 2, 5\", \"check 7\") or what to add.",
           "yes": "Yes, the list is fully correct",
           "no": "I need to make some modifications"},
    "ru": {"head": "Итоговый список на замену ([x] заменяется, [ ] остаётся как есть):",
           "columns": "Столбцы Excel (заменяется каждое значение в столбце)",
           "col": "{name}: {where}, значений: {n} → {cat}",
           "forms": lambda n: f" (и ещё {n} {_ru_forms(n)})",
           "known": " (известный бренд: прятать?)",
           "auto": " (найдено автоматически)",
           "hidden": "имя скрыто от агента",
           "empty": "Заменять нечего.",
           "how": "Чтобы изменить, назовите номера («снять 2, 5», «отметить 7») или что добавить.",
           "yes": "Да, список полностью верен",
           "no": "Нужно внести изменения"},
}
_WHERE_RU = re.compile(r"sheet (\d+), column ([A-Z]+)")


def _ru_forms(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "форма"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "формы"
    return "форм"


def final_list(scans, choices: "Choices | None" = None, lang: str = "en",
               names_shown: bool = True) -> tuple[str, dict[str, int]]:
    """The text the agent shows the user before any replacement, and {item id: number}.

    Every term on its own numbered line with [x] / [ ], its occurrences and forms, grouped
    by category; well-known brands flagged; spreadsheet columns; the two standard answers.
    The user switches items by number (`--skip` / `--add` ids); the list is shown again
    after every change, until the first answer."""
    lang = lang if lang in FINAL_TEXT else "en"
    t, labels = FINAL_TEXT[lang], FINAL_LABELS[lang]
    order = list(labels)
    groups: dict[str, dict[tuple, dict]] = {}
    cols: dict[tuple, dict] = {}
    for s in scans:
        sel = default_decisions(s, choices=choices).selected_ids
        for c in s.candidates:
            if c.source == "column":
                key = (c.original, c.kind, c.category)
                it = cols.setdefault(key, {"ids": [], "on": False, "n": 0, "c": c})
                it["n"] += c.count
            else:
                key = (c.parent or c.original) if names_shown else c.id
                it = groups.setdefault(c.category, {}).setdefault(
                    (key, c.original), {"ids": [], "on": False, "n": 0, "c": c, "forms": 1})
                it["n"] += c.count
                it["forms"] = max(it["forms"], c.forms)
            it["ids"].append(c.id)
            it["on"] = it["on"] or c.id in sel

    numbers: dict[str, int] = {}
    lines = [t["head"]]
    n = 0

    def emit(it, text):
        nonlocal n
        n += 1
        for i in it["ids"]:
            numbers[i] = n
        lines.append(f"  {n}. [{'x' if it['on'] else ' '}] {text}")

    for cat in sorted(groups, key=lambda k: order.index(k) if k in order else 99):
        lines.append(f"- {labels.get(cat, cat)}:")
        items = sorted(groups[cat].values(), key=lambda it: (is_auto(it["c"]), -it["n"]))
        for it in items:
            c = it["c"]
            name = c.original if names_shown else f"{t['hidden']} ({c.id})"
            text = f"{name} ×{it['n']}"
            if it["forms"] > 1:
                text += t["forms"](it["forms"] - 1)
            if is_well_known(c.parent or c.original):
                text += t["known"]
            elif is_auto(c):
                text += t["auto"]
            emit(it, text)
    if cols:
        lines.append(f"- {t['columns']}:")
        for (name, where, cat), it in cols.items():
            if lang == "ru":
                where = _WHERE_RU.sub(r"лист \1, столбец \2", where)
            emit(it, t["col"].format(name=name, where=where, n=it["n"], cat=cat))
    if n == 0:
        lines.append(t["empty"])
    else:
        lines += ["", t["how"]]
    lines += ["", f"* {t['yes']}", f"* {t['no']}"]
    return "\n".join(lines), numbers
