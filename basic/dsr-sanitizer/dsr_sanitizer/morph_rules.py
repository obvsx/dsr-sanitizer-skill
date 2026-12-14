"""Built-in Russian endings rules: the standard-library backend for `morph`.

It classifies a word by its ending (plus a few small in-file lists) and applies
an endings table. When a word's class is uncertain, several paradigms are
returned: the first is used for case tags, all of them for matching, so an
irregular word still gets found. A word whose shape isn't handled gets no
paradigm at all (treated as `inv`), never an invented one.
"""

from __future__ import annotations

import re

VOWELS = "аеёиоуыэюя"
HUSH = "жшщч"
VELAR = "гкх"

# Words that never decline (borrowed nouns, place names).
INDECLINABLE = set("""
сочи кофе токио баку такси метро кино пальто кафе меню жюри шоссе депо радио
интервью кенгуру какао пюре резюме осло монако бордо глазго чикаго онтарио
тбилиси хельсинки бали дели перу чили конго того миссисипи огайо торонто
сан-франциско колорадо сорренто эскимо авокадо манго лото домино трюмо бюро
""".split())

# Feminine nouns in -ь (the rest of -ь nouns are masculine, except the endings
# in FEM_SOFT_ENDINGS).
FEM_SOFT = set("""
казань пермь обь сибирь тверь рязань тюмень сызрань кемь керчь русь лань
ладонь мышь ночь речь дочь мать вещь помощь печь ложь рожь тень боль роль соль
цель связь сеть дверь степь медь сталь даль ель модель область площадь
лошадь жизнь честь власть новость часть сумма ткань нефть ось осень плесень
""".split())
FEM_SOFT_ENDINGS = ("ость", "есть", "сть", "знь", "нь", "чь", "шь", "жь", "щь", "дь")
MASC_SOFT = set("""
день пень огонь конь камень ремень корень олень кремль рубль руль путь
гость зверь царь король учитель писатель словарь январь февраль апрель
июнь июль сентябрь октябрь ноябрь декабрь мартель лагерь ноготь кашель
""".split())

# Fleeting vowels (the vowel drops in every other form).
FLEETING = {
    "лев": "льв", "лед": "льд", "лёд": "льд", "рот": "рт", "лоб": "лб", "сон": "сн",
    "день": "дн", "пень": "пн", "ров": "рв", "мох": "мх", "угол": "угл",
    "орел": "орл", "орёл": "орл", "козел": "козл", "котел": "котл", "посол": "посл",
    "узел": "узл", "ветер": "ветр", "пепел": "пепл", "ремень": "ремн",
    "камень": "камн", "огонь": "огн", "ноготь": "ногт", "павел": "павл",
    "кашель": "кашл", "уголь": "угл", "корень": "корн",
}
NOT_FLEETING_OK = ("восток", "урок", "поток", "срок", "сок", "рок", "порок", "игрок",
                   "человек", "век", "чебурек", "кузнец", "молодец")

# First names ending in -ина/-ына that are not feminine surnames.
FEM_NAMES_INA = set("""
марина ирина полина алина галина регина карина арина валентина кристина ангелина
нина дина зарина мальвина ксения екатерина устина марта элина эвелина
""".split())

ADJ_ENDINGS = ("ый", "ий", "ой", "ая", "яя", "ое", "ее", "ые", "ие")


def _y(stem: str) -> str:
    return "и" if stem[-1:] in VELAR + HUSH else "ы"


def _oe(stem: str) -> str:
    """о after hard consonants, е after hushing sounds and ц (unstressed: take е)."""
    return "е" if stem[-1:] in HUSH + "ц" else "о"


def _plural_case(par: dict, animate: bool) -> None:
    if "nom.pl" in par and "gen.pl" in par:
        par["acc.pl"] = par["gen.pl"] if animate else par["nom.pl"]


def _letters(word: str) -> str:
    return "".join(ch for ch in word if ch.isalpha())


# --------------------------------------------------------------------------- #
# Noun classes
# --------------------------------------------------------------------------- #

def _fem_a(w: str, animate: bool) -> dict:
    s = w[:-1]
    par = {
        "nom": w, "gen": s + _y(s), "dat": s + "е", "acc": s + "у",
        "ins": s + _oe(s) + "й", "loc": s + "е",
        "nom.pl": s + _y(s), "gen.pl": _gen_pl_zero(s), "dat.pl": s + "ам",
        "ins.pl": s + "ами", "loc.pl": s + "ах",
    }
    _plural_case(par, animate)
    return par


