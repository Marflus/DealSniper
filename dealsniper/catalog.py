"""Reconnaissance du modèle vendu, d'après le titre : « Lenovo T480 thinkpad i5 » → « thinkpad t480 ».

La cote d'un modèle n'a de sens que si deux annonces du même appareil tombent sous la même clé, et deux
appareils différents sous deux clés. Une règle par famille de produits, écrite pour les titres réels des
annonces : ordre des mots libre (« T480 thinkpad »), marque absente (« Lenovo M720q »), variantes qui changent
le prix (« PS5 Digital », « Steam Deck OLED 1 To », « MacBook Pro M1 Max »), détails qui ne le changent pas
ignorés (couleur, « slim », taille d'écran).

Un modèle absent d'ici reste reconnu par la règle générale de market.model_key (marque + premier numéro).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from functools import lru_cache

from .utils.products import matches_all, query_variants, query_words, same_model
from .utils.text import tidy

Match = re.Match[str]
Rule = tuple[re.Pattern[str], Callable[[Match, str], str | None]]

_PC_WORDS = re.compile(r"\b(?:pc|portable|laptop|ordinateur|ordi|notebook|core|i[3579]|ryzen|ssd|windows|ddr[345])\b")
# PC de jeu que leur titre ne nomme pas autrement : « HP Victus 16 RTX 3050 », « MSI GF63 GTX 1650 ».
GAMING_LAPTOPS = (
    r"omen (?:x )?1[4-7]\w*|victus(?! (?:15l|desktop|tour))|loq|zephyrus|rog flow|"
    r"(?:rog )?strix (?:g(?:1[57]|[57]\d\d)\w*|scar)|rog g(?:l?[57]\d\d?|1[4-8])\w*|"
    r"tuf (?:gaming |dash )*(?:[af]1[4-8]|fx\d{3})\w*|fx[57]\d\d\w*|legion (?:[579]i?|y\d*|slim|pro)|"
    r"nitro (?:[5v]|1[4-8]|v ?1\d|an ?\d\w*)|helios|triton|katana|cyborg|bravo|stealth|raider|crosshair|"
    r"(?:vector|pulse|sword|delta|alpha|summit) (?:1[4-8]|g[lp]\d\d)|g[eflpsv]\d\d\w{0,3}|gt[6-8]\d(?!0)\w{0,3}|"
    r"dell g[357]|g[357] 1[57]|g1[4-8]|alienware (?:[mx] ?)?1[1-8]\w*|(?:aorus|aero) 1[4-7]\w*|gigabyte [ag][5-7]|"
    r"erazer (?!engineer|bandit|hunter|recon)|blade (?:1[4-8]|stealth)|ideapad gaming|"
    r"pavilion gaming(?! (?:desktop|tg|tp|tour))|xmg|clevo")
GAMING_TOWERS = (
    r"omen (?:[2-4][05]l|obelisk|8\d0|desktop)|victus (?:15l|desktop|tour)|legion t(?:ower|\d)|"
    r"pavilion gaming (?:desktop|tg\d*|tp\d*|tour)|predator (?:orion|g\d)|orion \d000|nitro n?[56]0|trident|infinite|"
    r"aegis|codex|nightblade|aurora|erazer (?:engineer|bandit|hunter|recon)|"
    r"rog (?:strix )?g(?:[at][123]5|10|20|21|35)\w*")
_BUILD_WORDS = re.compile(
    rf"\b(?:{GAMING_LAPTOPS}|{GAMING_TOWERS}|pcs?|portables?|laptops?|ordinateurs?|ordi|unites? centrales?|tours?|"
    r"config\w*|setup|station|i[3579]|ryzen|omen|legion|predator|alienware|erazer|(?<!sapphire )nitro)\b")
# « GTX 1070 retirée de mon PC gamer », « RX 580 pour PC fixe » : le PC cité n'est pas à vendre.
_NOT_THE_BUILD = re.compile(
    r"\b(?:pour|compatible|issue?|retiree?|demontee?|provenant|provient|sortie?|recuperee?|venant|ex|ancienne) "
    r"(?:(?:avec|de|d|du|mon|un|une|ma|tout|tous|ancien|ancienne) )*(?:pcs?|ordinateurs?|ordi|tours?|config\w*|setup)\b"
    r"(?: (?:gamer|gaming|fixe|portable|bureau))*")
_CARD_WORDS = re.compile(r"\b(?:cartes? (?:graphiques?|videos?)|gpu)\b")
# Gammes de cartes autant que de PC : « Asus ROG Strix RTX 3070 » ; la mémoire de la carte, ou « OC », les départage.
_CARD_OR_BUILD = re.compile(r"\b(?:strix|tuf|aorus)\b")
_CARD_DETAIL = re.compile(r"\b(?:oc|gddr\w*|o?(?:[468]|1[012]|24) ?g[bo]?)\b(?! ?(?:ram|ddr|ssd))")
# Numéros de ThinkPad connus : « Lenovo L340 » est un IdeaPad, « Lenovo T480 » un ThinkPad.
_THINKPADS = {
    "t": "400 410 420 430 431 440 450 460 470 480 490 495 500 510 520 530 540 550 560 570 580 590 14 15 16",
    "l": "380 390 412 420 430 440 450 460 470 480 490 512 520 530 540 560 570 580 590 13 14 15 16",
    "x": "13 120 121 130 131 140 200 201 220 230 240 250 260 270 280 380 390 395",
    "e": "430 431 440 450 455 460 465 470 475 480 485 490 495 530 531 540 550 555 560 565 570 575 580 585 590 595",
    "p": "40 43 50 51 52 53 70 71 72 73",
    "w": "500 510 520 530 540 541 550 700 701",
}
_KNOWN_THINKPAD = {letter + n for letter, numbers in _THINKPADS.items() for n in numbers.split()}


# Génération non dite : le processeur la donne (« T14 i5-1135G7 » est un Gen 2, « X1 Carbon i5-8265U » un Gen 7).
_CPU_SERIES = re.compile(r"\b(?:i[3579] ?)?(1[0-3])\d{2,3}(?:u|p|g\d)\b|\bi[3579] ?(1[0-3])\d{2,3}\b|"
                         r"\b(?:i[3579] ?)?([4-8])\d(\d)\du\b|\bi[3579] (?:de )?(\d{1,2})(?:e|eme|th) gen|"
                         r"\bi[3579] gen(?:eration)? ?(\d{1,2})\b")
_GEN_BY_CPU = {
    "e": {"10": 1, "11": 2, "12": 4, "13": 5, "4": 2, "5": 3},                      # E14, E15 (4 et 5 : Ryzen)
    "x1": {"5": 3, "6": 4, "7": 5, "8": 6, "10": 8, "11": 9, "12": 10, "13": 11},   # X1 Carbon
    "": {"10": 1, "11": 2, "12": 3, "13": 4, "4": 1, "5": 2, "6": 3},               # T14, L14, X13, P14s…
}


def _gen(text: str, after: int, width: int = 34) -> int:
    """« gen 3 », « G3 », « 3e génération » juste après la position donnée → 3, sinon 0."""
    m = re.search(r"(?<!i\d )\b(?:gen(?:eration)? ?|g)(\d{1,2})i?\b|"
                  r"(?<!i\d )(?<!i\d de )\b(\d{1,2})(?:e|eme|th|nd|rd|st)? gen(?:eration)?\b",
                  text[after:after + width])
    number = int(m.group(1) or m.group(2)) if m else 0
    return number if number <= 14 else 0


def _gen_by_cpu(text: str, family: str = "") -> int:
    m = _CPU_SERIES.search(text)
    if not m:
        return 0
    if family == "x1" and m.group(3) == "8" and m.group(4) == "6":
        return 7  # i5-8265U ; le Gen 6 a un i5-8250U
    return _GEN_BY_CPU[family].get(m.group(1) or m.group(2) or m.group(3) or m.group(5) or m.group(6), 0)


def _with_gen(name: str, number: int) -> str:
    return f"{name} gen {number}" if number else name


# « Carte NVIDIA T500 », « bureau PC 120 x 220 » : ni ThinkPad T500, ni ThinkPad X220.
_NOT_A_THINKPAD = re.compile(r"\b(?:nvidia|quadro) [tp]\d+$|\d ?(?:cm )?x \d+$")


def _thinkpad(m: Match, text: str) -> str | None:
    family, number, suffix = m.group("letter"), m.group("number"), m.group("suffix") or ""
    named = "thinkpad" in text
    if not named and (family + number not in _KNOWN_THINKPAD
                      or not ("lenovo" in text or _PC_WORDS.search(text))):
        return None
    if "thinkstation" in text or "thinkcentre" in text:
        return None
    if not named and _NOT_A_THINKPAD.search(text[:m.end()]):
        return None
    # À partir du T14 / X13 / E14, le numéro ne change plus : c'est la génération qui fait le prix.
    generation = 0
    if number in ("13", "14", "15", "16"):
        line = "e" if family == "e" else ""
        generation = _gen(text, m.end()) or _gen_by_cpu(text, line)
        if generation >= 8:  # « T14 11e génération » : celle du processeur
            generation = _GEN_BY_CPU[line].get(str(generation), 0)
    elif family + number == "p1":
        generation = _gen(text, m.end())
    return _with_gen(f"thinkpad {family}{number}{suffix}", generation)


def _thinkpad_x1(m: Match, text: str) -> str:
    """« X1 Carbon 6th gen », « X1 Carbon 7 », « X1 Carbon 2018 » ou « X1 Carbon i5-8250U »."""
    line, tail = m.group(1), text[m.end():m.end() + 30]
    number = _gen(text, m.end())
    if line == "carbon" and not number:
        year = re.search(r"\b20(1[5-9]|2[0-4])\b", tail)
        bare = re.match(r" ([1-9]|1[0-2])(?:e|eme|th)?\b(?! ?(?:go|gb|to|pouces|core|p\b))", tail)
        number = int(year.group(1)) - 12 if year else int(bare.group(1)) if bare else _gen_by_cpu(text, "x1")
    return _with_gen(f"thinkpad x1 {line}", number)


def _thinkcentre(m: Match, text: str) -> str | None:
    model = m.group(1)
    tiny = model[-1] in "qx" and len(model) >= 4  # « m720q », « m75q », « m920x » : se suffit à lui-même
    if "thinkpad" in text or not (tiny or re.search(r"\b(?:thinkcentre|tiny|lenovo)\b", text)):
        return None
    return _with_gen(f"thinkcentre {model}", _gen(text, m.end()) if model in ("m70q", "m75q", "m80q", "m90q") else 0)


# « Acheté en 2022 », « garantie jusqu'en 2026 », « batterie neuve 2023 » : pas l'année du modèle.
_YEAR = re.compile(r"\b20(?:0[6-9]|1\d|2\d)\b")
_NOT_ITS_YEAR = re.compile(r"\b(?:achet\w*|achat|facture|garantie?|jusqu|neu(?:f|ve)|servi|changee?|remplacee?|"
                           r"revisee?)\b\D{0,16}$")


def _year(text: str) -> str:
    """Année du modèle citée dans le titre, sinon ""."""
    return next((m.group() for m in _YEAR.finditer(text)
                 if not _NOT_ITS_YEAR.search(text[max(0, m.start() - 30):m.start()])), "")


# Numéro gravé sous l'appareil, fabriqué plusieurs années de suite : il ne dit que la gamme (et l'écran).
_APPLE_LINES = {"a1369": "air", "a1370": "air", "a1465": "air", "a1466": "air", "a1278": "pro", "a1425": "pro",
                "a1286": "pro 15", "a1398": "pro 15"}
# Celui-ci dit le modèle ; s'il en désigne plusieurs, le plus ancien, par prudence.
_APPLE_NUMBERS = {number: name for name, numbers in {
    "macbook 2015": "a1534",
    "macbook air 2018": "a1932", "macbook air 2020": "a2179", "macbook air m1": "a2337",
    "macbook air m2": "a2681 a2941", "macbook air m3": "a3113 a3114", "macbook air m4": "a3240 a3241",
    "macbook pro 2013": "a1502", "macbook pro 2016": "a1706 a1708", "macbook pro 2016 15": "a1707",
    "macbook pro 2018": "a1989", "macbook pro 2018 15": "a1990", "macbook pro 2019": "a2159",
    "macbook pro 2019 16": "a2141", "macbook pro 2020": "a2251 a2289", "macbook pro m1": "a2338",
    "macbook pro m1 pro": "a2442 a2485", "macbook pro m2 pro": "a2779 a2780",
    "ipad 5": "a1822 a1823", "ipad 6": "a1893 a1954", "ipad 7": "a2197 a2198 a2200",
    "ipad 8": "a2270 a2428 a2429 a2430", "ipad 9": "a2602 a2603 a2604 a2605", "ipad 10": "a2696 a2757 a2777",
    "ipad air 2": "a1566 a1567",
    "ipad air 3": "a2152 a2123 a2153 a2154", "ipad air 4": "a2316 a2324 a2325 a2072", "ipad air 5": "a2588 a2589 a2591",
    "ipad mini 4": "a1538 a1550", "ipad mini 5": "a2133 a2124 a2125 a2126", "ipad mini 6": "a2567 a2568 a2569",
}.items() for number in numbers.split()}
APPLE_NUMBERS = (*_APPLE_NUMBERS, *_APPLE_LINES)
_APPLE_NUMBER = re.compile(r"\b(a\d{4})\b")
# Depuis 2021, plus aucun MacBook à processeur Intel : l'année donne la puce.
_CHIP_BY_YEAR = {"air 2022": "m2", "air 2023": "m2", "air 2024": "m3", "air 2025": "m4", "pro 2021": "m1 pro",
                 "pro 2022": "m2"}
_BIG_SCREEN = re.compile(r"(?<!ram )(?<!memoire )(?<!os )(?<!i[3579] )\b(1[567])(?:[.,]\d)?\b"
                         r"(?! ?(?:go|gb|g\b|to|tb|ram|ddr|ssd|(?:128|256|500|512|1000|1024)\b))")
_BIG_SCREEN_NAMED = re.compile(r"\b(1[567])(?:[.,]\d)? ?(?:pouces?|inch|p\b)")


def _screen(text: str, after: int) -> str:
    """Taille d'écran d'un Mac : « 16 pouces », ou le nombre qui suit son nom ; ailleurs, « 16 » est la mémoire."""
    m = re.match(r" (?:20\d\d )?(1[3-7])(?:[.,]\d)?\b(?! ?(?:go|gb|g\b|to|ram|ddr))", text[after:]) \
        or re.search(r"\b(1[3-7])(?:[.,]\d)? ?(?:pouces?|inch)", text)
    return m.group(1) if m else ""


def _macbook(m: Match, text: str) -> str | None:
    number = _APPLE_NUMBER.search(text)
    engraved = _APPLE_NUMBERS.get(number.group(1), "") if number else ""
    named, _, large = _APPLE_LINES.get(number.group(1), "").partition(" ") if number else ("", "", "")
    line = m.group(1) or named
    year = _year(text)
    chip = re.search(r"\bm([1-6])(?: (pro|max|ultra))?\b", text)
    if chip:  # la puce fait le prix : « MacBook Air 2020 » existe en Intel et en M1
        variant = chip.group(2) or ""
        if line == "air" or re.search(r"\b13(?:[.,]3)?\b(?! ?(?:go|gb))", text):
            line, variant = line or "pro", ""  # « MacBook M1 Pro 13 pouces » : un MacBook Pro à puce M1
        elif not variant and _screen(text, m.end()) in (("14", "16") if chip.group(1) in "12" else ("16",)):
            variant = "pro"  # 14 pouces M1 ou M2, ou 16 pouces : toujours une puce Pro ou Max
        line = line or ("pro" if variant else "air")
        return f"macbook {line} m{chip.group(1)}{' ' + variant if variant else ''}"
    if re.search(r" m\d", engraved):  # « MacBook Air A2337 2020 » : la puce est connue, l'année ne la dit pas
        return engraved
    if recent := _CHIP_BY_YEAR.get(f"{line} {year}"):
        return f"macbook {line} {recent}"
    if not year:
        return engraved or (" ".join(filter(None, ("macbook", line, number.group(1)))) if number else None)
    line = line or ("air" if int(year) >= 2018 else "")  # le 12 pouces s'arrête en 2017
    size = ""
    if line == "pro":  # 15 et 16 pouces : i7 et 16 Go d'office, un tiers plus chers
        big = _BIG_SCREEN_NAMED.search(text) or _BIG_SCREEN.search(text)
        size = big.group(1) if big else engraved[len("macbook pro 2018 "):] or large
    return " ".join(filter(None, ("macbook", line, year, size)))


def _imac(m: Match, text: str) -> str | None:
    chip = re.search(r"\bm([1-6])\b", text)
    if chip:
        return f"imac m{chip.group(1)}"
    size, year = re.search(r"\b(20|21|24|27)(?:[.,]5)?\b", text[m.end():]), _year(text)
    return f"imac {size.group(1)} {year}" if size and year else None


def _mac_mini(m: Match, text: str) -> str | None:
    chip = re.search(r"\bm([1-6])(?: (pro))?\b", text)
    detail = chip.group(0) if chip else _year(text)
    return f"mac mini {detail}" if detail else None


# Année, génération ou puce → un seul nom par iPad. Clé : gamme, puis taille d'écran pour le Pro.
_IPADS = {
    "": {"2017": "5", "2018": "6", "2019": "7", "2020": "8", "2021": "9", "2022": "10", "2025": "11", "a16": "11"},
    "air": {"2013": "1", "2014": "2", "2019": "3", "2020": "4", "2022": "5", "m1": "5", "2024": "m2", "6": "m2",
            "2025": "m3", "7": "m3"},
    "mini": {"2012": "1", "2013": "2", "2014": "3", "2015": "4", "2019": "5", "2021": "6", "2024": "7"},
    "pro": {"2021": "m1", "2022": "m2", "2024": "m4", "2025": "m5"},
    "pro 11": {"1": "2018", "2": "2020", "3": "m1", "4": "m2"},
    "pro 12.9": {"1": "2015", "2": "2017", "3": "2018", "4": "2020", "5": "m1", "6": "m2"},
}


def _ipad(m: Match, text: str) -> str | None:
    family, tail = m.group(1) or "", text[m.end():m.end() + 40]
    if (number := _APPLE_NUMBER.search(text)) and (engraved := _APPLE_NUMBERS.get(number.group(1))):
        return engraved
    screen = re.search(r"\b(11|12[. ]9|13)\b(?! ?(?:go|gb|e|eme|th)\b)", tail) if family == "pro" else None
    size = screen.group(1).replace(" ", ".") if screen else ""
    chip = re.search(r"\b(m[1-5]|a16)\b", tail)
    rest = re.sub(r"\b\d{1,2}[. ]\d\b(?! ?(?:go|gb))|\b1[13]\b(?= ?(?:pouces|p\b))", " ", tail)  # « 10.2 pouces »
    if screen:
        rest = re.sub(rf"\b{screen.group(1)}\b", " ", rest)
    rank = re.search(r"\b(\d{1,2})(?:e|eme|ere|th|nd|rd|st)?(?: ?gen(?:eration)?)?\b(?![.]\d)"
                     r"(?! ?(?:go|gb|pouces|p\b|mois|ans?\b|jours?|euros?))", rest)
    detail = chip.group(1) if chip else rank.group(1) if rank and int(rank.group(1)) <= 11 else _year(tail)
    if not detail and not size:
        return None
    detail = _IPADS.get(f"{family} {size}".strip(), {}).get(detail) or _IPADS[family].get(detail, detail)
    return " ".join(p for p in ("ipad", family, size, detail) if p)


# « iPhone, 6 mois de garantie », « iPad, 10 euros de port » : pas son numéro.
_A_COUNT = re.compile(r" ?(?:mois|ans?|jours?|euros?|coques?|cables?|photos?|verres?)\b")


def _iphone(m: Match, text: str) -> str | None:
    number, variant = m.group(1), re.sub(r" ?\+", " plus", m.group(2) or "").strip()
    if _A_COUNT.match(text[m.end():]):
        return None
    if number == "se":  # « SE 2020 », « SE 2 », « SE 3e génération »
        year = _year(text)
        rank = re.match(r" ([1-3])(?:e|eme|ere|re|nd|rd|st)?\b(?! ?(?:go|gb|x\b))", text[m.end():])
        found = year if year in ("2016", "2020", "2022") else ("2016", "2020", "2022")[int(rank.group(1)) - 1] \
            if rank else ""
        return f"iphone se {found}".strip()
    return f"iphone {number}{'' if variant == 'e' else ' '}{variant}".strip()  # « iPhone 16e » d'un seul mot


_WATCHES = re.compile(r"\b(galaxy|samsung|pixel|huawei|honor|oneplus|xiaomi|redmi|amazfit|realme|oppo|garmin|mobvoi)\b")


def _watch(m: Match, text: str) -> str | None:
    """« Apple Watch Nike 45 mm série 7 » → « apple watch 7 » ; « Samsung Galaxy Watch 4 » n'est pas une Apple."""
    brand, tail = _WATCHES.search(text), text[m.end():m.end() + 40]
    named = re.search(r"\bseries? ?(\d{1,2}|se)\b", tail) or re.search(r"\b(ultra|se)(?: ([23]))?(?! ?mm)\b", tail) \
        or re.search(r"\b(\d{1,2})\b(?! ?(?:mm|go|gb|ans?|mois))", tail)
    if not named or (named.group(1).isdigit() and int(named.group(1)) > 11):
        return None
    if brand and "apple" not in text:
        name = {"samsung": "galaxy", "pixel": "google pixel"}.get(brand.group(1), brand.group(1))
    else:
        name = "apple"
    return " ".join(g for g in (f"{name} watch", *named.groups()) if g)


