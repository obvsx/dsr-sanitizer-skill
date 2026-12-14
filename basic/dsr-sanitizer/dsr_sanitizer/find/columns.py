"""Spreadsheet columns whose header says the values are personal or identifying data.

A column headed `passport_number`, `ИНН`, `Телефон` or `ФИО` holds data to hide even when
each value looks harmless on its own (a bare number). Such a column becomes one item of
the final list; when the user keeps it, every value in the column is replaced.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .patterns import LEGAL

# (category, header pattern). Matched against the header with `_`, `-`, `.` as spaces,
# case-insensitive, as whole words (a Russian word may take an ending: `паспорта`).
_RULES: list[tuple[str, str]] = [
    ("ID", r"passport|паспорт\w*|серия и номер|inn|инн|snils|снилс|ogrnip|огрнип|"
           r"tax id|ssn|social security|id card|national id|driver'?s? licen[cs]e|"
           r"водительское удостоверение|в/у|полис\w*|policy number|"
           r"account( number| no)?|acc no|iban|bic|бик|р/с|расч[её]тный сч[её]т|сч[её]т|счета|"
           r"card( number| no)?|номер карты|карт[аы]|"
           r"date of birth|birth ?date|dob|дата рождения"),
    ("PER", r"full ?name|first ?name|last ?name|surname|middle ?name|given name|family name|"
            r"client name|customer name|employee name|contact name|contact person|person|"
            r"фио|ф\.и\.о\.?|фамилия|имя|отчество|сотрудник|контактное лицо|"
            r"phone( number)?|tel|mobile|cell|телефон\w*|тел|моб\w*|"
            r"e-?mail|mail|почта|эл\.? ?почта|электронная почта|login|логин|telegram|"
            r"username|user name"),
    ("ORG", r"company|organi[sz]ation|client|customer|supplier|vendor|partner|counterparty|"
            r"компания|организация|контрагент\w*|клиент\w*|поставщик\w*|партн[её]р\w*|заказчик\w*"),
    ("LOC", r"address|street|адрес\w*|улица|место жительства|место рождения|"
            r"registration address|адрес регистрации|прописка"),
]
_COMPILED = [(cat, re.compile(r"(?<![\w])(?:" + pat + r")(?![\w])", re.IGNORECASE))
             for cat, pat in _RULES]
# Values that say "nothing here": never coded.
_EMPTY = {"-", "—", "–", "n/a", "na", "нет", "none", "null", "0", "?", "x", "х"}


def classify_header(header: str) -> str | None:
    """The category of the data under this header, or None for an ordinary column."""
    h = " ".join(re.sub(r"[_\-.]+", " ", header or "").split())
    if not h or len(h) > 60:
        return None
    for cat, rx in _COMPILED:
        if rx.search(h):
            return cat
    return None


@dataclass
class Column:
    sheet: str
    letter: str
    header: str
    category: str
    values: list[str] = field(default_factory=list)  # distinct, in order of appearance


def fits(category: str, values) -> bool:
    """At least two thirds of the values look like the header says: a number for an
    identifier, letters for a company or a place, letters or a phone-like number for a
    person. A key/value block (`Клиент | Ромашка` above `Менеджер | 42`) is no column."""
    def one(v: str) -> bool:
        digits = sum(ch.isdigit() for ch in v)
        letters = any(ch.isalpha() for ch in v)
        if category == "ID":
            return digits >= 4
        if category == "PER":
            return letters or digits >= 5
        return letters
    values = list(values)
    return bool(values) and sum(one(v) for v in values) * 3 >= len(values) * 2


def keep_value(v: str) -> bool:
    v = v.strip()
    return len(v) >= 2 and v.casefold() not in _EMPTY


_LEGAL_VALUE = re.compile(r"^(?:" + "|".join(LEGAL) + r")[ \t\u00a0]*[«\"“„]?(.+?)[»\"”“]?$")


def column_terms(values, category: str) -> list[str]:
    """The terms a column's values give: a company name without its legal form
    (`ООО «Лютик»` → `Лютик`), so the form stays readable and the name shares its code."""
    out = []
    for v in values:
        v = " ".join(str(v).split())
        if category == "ORG":
            m = _LEGAL_VALUE.match(v)
            if m and m.group(1).strip():
                v = m.group(1).strip()
        if v and v not in out:
            out.append(v)
    return out