def _gen_pl_zero(s: str) -> str:
    """Genitive plural with a zero ending (ромашк → ромашек, банк → банок)."""
    if len(s) >= 2 and s[-1] == "к" and s[-2] not in VOWELS:
        c2 = s[-2]
        if c2 in HUSH:
            return s[:-1] + "ек"
        if c2 in "йь":
            return s[:-2] + "ек"
        return s[:-1] + "ок"
    return s


def _fem_ya(w: str, animate: bool) -> dict:
    s = w[:-1]
    soft_vowel = s[-1:] in VOWELS
    hush = s[-1:] in HUSH
    a = "а" if hush else "я"
    par = {
        "nom": w, "gen": s + "и", "dat": s + "е", "acc": s + "ю",
        "ins": s + "ей", "loc": s + "е",
        "nom.pl": s + "и", "gen.pl": s + ("й" if soft_vowel else "ь"),
        "dat.pl": s + a + "м", "ins.pl": s + a + "ми", "loc.pl": s + a + "х",
    }
    _plural_case(par, animate)
    return par


def _fem_iya(w: str, animate: bool) -> dict:
    s = w[:-1]  # ...и
    par = {
        "nom": w, "gen": s + "и", "dat": s + "и", "acc": s + "ю", "ins": s + "ей",
        "loc": s + "и",
        "nom.pl": s + "и", "gen.pl": s + "й", "dat.pl": s + "ям", "ins.pl": s + "ями",
        "loc.pl": s + "ях",
    }
    _plural_case(par, animate)
    return par


def _fem_ya_soft_sign(w: str, animate: bool) -> dict:  # статья, Илья
    s = w[:-1]  # ...ь
    par = {
        "nom": w, "gen": s + "и", "dat": s + "е", "acc": s + "ю", "ins": s + "ей",
        "loc": s + "е",
        "nom.pl": s + "и", "gen.pl": s[:-1] + "ей", "dat.pl": s + "ям",
        "ins.pl": s + "ями", "loc.pl": s + "ях",
    }
    _plural_case(par, animate)
    return par


def _fem_soft(w: str, animate: bool) -> dict:  # Казань
    s = w[:-1]
    a = "а" if s[-1:] in HUSH else "я"
    par = {
        "nom": w, "gen": s + "и", "dat": s + "и", "acc": w, "ins": w + "ю",
        "loc": s + "и",
        "nom.pl": s + "и", "gen.pl": s + "ей", "dat.pl": s + a + "м",
        "ins.pl": s + a + "ми", "loc.pl": s + a + "х",
    }
    _plural_case(par, animate)
    return par


def _masc_soft(w: str, animate: bool, stem: str | None = None) -> dict:  # Кремль
    s = stem or w[:-1]
    par = {
        "nom": w, "gen": s + "я", "dat": s + "ю", "ins": s + "ем", "loc": s + "е",
        "nom.pl": s + "и", "gen.pl": s + "ей", "dat.pl": s + "ям", "ins.pl": s + "ями",
        "loc.pl": s + "ях",
    }
    par["acc"] = par["gen"] if animate else w
    _plural_case(par, animate)
    return par


def _masc_j(w: str, animate: bool) -> dict:  # Сергей, Китай, Василий
    s = w[:-1]
    ii = w.endswith("ий")
    par = {
        "nom": w, "gen": s + "я", "dat": s + "ю", "ins": s + "ем",
        "loc": s + ("и" if ii else "е"),
        "nom.pl": s + "и", "gen.pl": s + "ев", "dat.pl": s + "ям", "ins.pl": s + "ями",
        "loc.pl": s + "ях",
    }
    par["acc"] = par["gen"] if animate else w
    _plural_case(par, animate)
    return par


def _masc_hard(w: str, animate: bool, stem: str | None = None, ins_e: bool | None = None) -> dict:
    s = stem or w
    hush = s[-1:] in HUSH
    if ins_e is None:
        ins_e = hush
    par = {
        "nom": w, "gen": s + "а", "dat": s + "у", "ins": s + ("ем" if ins_e else "ом"),
        "loc": s + "е",
        "nom.pl": s + _y(s), "gen.pl": s + ("ей" if hush else "ов"), "dat.pl": s + "ам",
        "ins.pl": s + "ами", "loc.pl": s + "ах",
    }
    par["acc"] = par["gen"] if animate else w
    _plural_case(par, animate)
    return par