def _steam_deck(m: Match, text: str) -> str:
    tail = text[m.end():]
    big = re.search(r"\b1 ?(?:to|tb)\b", tail)
    if "oled" in text:
        return "steam deck oled 1to" if big else "steam deck oled"
    size = re.search(r"\b(64|256|512)(?: ?(?:go|gb))?\b", tail)
    return f"steam deck {size.group(1)}" if size else "steam deck"


# « Manette pro », « vendeur pro », « Pro Evolution Soccer » : pas une PS5 Pro.
_PRO_CONSOLE = re.compile(r"(?<!manette )(?<!manettes )(?<!vendeur )(?<!par un )(?<!par )(?<!controller )\bpro\b"
                          r"(?! (?:controller|evolution|evo|skater|cycling|league))")


def _playstation(m: Match, text: str) -> str:
    number, tail = m.group(1), text[m.end():m.end() + 40]
    if number in "45" and _PRO_CONSOLE.search(tail) and not re.search(r"\bslim\b", tail):
        return f"ps{number} pro"
    if number == "5" and re.search(r"\b(?:digital|digitale|numerique|sans lecteur)\b", tail):
        return "ps5 digital"
    return f"ps{number}"


def _xbox(m: Match, text: str) -> str:
    return "xbox " + " ".join(p for p in m.group(1).split() if p)


