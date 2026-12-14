"""`python3 -m dsr_sanitizer prompt [file]`: the instruction to give the AI together with a coded file.

The AI must keep every code exactly and change only the case tag when a name
changes its grammatical role; otherwise restore puts the name back in the wrong
case. With a coded file, a legend lists its codes by category (and the gender
of people, so the AI can agree verbs: `согласовала`). No originals are printed.
"""

from __future__ import annotations

from pathlib import Path

from . import formats, morph
from .restore import iter_tokens

CATEGORY_RU = {"PER": "человек", "ORG": "организация", "LOC": "место", "UNIT": "подразделение",
               "ROLE": "должность", "BRAND": "продукт или бренд", "TERM": "термин",
               "ID": "номер документа, счёта или другой идентификатор"}
CATEGORY_EN = {"PER": "person", "ORG": "organisation", "LOC": "place", "UNIT": "department",
               "ROLE": "job title", "BRAND": "product or brand", "TERM": "term",
               "ID": "document, account or other identifier"}

RU = """В тексте имена заменены кодами вида (ORG-K7F3M9QX:gen).
Правила для кодов:
1. Копируй каждый код точно, со скобками; не переводи, не склоняй, не объединяй и не придумывай коды.
2. Если в твоём тексте имя стоит в другом падеже, меняй только тег после двоеточия:
   nom (кто? что?), gen (кого? чего?), dat (кому? чему?), acc (кого? что?), ins (кем? чем?),
   loc (о ком? о чём?); для множественного числа добавь .pl (например, gen.pl).
   Пример: «у (ORG-K7F3M9QX:nom)» → «у (ORG-K7F3M9QX:gen)», «о (ORG-K7F3M9QX:nom)» → «о (ORG-K7F3M9QX:loc)».
3. Тег inv означает несклоняемое слово: оставляй inv. Суффикс #2 после тега (если есть) сохраняй.
Категории: PER человек, ORG организация, LOC место, UNIT подразделение, ROLE должность,
BRAND продукт, TERM термин."""

EN = """Names in this text are replaced with codes such as (ORG-K7F3M9QX:gen).
Rules for the codes:
1. Copy every code exactly, brackets included; never translate, merge, split or invent codes.
2. When a name changes its grammatical role in your text, change only the case tag after the
   colon: nom gen dat acc ins loc (Russian cases), add .pl for plural (gen.pl).
   Example: "у (ORG-K7F3M9QX:nom)" → "у (ORG-K7F3M9QX:gen)".
3. The tag inv marks a word that doesn't decline: keep inv. Keep a #2 suffix after the tag.
Categories: PER person, ORG organisation, LOC place, UNIT department, ROLE job title,
BRAND product, TERM term."""

GENDER_RU = {"masc": "мужской род", "femn": "женский род", "neut": "средний род"}
GENDER_EN = {"masc": "male", "femn": "female", "neut": "neuter"}


def codes_in(path: Path) -> list[str]:
    fmt = formats.for_path(path)
    doc = fmt.load(path)
    seen: dict[str, None] = {}
    for _, text in fmt.texts(doc):
        for tok in iter_tokens(text):
            seen.setdefault(tok.code, None)
    return list(seen)


def build(path: Path | None = None, key=None, english: bool = False) -> str:
    lines = [EN if english else RU]
    if path is not None:
        codes = codes_in(Path(path))
        if codes:
            lines.append("")
            lines.append("Codes in this file:" if english else "Коды в этом файле:")
            cats = CATEGORY_EN if english else CATEGORY_RU
            genders = GENDER_EN if english else GENDER_RU
            for code in codes:
                cat = code.split("-", 1)[0]
                line = f"- {code}: {cats.get(cat, cat)}"
                ve = key.get(code) if key is not None else None
                if ve is not None and cat == "PER" and ve.lemma:
                    g = _person_gender(ve.lemma)
                    if g:
                        line += f", {genders[g]}"
                lines.append(line)
    return "\n".join(lines)


def _person_gender(name: str) -> str | None:
    """Gender of a person from the surname or first name (never printed itself)."""
    for word in name.split():
        g = morph.gender_of(word)
        if g in ("masc", "femn"):
            return g
    return None