def _neut_o(w: str, animate: bool) -> dict:  # Озеро
    s = w[:-1]
    par = {
        "nom": w, "gen": s + "а", "dat": s + "у", "acc": w, "ins": s + "ом", "loc": s + "е",
        "nom.pl": s + "а", "gen.pl": s, "dat.pl": s + "ам", "ins.pl": s + "ами",
        "loc.pl": s + "ах",
    }
    _plural_case(par, animate)
    return par


def _neut_e(w: str, animate: bool) -> dict:  # Море, Солнце
    s = w[:-1]
    hard = s[-1:] in HUSH + "ц"
    a, u = ("а", "у") if hard else ("я", "ю")
    par = {
        "nom": w, "gen": s + a, "dat": s + u, "acc": w, "ins": s + "ем", "loc": s + "е",
        "nom.pl": s + a, "gen.pl": s + ("" if hard else "ей"), "dat.pl": s + a + "м",
        "ins.pl": s + a + "ми", "loc.pl": s + a + "х",
    }
    _plural_case(par, animate)
    return par


def _neut_ie(w: str, animate: bool) -> dict:  # Управление, Поморье
    s = w[:-1]  # ...и / ...ь
    ie = s.endswith("и")
    par = {
        "nom": w, "gen": s + "я", "dat": s + "ю", "acc": w, "ins": s + "ем",
        "loc": s + ("и" if ie else "е"),
        "nom.pl": s + "я", "gen.pl": s[:-1] + ("ий" if ie else "ий"), "dat.pl": s + "ям",
        "ins.pl": s + "ями", "loc.pl": s + "ях",
    }
    _plural_case(par, animate)
    return par


def _surname_m(w: str) -> dict:  # Петров, Пушкин
    par = {
        "nom": w, "gen": w + "а", "dat": w + "у", "acc": w + "а", "ins": w + "ым",
        "loc": w + "е",
        "nom.pl": w + "ы", "gen.pl": w + "ых", "dat.pl": w + "ым", "acc.pl": w + "ых",
        "ins.pl": w + "ыми", "loc.pl": w + "ых",
    }
    return par


def _surname_f(w: str) -> dict:  # Петрова
    s = w[:-1]
    return {
        "nom": w, "gen": s + "ой", "dat": s + "ой", "acc": s + "у", "ins": s + "ой",
        "loc": s + "ой",
        "nom.pl": s + "ы", "gen.pl": s + "ых", "dat.pl": s + "ым", "acc.pl": s + "ых",
        "ins.pl": s + "ыми", "loc.pl": s + "ых",
    }


# --------------------------------------------------------------------------- #
# Adjectives
# --------------------------------------------------------------------------- #

def _adj_kind(w: str):
    """(stem, own gender, flavour) for an adjective in the nominative, or None."""
    for end, gender in (("ый", "masc"), ("ий", "masc"), ("ой", "masc"), ("ая", "femn"),
                        ("яя", "femn"), ("ое", "neut"), ("ее", "neut"), ("ые", "plur"),
                        ("ие", "plur")):
        if w.endswith(end) and len(w) > len(end) + 1:
            stem = w[:-2]
            soft = end in ("ий", "яя", "ее") and stem[-1:] not in VELAR + HUSH
            if end == "ие":
                soft = stem[-1:] not in VELAR + HUSH
            stressed = end == "ой"
            return stem, gender, ("soft" if soft else
                                  "velar" if stem[-1:] in VELAR else
                                  "hush" if stem[-1:] in HUSH else "hard"), stressed
    return None