def _switch(m: Match, text: str) -> str | None:
    if "nintendo" not in text and not re.search(r"\b(?:console|oled|lite|joy ?con|jeux?|v[12]|zelda|mario)\b", text):
        return None  # « Switch HDMI », « switch 8 ports »
    if re.search(r"\bswitch 2\b", text):
        return "nintendo switch 2"
    return "nintendo switch" + (" oled" if re.search(r"\boled\b", text) else
                                " lite" if re.search(r"\blite\b", text) else "")


def _handheld(m: Match, text: str) -> str:
    """« New Nintendo 3DS XL » → « nintendo new 3ds xl » (la « New » vaut une fois et demie la première)."""
    large = " xl" if re.search(r"^(?: \w+)? (?:xl|ll)\b", text[m.end():]) else ""
    new = "new " if (m.group(1) or m.group(2)) and m.group(3) == "3ds" else ""  # la 2DS XL est toujours une « New »
    return f"nintendo {new}{m.group(3)}{large}"


def _game_boy(m: Match, text: str) -> str:
    """« GBA SP », « Game Boy SP » et « Gameboy Advance SP » : la même console."""
    if re.search(r"^(?: advanced?)? sp\b", text[m.end():]):
        return "game boy advance sp"
    kind = re.search(r"^ (advance|colou?r|pocket|light|micro)d?\b", text[m.end():])
    name = {"gba": "advance", "gbc": "color"}.get(m.group(1)) or (kind.group(1) if kind else "")
    return f"game boy {name.replace('colour', 'color')}".strip()


def _quest(m: Match, text: str) -> str | None:
    """« Oculus Quest 2 », « Casque VR Quest 2 » → « meta quest 2 » ; « Dragon Quest 3 » est un jeu."""
    if not m.group(1) and not re.search(r"\b(?:meta|oculus|vr|casque|realite virtuelle)\b", text):
        return None
    number = (m.group(2) or "").replace(" ", "") or ("1" if m.group(1) == "oculus" else "")
    return f"meta quest {number}" if number and "dragon quest" not in text else None


def _gpu(m: Match, text: str) -> str | None:
    card, build = _CARD_WORDS.search(text), _BUILD_WORDS.search(_NOT_THE_BUILD.sub(" ", text))
    if build and not (card and card.start() < build.start()):
        return None  # « PC gamer RTX 3070 » : le prix du PC, pas de la carte
    if not card and _CARD_OR_BUILD.search(text) and not _CARD_DETAIL.search(text):
        return None
    variant = re.sub(r" +", " ", (m.group(3) or "").strip())
    return f"{m.group(1)} {m.group(2)}{' ' + variant if variant else ''}"


def _hp_laptop(m: Match, text: str) -> str | None:
    family, sub = m.group(1), m.group(2)
    model = re.search(r"\b(\d{2,4}[a-z]?) ?(g\d{1,2})\b", text)
    if not model:
        lone = re.search(r"\b(\d{3,4}[a-z]?)\b", text[m.end():m.end() + 16])
        generation = re.search(r"\b(g\d{1,2})\b", text) if sub == "dragonfly" else None
        detail = lone.group(1) if lone else generation.group(1) if generation else ""
    else:
        detail = f"{model.group(1)} {model.group(2)}"
    return " ".join(p for p in (family, sub or "", detail) if p) if detail else None