def _adj_table(stem: str, flavour: str, stressed: bool, animate: bool) -> dict:
    soft = flavour == "soft"
    hard_y = flavour == "hard"
    hush_unstressed = flavour == "hush" and not stressed
    o = "е" if soft or hush_unstressed else "о"
    i = "ы" if hard_y else "и"
    if soft:
        masc_nom = stem + "ий"
    elif stressed:
        masc_nom = stem + "ой"
    else:
        masc_nom = stem + ("ый" if hard_y else "ий")
    t = {}
    # masculine
    t["masc"] = {
        "nom": masc_nom, "gen": stem + o + "го", "dat": stem + o + "му",
        "ins": stem + i + "м", "loc": stem + o + "м",
    }
    t["masc"]["acc"] = t["masc"]["gen"] if animate else masc_nom
    fem_obl = stem + ("ей" if soft or hush_unstressed else "ой")
    t["femn"] = {
        "nom": stem + ("яя" if soft else "ая"), "gen": fem_obl, "dat": fem_obl,
        "acc": stem + ("юю" if soft else "ую"), "ins": fem_obl, "loc": fem_obl,
    }
    neut_nom = stem + ("ее" if soft or hush_unstressed else "ое")
    t["neut"] = dict(t["masc"])
    t["neut"]["nom"] = neut_nom
    t["neut"]["acc"] = neut_nom
    plur = {
        "nom.pl": stem + i + "е", "gen.pl": stem + i + "х", "dat.pl": stem + i + "м",
        "ins.pl": stem + i + "ми", "loc.pl": stem + i + "х",
    }
    plur["acc.pl"] = plur["gen.pl"] if animate else plur["nom.pl"]
    for g in ("masc", "femn", "neut"):
        t[g].update(plur)
    return t


def adj_forms(word: str, gender, animate: bool) -> dict[str, str] | None:
    w = word.lower()
    k = _adj_kind(w)
    if not k:
        return None
    stem, own, flavour, stressed = k
    table = _adj_table(stem, flavour, stressed, animate)
    g = gender if gender in ("masc", "femn", "neut") else own
    if g == "plur" or g not in table:
        g = "masc"
    return table[g]


def _is_adjective(w: str) -> bool:
    if not w.endswith(ADJ_ENDINGS) or len(w) < 4:
        return False
    if w.endswith(("ние", "тие", "вие", "мие", "рие", "лие", "дие")):
        return False  # Управление, развитие: neuter nouns
    if w.endswith("ий") and w[-3:-2] not in VELAR + HUSH and not w.endswith(("ний",)):
        return False  # Василий, санаторий
    if w.endswith("ний") and not w.endswith(("нний", "шний", "жний", "дний", "хний")):
        return False  # Антоний (nouns); синий-type adjectives are rare in names
    if w.endswith("ой") and len(w) <= 5:
        return False  # герой, бой
    if w.endswith(("ая", "яя")) and len(w) <= 4:
        return False
    return True


# --------------------------------------------------------------------------- #
# Word paradigms
# --------------------------------------------------------------------------- #

def _fleeting_stem(w: str) -> str | None:
    if w in FLEETING:
        return FLEETING[w]
    if w.endswith(NOT_FLEETING_OK):
        return None
    if len(w) >= 5 and w.endswith(("ок", "ёк", "ек", "ец")):
        before = w[-3]
        if w.endswith("ец"):
            if before in VOWELS:
                return w[:-3] + before + "йц"
            return w[:-2] + "ц"
        if w.endswith(("ёк", "ек")):
            if before in VOWELS:
                return w[:-2] + "йк"
            if before in "лн":
                return w[:-2] + "ьк"
            return w[:-2] + "к"
        return w[:-2] + "к"
    return None