def _hp_number(m: Match, text: str) -> str | None:
    """« HP 840 G5 » sans le nom de la gamme : le numéro la donne."""
    number, generation = m.group(1), m.group(2)
    family = ("elitebook" if number[:2] in ("82", "83", "84", "85") or number in ("1030", "1040") else
              "probook" if number[:2] in ("43", "44", "45", "47", "64", "65") else
              "elitedesk" if number in ("800", "705") else "prodesk" if number in ("400", "600") else None)
    if not family or "zbook" in text:
        return None
    return f"{family} {number} {generation}{_mini(text) if family.endswith('desk') else ''}"


# « Mini tour », « mini DisplayPort » : ni l'un ni l'autre ne dit que le PC est un mini PC.
_SMALL = r"mini(?! (?:tours?|tower|display\w*|dp|hdmi|jack))|micro(?! (?:tours?|tower|sd|atx))|mff|tiny"


def _mini(text: str) -> str:
    return " mini" if re.search(rf"\b(?:{_SMALL}|dm)\b", text) else ""


def _hp_desktop(m: Match, text: str) -> str | None:
    model = re.search(r"\b(\d{3}) ?(g\d{1,2})\b", text)
    return f"{m.group(1)} {model.group(1)} {model.group(2)}{_mini(text)}" if model else None


def _dell_number(family: str, digits: str = r"\d{4}") -> Callable[[Match, str], str | None]:
    def key(m: Match, text: str) -> str | None:
        # « Latitude E7470 » et « Latitude 7470 » : le même PC
        found = re.search(rf"\b[em]?({digits})\b(?! ?(?:go|gb|mah|mhz|dpi))", text[m.end():m.end() + 30]) \
            or re.search(rf"\b[em]?({digits})\b(?! ?(?:go|gb|mah|mhz|dpi))", text[max(0, m.start() - 12):m.start()])
        if not found or found.group(1) in {str(y) for y in range(2008, 2030)}:
            return None
        return f"{family} {found.group(1)}{_micro(text) if family == 'optiplex' else ''}"
    return key


# « Dell 7490 i5 » : numéros propres aux Latitude (un Inspiron ou un XPS n'en a pas de semblables).
_LATITUDES = "72[5789]0|73[789]0|74[4-9]0|e[5-7][2-5][3-7]0"
_OPTIPLEX = "30[4-9]0|50[4-9]0|70[1-9]0|90[12]0"


def _micro(text: str) -> str:
    return " micro" if re.search(rf"\b(?:{_SMALL}|usff)\b", text) else ""


def _surface(m: Match, text: str) -> str:
    return f"surface {m.group(1)} {m.group(2)}{'+' if m.group(3) else ''}"


# Numéro gravé sous l'appareil : 1796 est aussi celui du Pro 6, le Pro 5 est retenu par prudence.
_SURFACES = {"1631": "3", "1724": "4", "1796": "5", "1807": "5", "1866": "7", "1960": "7+", "1961": "7+", "1983": "8"}


def _surface_number(m: Match, text: str) -> str | None:
    return f"surface pro {_SURFACES[m.group(1)]}" if m.group(1) in _SURFACES else None


def _sonos(m: Match, text: str) -> str:
    name, tail = m.group(1), text[m.end():]
    if name in ("beam", "move", "roam"):
        second = re.match(r" (?:gen(?:eration)? ?)?(?:2|ii)(?:e|eme|nd)?(?![a-z0-9])", tail)
        return f"sonos {name} 2" if second else f"sonos {name}"
    if name == "play 5" and re.search(
            r"\bgen(?:eration)? ?(?:2|ii)\b|\b(?:2(?:e|eme|nd)?|ii|seconde) gen|^ (?:ii|s2)\b", tail):
        return "sonos play 5 gen 2"  # vaut deux fois et demie la première
    return f"sonos {name}"


def _bose_number(m: Match, text: str) -> str | None:
    """« Casque Bose 700 », « Bose NC 700 » : le casque ; la barre de son 700 a son propre prix."""
    if re.match(r" euros?\b", text[m.end():]):
        return None  # « Casque Bose, valeur 700 € »
    if re.search(r"\b(?:sound ?bar|barre)\b", text):
        return f"bose soundbar {m.group(1)}"
    return None if m.group(1) != "700" or re.search(r"\b(?:module|bass|caisson|surround|enceintes?)\b", text) \
        else "bose 700"


# Numéro sous le manche d'un Dyson : le vendeur qui ne connaît pas son modèle le recopie.
_DYSONS = {number: name for name, numbers in {
    "v6": "sv03 sv05 sv06 sv07 sv09", "v7": "sv11", "v8": "sv10 sv25", "v10": "sv12 sv27", "v11": "sv14 sv17 sv28",
    "v15": "sv22 sv47"}.items() for number in numbers.split()}


def _dyson_number(m: Match, text: str) -> str | None:
    return f"dyson {_DYSONS[m.group(1)]}" if m.group(1) in _DYSONS else None


def _marshall(m: Match, text: str) -> str | None:
    if "marshall" not in text:
        return None
    return f"marshall {m.group(1)} {_ROMAN.get(m.group(2) or '', m.group(2) or '')}".strip()


def _battery(text: str) -> str:
    """« + batterie » si elle est fournie avec l'outil : il vaut bien plus."""
    battery = re.search(r"\b(?:batteries?|accus?)\b", text)
    without = re.search(r"\bsans (?:batteries?|accus?)\b|\bnue?\b|\bsolo\b|\bbody only\b", text)
    return " + batterie" if battery and not without else ""


def _tool(m: Match, text: str) -> str:
    """Outil sans fil : la référence sans son suffixe de coffret (« DHP484RTJ », « DHP 484 » → « dhp484 »)."""
    return f"{m.group(1)} {m.group(2).replace(' ', '')}{_battery(text)}"


# « M18 Fuel », « M18 lot de 2 » : la gamme, pas une référence.
_NOT_A_TOOL = {"fuel", "lot", "et", "avec", "sans", "neuf", "neufs", "neuve", "pack", "kit", "set", "solo", "nu", "nue",
               "bon", "tres", "pour", "one", "key", "red", "li", "ion", "volt", "volts", "etat"}


def _milwaukee(m: Match, text: str) -> str | None:
    return None if m.group(2) in _NOT_A_TOOL else f"milwaukee {m.group(1)}{m.group(2)}{_battery(text)}"


def _raspberry(m: Match, text: str) -> str:
    ram = re.search(r"\b(1|2|4|8|16) ?(?:go|gb|g)\b", text[m.end():])
    board = m.group(1).replace(" ", "")
    return f"raspberry pi {board}{f' {ram.group(1)}go' if ram and board[0] in '45' else ''}"


def _galaxy(m: Match, text: str) -> str:
    """« S 21 5G Ultra » → « galaxy s21 ultra », « Note10 » → « galaxy note 10 »."""
    name = re.sub(r"^([sam]|tab s) (?=\d)", r"\1", re.sub(r"(?<=note|flip|fold)(?=\d)", " ", m.group(1)))
    variant = " ".join(re.sub(r"\b[45]g\b", " ", (m.group(2) or "").replace("+", " plus ")).split())
    return f"galaxy {name}{' ' + variant if variant else ''}"


_NINEBOT = re.compile(r"\b(g30|g2|g65|es[1-4]|e2[25]|e45|f2[05]?|f[34]0|f65|zt3|gt[123]|d[1-4][08]|p65|p100)"
                      r"[a-z]{0,3}\b")
_XIAOMI = re.compile(r"\b(?:m365 )?(pro ?[24]?|m365|1s|essential|elite|[345](?: (?:pro|lite|ultra|go|max|plus))?)\b"
                     r"(?! ?(?:km|ans?|mois|ah|v|w|h|vitesses?)\b)")


def _scooter(m: Match, text: str) -> str | None:
    """« Trottinette Xiaomi Mi Pro 2 » → « trottinette xiaomi pro 2 » ; « Segway Ninebot Max G30 » → « trottinette
    ninebot g30 ». Un téléphone Xiaomi n'en est pas une."""
    scooter = re.search(r"\bm365\b|\btrot+in+et+es?\b|\bscooter\b", text)
    if re.search(r"\b(?:ninebot|segway)\b", text):
        found = _NINEBOT.search(text)
        return f"trottinette ninebot {found.group(1)}" if found else None
    found = _XIAOMI.search(text[m.start():]) if scooter else None
    if not found:
        return None
    name = found.group(1).strip().replace("pro2", "pro 2")
    return f"trottinette xiaomi {name}" if name != "pro" else "trottinette xiaomi m365 pro"


def _nas(m: Match, text: str) -> str | None:
    if not re.search(r"\b(?:synology|nas|diskstation)\b", text):
        return None
    return f"synology {m.group(1)}{m.group(2)}{(m.group(3) or '').strip().replace('plus', '+')}"


def _airpods(m: Match, text: str) -> str:
    found = re.search(r"^ ?(?:gen(?:eration)? ?)?([2-4])(?:e|eme|nd|rd|th)?\b", text[m.end():])
    return " ".join(p for p in ("airpods", m.group(1), found and found.group(1)) if p)


_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "plus": "+"}  # « Mini II » et « Mini 2 » : le même appareil


def _fixed(template: str) -> Callable[[Match, str], str | None]:
    """Clé composée des groupes trouvés : « quietcomfort {1} »."""
    def key(m: Match, text: str) -> str:
        groups = [_ROMAN.get(g := (found or "").strip(), g) for found in m.groups()]
        return re.sub(r"\s+", " ", template.format("", *groups)).strip()
    return key


_BEFORE, _AFTER = r"(?<![a-z0-9])", r"(?![a-z0-9])"  # un nom entier : « t480 » n'est pas dans « rt4800 »


def _rule(pattern: str, key: Callable[[Match, str], str | None]) -> Rule:
    return re.compile(f"{_BEFORE}(?:{pattern}){_AFTER}"), key