def _classify(w: str, orig: str, category: str | None) -> list[dict]:
    animate = category == "PER"
    capital = orig[:1].isupper()
    person_like = category in (None, "PER", "TERM") and capital or category == "PER"
    pars: list[dict] = []

    if w in INDECLINABLE:
        return []
    last = w[-1]

    # Adjective-shaped words (Высоцкий, Толстой, Северный).
    if _is_adjective(w):
        stem, own, flavour, stressed = _adj_kind(w)
        if own == "plur":
            return []
        anim = animate or (person_like and w.endswith(("ский", "цкий", "ская", "цкая", "ой")))
        table = _adj_table(stem, flavour, stressed, anim)
        return [table[own]]

    if w.endswith("ых") or w.endswith("их"):
        return []  # Черных, Долгих: indeclinable surnames
    if last in "иуюэы" or w.endswith("енко"):
        return []
    if last == "о":
        if w[-2] in VOWELS:
            return []  # Токио, радио
        return [_neut_o(w, animate)]
    if last == "е":
        if w.endswith(("ие", "ье")):
            return [_neut_ie(w, animate)]
        if w[-2] in HUSH + "ц" or w in ("море", "поле", "горе"):
            return [_neut_e(w, animate)]
        return []
    if w.endswith("ия"):
        return [_fem_iya(w, animate)]
    if w.endswith("ья"):
        return [_fem_ya_soft_sign(w, animate)]
    if last == "я":
        return [_fem_ya(w, animate or person_like and capital)]
    if last == "а":
        noun = _fem_a(w, animate)
        fem_surname = w.endswith(("ова", "ева", "ёва")) and person_like or (
            category == "PER" and w.endswith(("ина", "ына")) and w not in FEM_NAMES_INA)
        if fem_surname:
            return [_surname_f(w), noun]
        if w.endswith(("ова", "ева", "ёва", "ина", "ына")) and w not in FEM_NAMES_INA:
            return [noun, _surname_f(w)]
        return [noun]
    if last == "ь":
        if w in FEM_SOFT:
            fem = True
        elif w in MASC_SOFT:
            fem = False
        else:
            fem = w.endswith(FEM_SOFT_ENDINGS)
        stem = FLEETING.get(w)
        masc = _masc_soft(w, animate, stem=stem)
        femp = _fem_soft(w, animate)
        return [femp, masc] if fem else [masc, femp]
    if last == "й":
        return [_masc_j(w, animate)]
    if last in VOWELS:
        return []
    if not w[-1].isalpha():
        return []

    # Consonant: masculine nouns and -ов/-ин surnames.
    surname_m_ov = w.endswith(("ов", "ев", "ёв")) and len(w) >= 4
    surname_m_in = w.endswith(("ин", "ын")) and len(w) >= 4
    noun_pars = []
    fs = _fleeting_stem(w)
    hush = w[-1:] in HUSH
    if fs:
        noun_pars.append(_masc_hard(w, animate, stem=fs))
        noun_pars.append(_masc_hard(w, animate))
    else:
        noun_pars.append(_masc_hard(w, animate))
    if hush:  # ins -ем/-ом depends on stress: match both
        noun_pars.append(_masc_hard(w, animate, stem=fs, ins_e=False))
    if (surname_m_ov and person_like) or (surname_m_in and category == "PER"):
        pars = [_surname_m(w)] + noun_pars
    elif surname_m_ov or surname_m_in:
        pars = noun_pars + [_surname_m(w)]
    else:
        pars = noun_pars
    return pars


def word_paradigms(word: str, category: str | None) -> list[dict[str, str]]:
    """Lower-case paradigms (tag → form) for one word in the nominative."""
    if not word or re.search(r"[A-Za-z0-9]", word) or not re.search(r"[А-Яа-яЁё]", word):
        return []
    letters = _letters(word)
    if len(letters) >= 2 and letters.isupper() and len(letters) <= 5:
        return []  # МТС, ООО: abbreviations
    w = word.lower()
    if "-" in w:
        head, _, tail = w.rpartition("-")
        orig_tail = word[len(head) + 1:]
        pars = word_paradigms(orig_tail, category) if tail else []
        if w in INDECLINABLE:
            return []
        return [{t: head + "-" + f for t, f in p.items()} for p in pars]
    return _classify(w, word, category)


def is_person_phrase(cores: list[str]) -> bool:
    if len(cores) < 2 or not all(c[:1].isupper() for c in cores if c):
        return False
    surname = re.compile(r"(ов|ев|ёв|ин|ын|ова|ева|ёва|ина|ына|ский|цкий|ская|цкая|"
                         r"ович|евич|ич|овна|евна|ична|инична)$")
    return any(surname.search(c.lower()) for c in cores if c)


def find_head(cores: list[str]) -> int | None:
    for i, c in enumerate(cores):
        if not c:
            continue
        if not re.search(r"[А-Яа-яЁё]", c):
            return i  # Latin/abbreviation as head: the phrase can't decline
        if not _is_adjective(c.lower()):
            return i
    return None


def _gender(w: str) -> str:
    if w.endswith(("а", "я")):
        return "femn"
    if w.endswith(("о", "е")):
        return "neut"
    if w.endswith("ь"):
        if w in FEM_SOFT or (w not in MASC_SOFT and w.endswith(FEM_SOFT_ENDINGS)):
            return "femn"
    return "masc"


def noun_info(word: str, category: str | None):
    return _gender(word.lower()), category == "PER"


def gender_of(word: str) -> str | None:
    if not word_paradigms(word, None):
        return None
    return _gender(word.lower())


def tag_of(surface: str, lemma: str, prev_word: str | None) -> str | None:
    return None  # morph.tag_of falls back to the generated forms


def rank_tags(surface: str, candidates) -> list[str] | None:
    return None  # morph.choose_tag uses the fixed preference order