RULES: list[Rule] = [
    # --- ordinateurs Lenovo
    _rule(r"(?:thinkpad )?x ?1 ?(carbon|yoga|nano|extreme|tablet|titanium)", _thinkpad_x1),
    _rule(r"(?P<letter>[tlxepw]) ?(?P<number>\d{3})(?P<suffix>[spi]?)", _thinkpad),
    _rule(r"(?P<letter>[tlxep])(?P<number>1[2-6]|1|[45]\d|7[0-3])(?P<suffix>[spiv]?)", _thinkpad),
    _rule(r"thinkpad (?P<letter>[tlxep]) (?P<number>1[3-6])(?P<suffix>)", _thinkpad),
    _rule(r"thinkbook (1[3-6][sp]?)", lambda m, text: _with_gen(f"thinkbook {m.group(1)}", _gen(text, m.end()))),
    _rule(r"thinkstation (?:\w+ )?(p\d{3}[a-z]?)(?: (?:\w+ )?(tiny))?", _fixed("thinkstation {1} {2}")),
    _rule(r"(m\d{2,3}[qestnpvx]?)", _thinkcentre),
    _rule(r"thinkcentre neo (\d{2}[a-z])", _fixed("thinkcentre neo {1}")),
    # --- Dell
    _rule(r"latitude", _dell_number("latitude")),
    _rule(r"(?<!haute )(?<!grande )(?<!de )precision", _dell_number("precision")),  # « souris haute précision 3200 »
    _rule(r"optiplex", _dell_number("optiplex", r"\d{3,4}")),
    _rule(r"xps", _dell_number("dell xps", r"9\d{3}")),
    _rule(rf"dell (?:pro )?e?({_LATITUDES})", lambda m, text: f"latitude {m.group(1).lstrip('e')}"),
    _rule(rf"dell ({_OPTIPLEX}) (?:micro|mff|usff)", _fixed("optiplex {1} micro")),
    # --- HP
    _rule(r"(elitebook|probook|zbook)(?: (x360|folio|firefly|studio|fury|power|create|revolve|dragonfly))?",
          _hp_laptop),
    _rule(r"(elitedesk|prodesk)", _hp_desktop),
    _rule(r"hp (\d{3,4}) ?(g\d{1,2})", _hp_number),
    _rule(r"hp (z\d{1,3})(?: (?:\w+ )?(g\d{1,2}))?", _fixed("hp {1} {2}")),
    # --- Apple
    _rule(r"mac ?book ?(air|pro)?", _macbook),
    _rule(r"i ?mac", _imac),
    _rule(r"mac ?mini", _mac_mini),
    _rule(r"i ?pad(?: (pro|air|mini))?", _ipad),
    _rule(r"i ?phone (1[0-9]|[4-8]s?|xs|xr|x|se|air)((?: (?:mini|plus|pro|max|air)| ?\+| ?e(?![a-z])){0,2})", _iphone),
    _rule(r"air ?pods(?: (pro|max))?", _airpods),
    _rule(r"home ?pod(?: (?:(mini)|(2)(?:e|eme|nd)?))?", _fixed("homepod {1} {2}")),
    _rule(r"apple ?tv(?: (4k|hd))?", _fixed("apple tv {1}")),
    _rule(r"(?:apple )?watch", _watch),
    # --- Microsoft
    _rule(r"surface pro 2017", _fixed("surface pro 5")),
    _rule(r"surface pro (1\d{3})", _surface_number),
    _rule(r"surface laptop go(?: (\d))?", _fixed("surface laptop go {1}")),
    _rule(r"surface (pro|laptop|go|book) (x|\d{1,2})(\+| plus)?", _surface),
    # --- consoles
    _rule(r"steam ?deck", _steam_deck),
    _rule(r"(?:ps|playstation) ?([1-5])", _playstation),
    _rule(r"ps ?one", _fixed("ps1")),
    _rule(r"ps ?vita|playstation vita|sony vita", _fixed("ps vita")),
    _rule(r"(?:sony )?psp(?: (?:\w+ )?(go|street))?", _fixed("psp {1}")),
    _rule(r"(new )?(?:nintendo )?(new )?([23]ds)(?! max)", _handheld),
    _rule(r"(?:nintendo )?ds (lite)|nintendo ds", _fixed("nintendo ds {1}")),
    _rule(r"(?:nintendo )?dsi(?: (xl))?", _fixed("nintendo dsi {1}")),
    _rule(r"(game ?boy|gba|gbc)", _game_boy),
    _rule(r"(?:nintendo )?game ?cube", _fixed("nintendo gamecube")),
    _rule(r"nintendo 64(?! ?(?:go|gb))|n64", _fixed("nintendo 64")),
    _rule(r"super ?(?:nintendo|nes|famicom)|snes", _fixed("super nintendo")),
    _rule(r"(?:sega )?mega ?drive", _fixed("sega mega drive")),
    _rule(r"(?:sega )?dreamcast", _fixed("sega dreamcast")),
    _rule(r"(?:nintendo )?wii(?! ?u(?![a-z]))", _fixed("nintendo wii")),
    _rule(r"(?:(meta|oculus) )?quest(?: ?(2|3 ?s|3|pro))?", _quest),
    _rule(r"xbox ?(series [xs]|one(?: [xs])?|360)", _xbox),
    _rule(r"switch", _switch),
    _rule(r"rog ally(?: (x))?", _fixed("rog ally {1}")),
    _rule(r"legion go(?: (s))?", _fixed("legion go {1}")),
    _rule(r"ps portal|playstation portal", _fixed("ps portal")),
    _rule(r"wii ?u", _fixed("wii u")),
    # --- cartes graphiques
    _rule(r"(rtx|gtx) ?(\d{3,4})( ?(?:ti super|ti|super))?", _gpu),
    _rule(r"(rx) ?(4[678]0|5[5-9]0|5[567]00|6[4-9][05]0|7[6-9][05]0|90[67]0)( ?(?:xtx|xt|gre))?", _gpu),
    # --- téléphones Android
    # « Samsung S23 » sans « galaxy », mais pas « SSD Samsung M2 »
    _rule(r"(?:galaxy|samsung(?= (?:s ?(?:[6-9]|[12]\d)|a ?[0-7]\ds?|note|z flip|z fold|tab)(?![a-z]))) "
          r"((?:s|a|m|note|tab s|tab a|z flip|z fold) ?\d{1,3}s?)((?: ?(?:ultra|plus|\+|fe|lite|[45]g)){0,3})",
          _galaxy),
    _rule(r"pixel (\d{1,2}a?)((?: (?:pro|xl|fold)){0,2})", _fixed("google pixel {1} {2}")),
    _rule(r"redmi (note \d{1,2}[a-z]?|\d{1,2}[a-z]?)((?: (?:pro|plus)){0,2})", _fixed("redmi {1} {2}")),
    _rule(r"oneplus (\d{1,2}[rt]?|nord(?: ?\d| ce ?\d?)?)( pro)?", _fixed("oneplus {1} {2}")),
    # --- audio
    _rule(r"(w[hf]) ?1000 ?xm ?(\d)", _fixed("sony {1}-1000xm{2}")),
    _rule(r"(?:quiet ?comfort|qc) ?(\d{2}|ultra)", _fixed("bose quietcomfort {1}")),
    _rule(r"bose (?:\w+ ){0,4}?(?:nc ?)?([5-9]00)", _bose_number),
    _rule(r"(acton|stanmore|woburn|emberton|kilburn|tufton|willen|middleton|major|minor|motif|monitor)"
          r"(?: (?:bluetooth |bt )?(\d|ii|iii|iv|v))?", _marshall),
    _rule(r"soundlink (mini|revolve|flex|micro|max|color)(?: ?(\+|plus|2|ii))?", _fixed("bose soundlink {1} {2}")),
    _rule(r"soundtouch (\d{2,3})", _fixed("bose soundtouch {1}")),
    _rule(r"sonos (era ?\d{3}|play ?\d|one|five|beam|arc|ray|roam|move|sub mini|sub|playbar|playbase|amp|connect)",
          _sonos),
    _rule(r"jbl (charge|flip|boombox|xtreme|clip|go|pulse|partybox) ?(\d{1,3})", _fixed("jbl {1} {2}")),
    # --- maison
    _rule(r"dyson (?:\w+ ){0,3}?(v ?\d{1,2}|dc ?\d{2}|airwrap|supersonic|airstrait|corrale|360 \w+|[aht]p?m?\d{2})",
          lambda m, text: "dyson " + re.sub(r"^(v|dc) ", r"\1", m.group(1))),
    _rule(r"dyson (?:\w+ ){0,3}?(sv\d\d)", _dyson_number),
    _rule(r"roborock (s\d{1,2}|q\d{1,2}|e\d|qrevo)(?: (maxv ultra|pro ultra|maxv|max|pure|pro|plus|\+))?",
          _fixed("roborock {1} {2}")),
    _rule(r"roomba (\d{3}|[ijse]\d)(\+)?", _fixed("roomba {1} {2}")),
    _rule(r"(?:thermomix|vorwerk) (?:\w+ ){0,3}?tm ?(\d{1,2})|tm ?(5|6|7|21|31) (?:thermomix|vorwerk)",
          _fixed("thermomix tm{1}{2}")),
    _rule(r"xiaomi|m365|ninebot|segway", _scooter),
    _rule(r"(ds|rs) ?(\d{3,4})( ?(?:plus|\+|j|play|slim|se))?", _nas),
    # --- outils sans fil : « Makita visseuse DHP484 » et « Makita DHP484RTJ » = même machine
    _rule(r"(makita|dewalt|hikoki|metabo|ryobi) (?:[\w+]+ ){0,4}?([a-z]{2,4}\d{3}|d(?!es )[a-z]{2} \d{3})[a-z0-9]*",
          _tool),
    _rule(r"milwaukee (?:\w+ ){0,3}?(m1[28]) ?(?:fuel )?([a-z]{2,6}\d{0,2})", _milwaukee),
    # --- photo, drones, imprimantes 3D, cartes
    _rule(r"go ?pro (?:hero ?)?(\d{1,2}|max)", _fixed("gopro hero {1}")),
    _rule(r"dji ((?:mavic |osmo )?(?:mini|air|pro|pocket|action|avata|fpv|mavic|neo))(?: (\d)s?)?( pro| se)?",
          _fixed("dji {1} {2} {3}")),
    _rule(r"canon (?:eos )?(\d{1,4}d|r\d{0,2}|m\d{1,3})(?: mark (ii|iii|iv|\d))?", _fixed("canon {1} {2}")),
    _rule(r"nikon (d\d{2,4}|z ?\d{1,2})( ii)?", _fixed("nikon {1} {2}")),
    _rule(r"sony (?:alpha )?a?(7[rsc]?|6\d00)"
          r"(?: ?(?:mark )?(ii|iii|iv|v|[2-5](?! (?:objectif|batterie|optique))))?(?= |$)", _fixed("sony a{1} {2}")),
    _rule(r"ender ?(\d)((?: (?:v\d|s1|pro|max|neo|se|ke|plus)){0,3})", _fixed("ender {1} {2}")),
    _rule(r"bambu ?lab (a1 mini|a1|p1s|p1p|x1c?|h2d)", _fixed("bambu lab {1}")),
    _rule(r"raspberry(?: pi)? ?(\d ?b?\+?|zero ?2?|400|500)", _raspberry),
    _rule(r"garmin (fenix|forerunner|venu|epix|instinct|vivoactive|edge) (\d{1,4}[a-z]?)( pro| plus| solar)?",
          _fixed("garmin {1} {2} {3}")),
]


# Où commence un nom que l'une des règles connaît : une seule lecture du titre, au lieu d'une par règle. Le début de
# mot, commun à toutes, n'est vérifié qu'une fois : cinq fois plus rapide.
_NAMES = "|".join(re.sub(r"\?P<\w+>", "?:", pattern.pattern[len(_BEFORE):-len(_AFTER)]) for pattern, _ in RULES)
_ANY_MODEL = re.compile(f"{_BEFORE}(?=(?:{_NAMES}){_AFTER})")
_PUNCTUATION = re.compile(r"[^a-z0-9+.]+|\.(?!\d)")


def bare(text: str) -> str:
    """Ponctuation retirée d'un texte déjà passé par `tidy` : « play:1 » → « play 1 », « 840-g5 » → « 840 g5 »."""
    return " ".join(_PUNCTUATION.sub(" ", text.replace("€", " euros ")).split())


@lru_cache(maxsize=4096)
def flat(title: str) -> str:
    """Titre normalisé, noms remis au propre, ponctuation retirée."""
    return bare(tidy(title))


def models_in(text: str) -> Iterator[tuple[int, str]]:
    """(position, clé) de chaque modèle cité dans un texte déjà remis au propre par `flat`, dans l'ordre."""
    end = 0
    for start in (m.start() for m in _ANY_MODEL.finditer(text)):
        for pattern, key in RULES if start >= end else ():  # « nintendo new 3ds » : pas aussi « 3ds »
            if (m := pattern.match(text, start)) and (name := key(m, text)):
                yield start, name
                end = m.end()
                break


@lru_cache(maxsize=16384)  # le même titre est demandé par le filtre, la cote, le repère et le classement
def known_model(title: str) -> str | None:
    """Clé du premier modèle connu cité dans le titre, sinon None."""
    return next((name for _, name in models_in(flat(title))), None)


@lru_cache(maxsize=1024)
def _query(query: str) -> list[tuple[list[str], str | None]]:
    return [(query_words(variant), known_model(variant)) for variant in query_variants(query)]


def search_targets(query: str, title: str, model: str | None = None) -> bool:
    """Cette recherche vise-t-elle ce titre ? Tous ses mots, ou le même modèle écrit autrement : « sony wh-1000xm4 » et
    « Casque Sony WH1000XM4 », « optiplex micro » et « Dell OptiPlex 7060 MFF ». `model` : celui que dit la description
    d'un titre vague ; « macbook air 2020 » et « macbook air m1 » visent tous deux « MacBook Air 2020 », puce M1."""
    found = [name for name in dict.fromkeys((known_model(title), model)) if name]
    text = " ".join((title, *found))
    return any(any(same_model(wanted, name) for name in found) if wanted and found else matches_all(text, words)
               for words, wanted in _query(query))


_IN_LETTERS = {"deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "dix": 10}
_NUMBER = rf"(\d{{1,2}}|{'|'.join(_IN_LETTERS)})"
# « Lot de 3 ThinkPad », « 2x ThinkPad », « 2 écrans Dell » (au pluriel : « 5 Galaxy » ne veut rien dire), « … x2 »
_LOT_RE = re.compile(
    rf"\blot (?:de |d')?{_NUMBER}\b(?! ?(?:go|gb|to|cm|mm|pouces|w|v|ah)\b)|^(\d{{1,2}}) ?x (?=[a-z])|"
    rf"^{_NUMBER} (?=(?:ecrans|moniteurs|televiseurs|televisions|teles|ordinateurs|pcs|(?:mini )?pc (?:portable|fixe)s|"
    r"laptops|consoles|telephones|smartphones|tablettes|iphones?|ipads?|macbooks?|thinkpads?|aspirateurs|enceintes)\b)|"
    r"\bx ?(\d{1,2})$")


@lru_cache(maxsize=16384)
def quantity(title: str) -> int | None:
    """Nombre d'appareils vendus ensemble : 3 pour « Lot de 3 ThinkPad T480 », 1 par défaut ; None pour un lot
    dont le nombre n'est pas dit (sa cote ne peut pas être calculée)."""
    text = re.split(r" \+ | avec | et ", flat(title))[0]  # « PS5 + lot de 5 jeux » : une seule console
    m = _LOT_RE.search(text)
    if m:
        number = next(g for g in m.groups() if g)
        return _IN_LETTERS.get(number) or max(1, int(number))
    return None if re.search(r"^lot\b|\blot (?:de |d'|pc|ordinateurs?)", text) else 1
