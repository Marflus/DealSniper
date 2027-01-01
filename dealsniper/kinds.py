"""Objets qui se jugent sur leurs caractéristiques : télés, écrans, PC de jeu, PC portables courants, mini PC.

Ils existent en des milliers de références, vues une fois chacune : aucune n'aura jamais sa cote. Mais deux télés 4K de
55 pouces du même âge, ou deux portables à RTX 3060, se vendent à peu près au même prix, quelle que soit la marque.

`kind_of` donne le genre d'une annonce (« tv 55 4k »), quand aucun modèle du catalogue n'est reconnu. Les annonces d'un
même genre se comparent entre elles (market.py) ; tant qu'il y en a trop peu, `usual_price` donne leur prix courant.
L'âge d'une télé, lu dans sa référence (« UE55TU7025 » : 2020), ajuste ce prix (`tv_age_bonus`) ; pour un PC, c'est sa
mémoire et son disque (parts.py).
"""

from __future__ import annotations

import re
from functools import lru_cache

from .catalog import GAMING_LAPTOPS, GAMING_TOWERS, bare
from .described import READ, about_it, model_of
from .prospect import curve
from .utils.products import accessory_kind
from .utils.text import tidy

Range = tuple[int, int]

# ---------- Prix courants ----------

# Relevé du 1er janvier 2027, pages « d'occasion » de leboncoin : appareil en état de marche vendu par un particulier.
# Le haut = ce qui est demandé en bon état ; le bas = un quart de moins. À revoir de temps en temps.

# Télé : pouces → Full HD (ou moins), 4K, QLED, OLED. Modèle de 2020, sauf les Full HD : de 2015.
TVS: dict[int, tuple[Range | None, ...]] = {
    24: ((35, 55), None, None, None),
    32: ((45, 75), None, None, None),                               # 30-80 €, récentes et connectées 90-125 €
    40: ((65, 95), (105, 145), None, None),                         # 55-130 €
    43: ((85, 120), (130, 180), (185, 250), None),                  # 120-250 € en 4K, QE43Q60B 250 €
    48: ((90, 125), (140, 195), (200, 270), (390, 520)),            # LG C1 425-500 €, C2 600-750 €, A1 330-375 €
    50: ((95, 135), (165, 230), (210, 290), None),                  # 150-350 € ; QE50Q60A 245 €, TCL QLED 180-200 €
    55: ((120, 170), (195, 270), (290, 410), (430, 580)),           # 4K 200-350 € ; Q70B 450 € ; C1 400-750 €
    58: ((125, 180), (215, 300), (320, 440), None),
    65: ((150, 220), (280, 390), (400, 540), (560, 780)),           # 4K 200-450 € ; Q60 410-600 € ; C8, C1 550-850 €
    70: (None, (320, 430), (450, 610), None),
    75: (None, (380, 500), (520, 700), (800, 1150)),                # 350-700 € ; OLED 77 : 800-1 500 €
    85: (None, (520, 720), (700, 950), None),
}
TECHS = ("hd", "4k", "qled", "oled")
# Valeur selon l'année, reliée par des droites. La même 55 pouces 4K d'entrée de gamme : 2016 110 €, 2018 190-280 €,
# 2020 200-270 €, 2021 255-330 €, 2023 300-350 € ; un plasma de 50 pouces : 65-120 €.
TV_AGE = ((2010, 0.33), (2015, 0.60), (2020, 1.00), (2025, 1.50))

# Écran d'ordinateur : pouces → Full HD, QHD, 4K ; d'au moins 120 Hz : un tiers de plus.
SCREENS: dict[int, tuple[Range | None, ...]] = {
    22: ((20, 32), None, None),
    24: ((40, 65), (70, 100), None),                                # 30-90 €, 165 Hz 80-120 €
    27: ((60, 90), (85, 120), (100, 150)),                          # 50-120 € ; QHD 144 Hz 100-200 € ; 4K 65-300 €
    32: ((75, 110), (105, 150), (150, 220)),                        # QHD 165 Hz 180 € ; 4K 130-280 €
    34: ((110, 150), (130, 180), None),                             # ultra-larges : 100-300 €, souvent 150-200 €
}
DEFINITIONS = ("", "qhd", "4k")
FAST = 1.35

# PC de jeu : carte graphique → portable, tour complète (16 Go, SSD de 512 Go). Sans relevé, une tour vaut à peu près
# 140 € + 1,6 fois sa carte vendue seule (vérifié sur les six cartes relevées).
GAMING: dict[str, tuple[Range | None, Range | None]] = {
    "gtx 950": ((115, 165), None),              # portables 110-170 €
    "gtx 960": ((130, 190), (170, 240)),        # portables 115-190 €
    "gtx 970": ((180, 250), (190, 270)),        # tours 130-420 €, souvent 250-320 €
    "gtx 1050": ((185, 265), (150, 210)),       # portables 199-400 €
    "gtx 1060": ((230, 330), (210, 300)),       # portables 190-550 €, tours 180-450 €
    "gtx 1070": ((280, 390), (260, 360)),       # tours 350-400 €
    "gtx 1080": ((330, 450), (290, 400)),
    "gtx 1650": ((280, 390), (240, 340)),       # portables 250-450 €, tours 250-450 €
    "gtx 1660": ((310, 430), (320, 440)),       # portables 300-500 €, tours 350-550 €
    "rtx 2060": ((370, 490), (360, 480)),       # portables 400-550 €, tours 400-500 €
    "rtx 2070": ((430, 570), (410, 550)),
    "rtx 2080": ((480, 640), (450, 610)),
    "rtx 3050": ((380, 500), (360, 480)),       # portables 425-550 €
    "rtx 3060": ((480, 640), (470, 620)),       # portables 560-900 €, tours 480-650 €
    "rtx 3070": ((540, 710), (600, 800)),       # portables 600-750 €, tours 550-1 100 €
    "rtx 3080": ((700, 920), (700, 930)),
    "rtx 4050": ((540, 710), None),             # portables 650-790 €
    "rtx 4060": ((630, 840), (640, 850)),       # portables 670-900 €, tours 650-1 000 €
    "rtx 4070": ((800, 1060), (850, 1150)),     # portables 850-1 250 €, tours 900-1 600 €
    "rtx 5060": ((880, 1150), (850, 1100)),     # portables 950-1 400 €
    "rx 580": (None, (240, 340)),               # tours 250-450 €
    "rx 5700": (None, (330, 440)),
    "rx 6600": (None, (440, 580)),              # tours 450-650 €
    "rx 6700": (None, (560, 750)),
}

# Autres PC : processeur et sa génération → portable, mini PC, tour de bureau (8 Go, SSD de 256 Go ; les autres
# configurations : `base_config`). i3 et Ryzen 3 : un cinquième de moins ; i7 et Ryzen 7 : 15 % de plus.
PROCESSORS: dict[str, tuple[Range | None, ...]] = {
    "i5 1": ((35, 55), None, None),
    "i5 2": ((45, 70), None, (25, 40)),
    "i5 3": ((50, 80), (45, 70), (32, 50)),
    "i5 4": ((60, 95), (60, 95), (45, 70)),                         # portables 80-160 €
    "i5 5": ((75, 115), (75, 110), None),                           # NUC 105 €
    "i5 6": ((85, 120), (75, 110), (60, 90)),                       # portables 75-200 €
    "i5 7": ((95, 135), (90, 130), (70, 105)),                      # NUC 200 €
    "i5 8": ((140, 190), (130, 180), (110, 155)),                   # portables 120-280 € ; mini 160-200 €
    "i5 9": ((150, 205), (150, 205), (125, 170)),                   # mini 150 €, 190-220 € avec 16 Go
    "i5 10": ((165, 225), (170, 230), (150, 205)),                  # 150-300 €, mini 185-250 €, tours 160-220 €
    "i5 11": ((200, 270), (200, 270), (180, 245)),                  # portables 190-350 €
    "i5 12": ((250, 340), (250, 340), (220, 300)),                  # portables 250-450 €
    "i5 13": ((290, 390), (290, 390), (260, 350)),                  # portables 300-370 €
    "ryzen 5 2": ((120, 165), (95, 130), None),
    "ryzen 5 3": ((140, 190), (105, 145), None),                    # portables 150-260 €
    "ryzen 5 4": ((165, 225), (135, 180), None),
    "ryzen 5 5": ((185, 250), (155, 205), None),                    # portables 150-350 € ; Beelink SER5 170-290 €
    "ryzen 5 6": ((240, 325), (180, 245), None),
    "ryzen 5 7": ((250, 340), (180, 245), None),                    # Minisforum UM773 265 €
    "ultra 5": ((490, 650), None, None),                            # portables 500-700 €
    "ultra 7": ((555, 740), None, None),                            # portables 450-1 050 €
    "n100": ((110, 150), (130, 180), None),                         # mini 150-200 €
    "celeron": ((55, 85), (50, 75), None),                          # portables 65-120 €
    "amd a": ((45, 75), None, None),
}
_TIERS = {"3": 0.80, "7": 1.15}
_PLACES = ("portable", "mini", "fixe")


def _split(key: str) -> tuple[str, list[str]]:
    """« ~tv 55 4k » → (« tv », [« 55 », « 4k »])."""
    kind, *words = key.lstrip("~").split() or [""]
    return kind, words


def usual_price(key: str) -> Range | None:
    """Prix courant d'occasion (bas, haut), en état de marche, d'un genre donné par `kind_of`."""
    kind, words = _split(key)
    try:
        if kind == "tv":
            prices = TVS[int(words[0])]
            hd, uhd = prices[:2]
            if len(words) > 1:
                return prices[TECHS.index(words[1])]
            if hd and uhd:  # technologie non dite : une Full HD une fois sur trois
                return round((hd[0] + 2 * uhd[0]) / 3), round((hd[1] + 2 * uhd[1]) / 3)
            return hd or uhd
        if kind == "ecran":
            price = SCREENS[int(words[0])][DEFINITIONS.index(next((w for w in words if w in DEFINITIONS), ""))]
            return _times(price, FAST) if price and words[-1] == "rapide" and words[0] != "34" else price
        if kind == "pc":
            place, what = _PLACES.index(words[0]), " ".join(words[1:])
            if what in GAMING:
                return GAMING[what][place == 2]
            tier = re.fullmatch(r"(i|ryzen )([37])( \d+)", what)
            price = PROCESSORS[f"{tier[1]}5{tier[3]}" if tier else what][place]
            return _times(price, _TIERS[tier[2]]) if price and tier else price
    except (IndexError, KeyError, ValueError):
        pass
    return None  # « kindle paperwhite » : une recherche, pas un genre


def _times(price: Range, factor: float) -> Range:
    return round(price[0] * factor), round(price[1] * factor)


_LABELS = {"hd": "Full HD", "4k": "4K", "qled": "QLED", "oled": "OLED", "qhd": "QHD", "rapide": "120 Hz",
           "n100": "Intel N100", "celeron": "Celeron", "amd a": "AMD série A", "ultra 5": "Core Ultra 5",
           "ultra 7": "Core Ultra 7"}


@lru_cache(maxsize=512)
def label_of(key: str) -> str:
    """« tv 55 4k » → « télé 4K de 55 pouces » ; "" si ce n'est pas un genre."""
    if not usual_price(key):
        return ""
    kind, (first, *rest) = _split(key)
    if kind != "pc":
        return " ".join(("télé" if kind == "tv" else "écran", *(_LABELS[word] for word in rest), f"de {first} pouces"))
    what = " ".join(rest)
    if what in GAMING:
        what = what.upper()
    elif what in _LABELS:
        what = _LABELS[what]
    elif rest[0] == "ryzen":
        what = f"Ryzen {rest[1]} {rest[2]}000"
    else:
        what = f"{rest[0]} de {rest[1]}{'re' if rest[1] == '1' else 'e'} génération"
    return f"{'mini PC' if first == 'mini' else f'PC {first}'} {what}"


def base_config(key: str) -> tuple[int, int] | None:
    """(mémoire, disque) en Go du PC dont `usual_price` donne le prix ; None si ce n'est pas un genre de PC."""
    kind, words = _split(key)
    if kind != "pc" or not usual_price(key):
        return None
    what = " ".join(words[1:])
    return (16, 512) if what in GAMING or words[1] in ("ultra", "n100") else \
        (4, 128) if what in ("celeron", "amd a") else (8, 256)


def card_of(key: str) -> str | None:
    """« pc fixe rtx 3060 » → « rtx 3060 » : la carte d'une tour se démonte, et se revend seule."""
    card = key.lstrip("~").removeprefix("pc fixe ")
    return card if card in GAMING else None


# ---------- Lecture du texte ----------

def _words(*choices: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{'|'.join(choices)})\b")


_INCH = re.compile(r"(?<![\d.,])(\d{2})(?:[.,]\d{1,2})? ?(?:\"|'{1,2}|[”“″′]{1,2})")  # 55", 55'', 15,6”
_BUNDLE = re.compile(r" (?:\+|avec|et) ")


def _flat(text: str) -> str:
    """Texte remis au propre, sans ponctuation ; « 55" » y devient « 55 pouces »."""
    return bare(_INCH.sub(r"\1 pouces ", tidy(text)))


# « 55 pouces », « 15.6 p » ; « 138 cm », « 1m40 », mais pas « meuble 120 x 40 cm » ni « largeur 123 cm ».
_SIZE = re.compile(
    r"\b(?P<inches>\d{2})(?:[., ]\d{1,2})? ?(?:pouces?|inch(?:es)?|po|p)\b|"
    r"(?<!x )(?<!largeur )(?<!largeur de )(?<!longueur )(?<!longueur de )(?<!hauteur )(?<!hauteur de )(?<!profondeur )"
    r"(?<!dimensions )\b(?P<cm>\d{2,3})(?:\.\d)? ?cm\b(?! (?:x|sur|par|de (?:large|haut|long|profond)))|"
    r"\b(?P<m>[12])(?: ?m ?|[ .](?=\d\d ?m\b))(?P<more>\d{2})\b")


def _inches(text: str) -> list[int]:
    """Tailles dites en pouces, en cm ou en mètres, dans l'ordre."""
    return [int(m["inches"]) if m["inches"] else round(int(m["cm"] or m["m"] + m["more"]) / 2.54)
            for m in _SIZE.finditer(text)]


def _nearest(size: int, sizes: dict[int, tuple[Range | None, ...]], width: int) -> int | None:
    """Taille de la table la plus proche ; None si elle en est trop loin."""
    best = min(sizes, key=lambda known: abs(known - size))
    return best if abs(best - size) <= width else None


# ---------- Télés ----------

_TV = re.compile(r"\b(?:smart ?)?(?:tv|teles?|televiseurs?|televisions?)\b")
# « Samsung 55 pouces », « LG OLED 65 », sans le mot télé : rien d'autre ne se mesure ainsi.
_LARGE = r"\b(?:4[0-9]|5[0-8]|6[05]|7[057]|8[2356])\b"
_LARGE_INCHES, _LARGE_SIZE = re.compile(_LARGE + " pouces?"), re.compile(_LARGE)
_TV_BRAND = _words("samsung", "lg", "sony", "philips", "panasonic", "tcl", "hisense", "toshiba", "thomson", "grundig",
                   "sharp", "haier", "xiaomi", "continental edison")
# Ce que ces mots, avant « + » ou « avec », désignent d'autre qu'une télé.
_NOT_A_TV = _words(
    "apple tv", r"(?:box|boitier|cle|stick|lecteur|decodeur|antenne|cable|adaptateur) (?:\w+ ){0,2}tv",
    "tv (?:box|stick)", "fire tv", "chromecast", "android box", "barres? de son", "soundbar", "home ?cinema",
    "playstation", "ps[2-5]", "xbox", "switch", "consoles?",
    "meubles?", "bancs?", "tables?", "commodes?", "buffets?", "etageres?", "rangements?",
    "colonnes?", r"biblio\w*", "fauteuils?", "canapes?", "lits?", "armoires?", "camping", "voiture", "autoradio",
    "cathodique", "crt", "trinitron", "tube", "projecteurs?", "videoprojecteurs?", "retroprojecteurs?", "8k", "miroir",
    "cadre", "jeux?", "dvd", "magnetoscope", "interphone", "camera", "surveillance", "abonnement", "parabole",
    "demodulateur", "moniteurs?", "monitors?", "ecrans? (?:pc|gamer)", "odyssey", "ultragear")
_BARE_SIZE = re.compile(r"\b(24|28|32|39|4[0236789]|5[0158]|60|65|7[057]|8[2356])\b"
                        r"(?! ?(?:euros?|hz|w|watts?|go|gb|ans?|mois|ports?|%))")
_OLED = re.compile(r"\b(?:qd ?)?oled(?:\d\w*)?\b")
_QLED = re.compile(r"\b(?:neo ?)?qled\w*|\bqned\w*|\bmini ?led\b|\bthe frame\b")
_UHD = re.compile(r"\b(?:4k|uhd|ultra ?hd|2160p?|crystal|nano ?cell)\b")
_HD = re.compile(r"\b(?:full ?hd|fhd|1080p?|hd ready|hd ?tv|720p?|lcd|plasma)\b")
_PLASMA = re.compile(r"\bplasma\b")
_YEAR = re.compile(r"(?<!jusqu en )(?<!jusqu a )(?<!jusque )(?<!garantie )(?<!fin )\b(20[012]\d)\b")

# Références → (taille, technologie, année). Le groupe `y` est la lettre ou le chiffre de l'année chez cette marque.
_SAMSUNG = dict(zip("cdefhjkmnrtab", range(2010, 2023), strict=True))  # Full HD
_SAMSUNG_4K = {**_SAMSUNG, "c": 2023, "d": 2024, "": 2025}
_SAMSUNG_Q = {"r": 2019, "t": 2020, "a": 2021, "b": 2022, "c": 2023, "d": 2024, "f": 2025}
_SAMSUNG_Q1 = {"fn": 2018, "cn": 2018, "dn": 2018, "": 2017, **{f"f{digit}": 2025 for digit in range(10)}}  # Q7FN, Q7F
_LG_4K = dict(zip("bfhjkmnpqrta", range(2014, 2026), strict=True))
_LG_HD = {"d": 2010, "e": 2010, "v": 2011, "w": 2011, "s": 2012, "a": 2013, "n": 2013, "b": 2014, "f": 2015, "h": 2016,
          "j": 2017, "k": 2018, "m": 2019}
_LG_OLED = {"6": 2016, "7": 2017, "8": 2018, "9": 2019, "x": 2020, "1": 2021, "2": 2022, "3": 2023, "4": 2024,
            "5": 2025}
_PHILIPS = {str(digit): 2015 + digit for digit in range(10)}
_PHILIPS_OLD = {"3": 2010, "4": 2010, "5": 2010, "6": 2011, "7": 2012, "8": 2013, "9": 2014}
_SONY = {"a": 2013, "b": 2014, "c": 2015, "d": 2016, "e": 2017, "f": 2018, "g": 2019, "h": 2020, "j": 2021, "k": 2022,
         "l": 2023}
_TCL = {"1": 2020, "2": 2021, "3": 2022, "4": 2023, "5": 2024, "6": 2024, "7": 2025}
_HISENSE = {"f": 2020, "qf": 2020, "g": 2021, "gq": 2021, "bg": 2022, "h": 2022, "k": 2023, "n": 2024, "q": 2025}
_PANASONIC = {"a": 2014, "c": 2015, "d": 2016, "e": 2017, "f": 2018, "g": 2019, "h": 2020, "j": 2021, "l": 2022,
              "m": 2023}
_REFERENCES: tuple[tuple[re.Pattern[str], str, dict[str, int]], ...] = tuple(
    (re.compile(rf"\b{pattern}"), tech, years) for pattern, tech, years in (
        # Samsung : UE55TU7025, UE40J5000, AU9000, PS50C450 ; QE55S90C ; QE55Q7FN, QE55Q60R, Q80A, QN85B, LS03B
        (r"(?:ue|gu|un)(?P<size>\d{2})(?P<y>[hjkmnrtabcd]?)(?:u|s(?=\d{4}))\d{4}", "4k", _SAMSUNG_4K),
        (r"(?P<y>[hjkmnrtabcd])u ?\d{4}[a-z]*\b", "4k", _SAMSUNG_4K),
        (r"(?:ue|un)(?P<size>\d{2})(?P<y>[cdefhjkmnrtab])s?\d{4}", "hd", _SAMSUNG),
        (r"ps(?P<size>\d{2})[a-f]\d{3}", "hd", {"": 2010}),
        (r"(?:qe|tq|gq)(?P<size>\d{2})s\d{2}(?P<y>[bcdf])", "oled", _SAMSUNG_Q),
        (r"(?:qe|tq|gq)(?P<size>\d{2})q\d(?P<y>[fcd]n|f\d|)(?!\d)", "qled", _SAMSUNG_Q1),
        (r"(?:qe|tq|gq)(?P<size>\d{2})(?:qn?|ls)\d{2,3}(?P<y>[rtabcdf]?)", "qled", _SAMSUNG_Q),
        (r"s[89]\d(?P<y>[bcdf])\b", "oled", _SAMSUNG_Q),
        (r"qn?\d{2}(?P<y>[rtabcd])\b", "qled", _SAMSUNG_Q),
        # LG : OLED55C1, 65CX6LA, 55EG910 ; 55UK6200, 55SK8500, 55NANO816PA ; 55QNED816RE ; 47LM640S (2012), 43LK5900
        (r"oled ?(?P<size>\d{2}) ?[abcegwz](?P<y>[1-9x])", "oled", _LG_OLED),
        (r"(?P<size>42|48|55|65|77|83|88)[abcegwz](?P<y>[1-9x])(?:\d?l[abc]|[vk]|p[lu]a)?\b", "oled", _LG_OLED),
        (r"(?P<size>\d{2})e[cfg]\d{3}", "oled", {"": 2015}),
        (r"(?P<size>[4-8]\d)[us](?P<y>[bfhjkmnpqrta])\d{2,4}", "4k", _LG_4K),
        (r"(?P<size>[4-8]\d)nano\d{2,3}(?P<y>[npqrt]?)", "4k", _LG_4K),
        (r"(?P<size>\d{2})qned\d{2,3}(?P<y>[pqrt]?)", "qled", _LG_4K),
        (r"(?P<size>37|42|47|55|6[05])lm\d{3,4}", "hd", {"": 2012}),
        (r"(?P<size>\d{2})l(?P<y>[devwsanbfhjkm])\d{3,4}", "hd", _LG_HD),
        # Philips : 55PUS7504 ; 42PFL5405H, 43PFS5525 ; 55PML9507 ; 55OLED806
        (r"(?P<size>\d{2})pu[shk]\d{2,3}(?P<y>\d)\b", "4k", _PHILIPS),
        (r"(?P<size>\d{2})pfl\d{2,3}(?P<y>[3-9])[a-z]?\b", "hd", _PHILIPS_OLD),
        (r"(?P<size>\d{2})p[fh][sthk]\d{2,3}(?P<y>\d)[a-z]?\b", "hd", {**_PHILIPS, "9": 2014}),
        (r"(?P<size>\d{2})pml\d{2,3}(?P<y>\d)\b", "qled", _PHILIPS),
        (r"(?P<size>\d{2}) ?(?:oled|pos)\d{2,3}(?P<y>\d)\b", "oled", {**_PHILIPS, "0": 2025}),
        # Sony : XR-55A80J, KE-55AG8 ; KD-55XH9005, KD-55X8505B, XR-55X90J ; KDL-40W605B, KDL-40WE660
        (r"(?:kd|xr|ke|k) ?(?P<size>\d{2})a\d{1,2}(?P<y>[jkl]?)", "oled", _SONY),
        (r"(?:kd|xr|ke|k) ?(?P<size>\d{2})a(?P<y>[fgh])\d", "oled", _SONY),
        (r"(?:kd|xr|ke|k) ?(?P<size>\d{2})x(?P<y>[defgh])\d{4}", "4k", _SONY),
        (r"(?:kd|xr|ke|k) ?(?P<size>\d{2})x\d{2,4}(?P<y>[abcjkl]?)", "4k", _SONY),
        (r"kdl ?(?P<size>\d{2})[a-z]{1,2}\d{3}(?P<y>[abc])\b", "hd", _SONY),
        (r"kdl ?(?P<size>\d{2})(?:w(?P<y>[de])|[a-z]{1,2})\d{3}", "hd", {**_SONY, "": 2011}),
        # TCL : 55C725, 55P615 ; Hisense : 55A6BG, 55U7QF, H50B7100 ; Thomson : 55UG6300
        (r"(?P<size>\d{2})c[678](?P<y>\d)\d\b", "qled", _TCL),
        (r"(?P<size>\d{2})p[67](?P<y>\d)\d\b", "4k", _TCL),
        (r"(?P<size>[4-8]\d)a[4-8](?P<y>bg|gq?|[fhknq])\w{0,2}\b", "4k", _HISENSE),
        (r"(?P<size>[4-8]\d)[ue][678](?P<y>qf|gq?|[hknq])\w{0,2}\b", "qled", _HISENSE),
        (r"h(?P<size>[4-8]\d)(?P<y>[abmn])e?\d{4}", "4k", {"m": 2016, "n": 2017, "a": 2018, "b": 2019}),
        (r"(?P<size>[4-8]\d)u[deg]\d{4}", "4k", {}),
        # Panasonic : TX-55GZ950, TX-55GX700, TX-49FS500, TX-L42E5, TX-P50ST50
        (r"tx ?(?P<size>\d{2})(?P<y>[a-m])z\w?\d{3}", "oled", _PANASONIC),
        (r"tx ?(?P<size>\d{2})(?P<y>[a-m])x\w?\d{3}", "4k", _PANASONIC),
        (r"tx ?(?P<size>\d{2})(?P<y>[a-m])s\w?\d{3}", "hd", _PANASONIC),
        (r"tx ?[lp](?P<size>\d{2})[a-z]{1,3}\d{1,2}", "hd", {"": 2011}),
    ))
_LG_SERIES = re.compile(r"\b[abceg]([1-9x])\b")  # « LG C1 55 pouces »


def _reference(text: str) -> tuple[int | None, str, int | None]:
    """(taille, technologie, année) dites par une référence de téléviseur ; (None, "", None) s'il n'y en a pas."""
    for pattern, tech, years in _REFERENCES:
        if m := pattern.search(text):
            found = m.groupdict()
            return int(found["size"]) if found.get("size") else None, tech, years.get(found.get("y") or "")
    if re.search(r"\blg\b", text) and (m := _LG_SERIES.search(text)):
        return None, "oled", _LG_OLED[m[1]]
    return None, "", None


def _tech(text: str) -> str:
    return next((tech for tech, words in (("oled", _OLED), ("qled", _QLED), ("4k", _UHD), ("hd", _HD))
                 if words.search(text)), "")


def _tv(title: str, more: str) -> str | None:
    """« tv 55 4k » : taille et technologie lues dans le titre, sinon dans la description."""
    size, tech, _ = _reference(title)
    said, told = _tech(title), _inches(title)
    large = _TV_BRAND.search(title) and (_LARGE_SIZE if said in ("oled", "qled") else _LARGE_INCHES).search(title)
    if not (_TV.search(title) or size or large) or _NOT_A_TV.search(_BUNDLE.split(title)[0]):
        return None
    size2, tech2, _ = _reference(more)
    sizes = [*([size] if size else []), *told] or [int(n) for n in _BARE_SIZE.findall(title)] \
        or [*([size2] if size2 else []), *_inches(more)]
    bucket = _nearest(sizes[0], TVS, 3) if sizes and len(set(sizes)) < 3 else None
    if not bucket:
        return None
    tech = tech or said or tech2 or _tech(more)
    if tech == "oled" and bucket in (40, 43, 50):
        bucket = 48  # 42 pouces : vendue au prix de la 48
    while tech and TVS[bucket][TECHS.index(tech)] is None:  # « QLED 32 pouces » : trop rare, comme une ordinaire
        tech = {"oled": "qled", "qled": "4k", "4k": "hd" if TVS[bucket][0] else ""}.get(tech, "")
    return " ".join(("tv", str(bucket), *([tech] if tech else [])))


@lru_cache(maxsize=8192)  # relu à chaque affichage de la liste
def tv_age_bonus(text: str, key: str) -> float:
    """Écart de prix dû à l'âge d'une télé, en part du prix courant de son genre : - 0,32 pour une 4K de 2016. 0 si rien
    ne dit son année, ou si ce n'est pas une télé."""
    kind, words = _split(key)
    if kind != "tv" or not usual_price(key):
        return 0.0
    text = _flat(text)
    year = _reference(text)[2]
    if year is None:
        told = [int(y) for y in _YEAR.findall(text)]
        year = 2010 if _PLASMA.search(text) else min(told) if told else None
    if year is None:
        return 0.0
    usual = 2015 if words[-1] == "hd" or (len(words) == 1 and int(words[0]) < 43) else 2020
    return round(curve(TV_AGE, year) / curve(TV_AGE, usual) - 1, 2)


# ---------- Écrans d'ordinateur ----------

_SCREEN = re.compile(r"^(?:(?!(?:pc|tour|ordinateur|ordi|unite|config\w*|setup|imac|mac|lot|portable)\b)\w+ ){0,5}?"
                     r"(?:ecrans?|moniteurs?|monitors?|odyssey|ultragear|g ?master|prolite|optix)\b")
_NOT_A_SCREEN = _words(
    "oled", "projection", "projecteur", "videoprojecteur", "portables?", "interactif", "publicitaire", "apple",
    "cinema", "thunderbolt", "studio display", "voiture", "autoradio", "moto", "velo", "gps", "camera", "surveillance",
    "interphone", "borne", "bras", "(?<!sans )support", "tout en un", "all in one", "raspberry", "arduino", "2 ecrans",
    "deux ecrans", "double ecran", "lot")
# Taille dans la référence : P2419H, GB2760QSU, E243i ; 24G2U, 27GL850, C27F390 ; T24i.
_SCREEN_REF = re.compile(r"\b[a-z]{1,4}(19|2[0-8]|3[1245])\d{1,2}[a-z]{0,5}\b|"
                         r"\b[csu]?(2[0-8]|3[1245])[a-z]{1,2}\d{1,3}\w*\b|\b[a-z]{1,2}(2[0-8]|3[1245])[a-z]{1,2}\b")
_DELL = re.compile(r"\b(?:[epsu]|se|aw)\d{4}([dq])")  # U2719D : QHD ; U2720Q : 4K
_SCREEN_SIZE = re.compile(r"\b(2[1-8]|3[1245])\b(?! ?(?:euros?|hz|ports?))")
_ULTRAWIDE = _words("ultra ?(?:wide|large)", "21 9", "3440", "uwqhd", "uw")
_QHD = _words("w?qhd", "1440p?", "2k", "2560")
_HERTZ = re.compile(r"\b(\d{2,3}) ?hz\b")
# « Lot de 5 écrans 22 pouces », « Écran Dell 24 pouces (lot de 2) »
_SEVERAL = re.compile(r"^(?:lot (?:de )?)?(?:\d|deux|trois|quatre|cinq|dix) (?:x )?|\blot de \d\b")


def _screen(title: str, more: str) -> str | None:
    """« ecran 27 qhd rapide »."""
    title = _SEVERAL.sub("", title)
    if not _SCREEN.search(title) or _NOT_A_SCREEN.search(_BUNDLE.split(title)[0]):
        return None
    sizes = _inches(title) or [int("".join(found)) for found in _SCREEN_REF.findall(title)] \
        or [int(n) for n in _SCREEN_SIZE.findall(title)] or _inches(more)
    if not sizes or not 19 <= sizes[0] <= 35:
        return None
    size, text = sizes[0], f"{title} {more}"
    wide = size >= 33 or (size >= 29 and bool(_ULTRAWIDE.search(text)))
    bucket = 34 if wide else _nearest(min(size, 32), SCREENS, 2)
    if not bucket:
        return None
    dell = m[1] if (m := _DELL.search(title)) else ""
    definition = "qhd" if _QHD.search(text) or dell == "d" or (wide and "1080" not in text) else \
        "4k" if _UHD.search(text) or dell == "q" else ""
    if SCREENS[bucket][DEFINITIONS.index(definition)] is None:
        definition = "qhd" if definition == "4k" and bucket != 22 else ""
    fast = max((int(hz) for hz in _HERTZ.findall(text)), default=0) >= 120
    return " ".join(word for word in ("ecran", str(bucket), definition, "rapide" if fast else "") if word)


# ---------- PC ----------

_BRANDS = "asus|acer|hp|dell|lenovo|msi|toshiba|medion|samsung|sony|fujitsu|packard bell|huawei|honor|lg"
_BRAND = _words(_BRANDS)
_PC = _words("pcs?", "ordinateurs?", "ordi")
_PORTABLE = _words("(?:pc|ordinateurs?|ordi|gamer|gaming|ultra|mini) portables?",
                   f"portables? (?:pc|gamer|gaming|{_BRANDS})",
                   "laptops?", "notebook", "ultrabook", "chromebook", "netbook")
_LINES = _words(  # gammes de portables, et parfois de tours : le processeur tranche
    GAMING_LAPTOPS, "omen", "legion", "nitro", "predator", "alienware",
    "thinkpad", "thinkbook", "ideapad", "latitude", "elitebook", "probook", "zbook", "vivobook", "zenbook",
    "expertbook", "aspire", "extensa", "travelmate", "swift [135x]", "spin [1-7]", "inspiron", "vostro", "pavilion",
    "envy", "matebook", "magicbook", "satellite", "tecra", "dynabook", "lifebook", "akoya", "vaio",
    "hp (?:1[1-7]s?|2[45]0|255|470|stream)", r"asus [adefgklmnprux]\d{3}\w{0,3}", r"lenovo [bgsvyl]\d{2,3}\w?",
    r"acer (?:e[1s]?\d|es\d|a[1357]1\d)")
_MINI = _words("mini ?pc", "pc mini", "mini (?:ordinateurs?|ordi|unite)", "micro ?pc", r"nuc\w*", "tiny", "usff",
               "beelink", "minisforum", "gmktec", "nipogi", r"acemagic\w*", "geekom", "trigkey", "bmax", "firebat",
               "zbox", "larkbox", "herobox", "kamrui", "morefine", r"asus pn\d+")
_TOWER = _words(GAMING_TOWERS, "tours?", "unites? centrales?", "fixe", "pc (?:de )?bureau", "desktop", r"config\w*",
                "setup", "boitier", "water ?cooling", "pc monte", "pc assemble", "esprimo", "veriton", "ideacentre",
                "sff")
_NOT_THIS_PC = re.compile(
    r"^(?:processeur|cpu|disque|bureau gamer)\b|\b(?:macbook|imac|mac|surface|tout en un|all in one|aio|tablette|"
    r"serveur|sans carte graphique|boitier (?:pc|vide|gamer)|chaise|siege|sac|sacoche|tapis|raspberry)\b")
_GAMER = _words(GAMING_LAPTOPS, GAMING_TOWERS, "gamers?", "gaming", "omen", "legion", "nitro", "predator", "alienware",
                "rog", "tuf")
_GPU = re.compile(r"\b(rtx|gtx|rx) ?(\d{3,4})m?(?! ?(?:go|gb|mhz|euros?))")
_BARE_GPU = re.compile(r"\b(9[567]0|[345]0[5-9]0|20[678]0|16[56]0|10[5-8]0)m?(?= |$|ti|super)"
                       r"(?! ?(?:go|gb|mhz|euros?|p\b))")
_UNIT = r"(?! ?(?:go|gb|to|tb|mo|mhz|ghz|euros?|ssd|hdd)\b)"  # « i5 500 Go », « i7 1000 SSD » : un disque
_NOT_A_CPU = r"(?!(?:20[012]\d|[2-5]0[5-9]0|1[06][5-8]0)\b)"  # « i5 2015 » : une année ; « i7 3060 » : une RTX 3060
_INTEL = re.compile(
    rf"\bi(?P<tier>[357]) ?(?P<number>{_NOT_A_CPU}\d{{4,5}}|\d{{3}}(?=[ulq]?m\b))(?P<end>[a-z]{{0,2}}\d?)\b{_UNIT}|"
    r"\bi(?P<tier2>[357]) (?:(?:intel|core|vpro|de|la) )*(?P<gen>\d{1,2}) ?(?:(?:e|eme|ieme|th)\b|gen)|"
    r"\bi(?P<tier3>[357]) gen(?:eration)? ?(?P<gen2>\d{1,2})\b|"
    r"\bnuc ?(?P<gen3>\d{1,2}) ?(?:pro )?i(?P<tier4>[357])")  # « NUC8i5BEH »
_RYZEN = re.compile(rf"\b(?:ryzen ?(?P<tier>[357]) ?(?:pro )?|r(?P<tier2>[357]) (?=\d{{4}}[a-z]))(?P<series>\d)\d{{3}}"
                    rf"(?P<end>[a-z]*\d?[a-z]?)\b{_UNIT}")
_ULTRA = re.compile(r"\b(?:core ultra ?(?P<tier>[57])|ultra (?P<tier2>[57]) ?\d{3}[a-z]{1,2})\b")
_SMALL = (("n100", _words("n9[57]", "n1[05]0", "n2[05]0", "n305")),
          ("celeron", _words("celeron", "pentium", "atom", r"n[2-6]\d{3}[a-z]?", r"j[1-6]\d{3}[a-z]?")),
          ("amd a", _words(r"(?:amd )?(?:a[4689]|a1[02]|e[12]) ?(?:pro )?\d{4}[a-z]?", "athlon")))
# La fin du processeur dit à quel PC il est destiné : « i5-8250U », « i5-8500T », « i5-8500 ».
_ENDS = (("portable", re.compile(r"(?:u|h[xskq]?|[ulq]?m|[mq]q|y|p|g[1-7]|c)$")), ("mini", re.compile(r"(?:t|te|ge)$")),
         ("fixe", re.compile(r"(?:k|kf|ks|f|s|x|xt|g|x3d)$")))
# Sans sa lettre, le numéro : « i5-8500 » est un processeur de tour, « i5-8250 » un processeur de portable.
_FOR_A_TOWER = re.compile(
    r"i3 (?:2100|2120|32[2-4]0|41[3-7]0|[67]1[0-2]0|8[13][05]0|9[13]00|10[13]0[05]|1[234]100)|"
    r"i5 (?:2[345]00|3[345][3-7]0|4[456][3-9]0|[6-9][456]00|1[0-4][456]00)|"
    r"i7 (?:2[67]00|3770|47[79]0|[6-9]700|1[0-4]700)")
_NEEDS_A_CARD = re.compile(r"\bi[3579] ?\d{4,5}k?f\b")  # « i5-12400F » : pas de partie graphique


def _card(text: str, gamer: bool) -> str | None:
    """« rtx 3060 », la carte graphique dite par le texte ; None s'il n'en dit aucune, ou plusieurs différentes."""
    cards = {f"{m[1]} {m[2]}" for m in _GPU.finditer(text)}
    if not cards and gamer:
        cards = {("gtx " if n[0] in "19" else "rtx ") + n for n in _BARE_GPU.findall(text)}
    if len(cards) != 1:
        return None
    name, number = cards.pop().split()
    if name == "rx" and number[:2] in ("57", "66", "67"):
        number = number[:2] + "00"  # RX 6650 XT, 6750 XT
    return f"{name} {number}"


def _processor(text: str) -> tuple[str, str]:
    """(« i5 8 », « portable ») : le premier processeur cité et le PC auquel il est destiné ; "" pour ce qui n'est pas
    dit."""
    found: list[tuple[int, str, str]] = []
    if m := _INTEL.search(text):
        tier, number = m["tier"] or m["tier2"] or m["tier3"] or m["tier4"], m["number"] or ""
        generation = int(m["gen"] or m["gen2"] or m["gen3"] or (
            1 if len(number) == 3 else number[:2] if number[0] == "1" else number[0]))
        place = "" if not number else next((name for name, ends in _ENDS if ends.search(m["end"])), None) or (
            "fixe" if _FOR_A_TOWER.fullmatch(f"i{tier} {number}") else "portable")
        found.append((m.start(), f"i{tier} {min(generation, 13)}" if generation < 15 else "", place))
    if m := _RYZEN.search(text):
        place = next((name for name, ends in _ENDS if ends.search(m["end"])), "")
        found.append((m.start(), f"ryzen {m['tier'] or m['tier2']} {m['series']}", place))
    if m := _ULTRA.search(text):
        found.append((m.start(), f"ultra {m['tier'] or m['tier2']}", "portable"))
    found += [(m.start(), name, "") for name, words in _SMALL if (m := words.search(text))]
    return min(found)[1:] if found else ("", "")


def _pc(title: str, more: str) -> str | None:
    """« pc portable rtx 3060 », « pc fixe rtx 3060 », « pc portable i5 11 », « pc mini i5 8 »."""
    head = _BUNDLE.split(title)[0]
    if _NOT_THIS_PC.search(head):
        return None
    gamer = bool(_GAMER.search(title))
    card = _card(title, gamer) or (_card(more, gamer) if not _GPU.search(title) else None)
    processor, suited = _processor(title)
    if not processor:
        processor, suited = _processor(more)
    place = next((name for name, words, text in (("portable", _PORTABLE, title), ("mini", _MINI, head),
                                                 ("fixe", _TOWER, head)) if words.search(text)), "")
    if not place and _LINES.search(title):
        place = "fixe" if suited == "fixe" and not card else "portable"
    if not (place or _PC.search(title) or (card and processor) or (suited == "portable" and _BRAND.search(title))):
        return None
    place = place or ("portable" if card and _PORTABLE.search(more) else suited)
    if card:
        return f"pc {'portable' if place == 'portable' else 'fixe'} {card}"
    if not place or not processor or gamer or _GPU.search(more) or (place == "fixe" and _NEEDS_A_CARD.search(title)):
        return None  # la carte graphique fait le prix, et elle n'est pas dite
    return f"pc {place} {processor}"


@lru_cache(maxsize=16384)  # le même titre est demandé par la cote, les pièces et le classement
def kind_of(title: str, description: str = "") -> str | None:
    """Genre de l'objet vendu (« tv 55 4k », « ecran 27 qhd rapide », « pc portable rtx 3060 », « pc mini i5 8 ») ; None
    pour un modèle connu, une pièce, un accessoire, ou si les caractéristiques qui font le prix ne sont pas dites."""
    if model_of(title, description) or accessory_kind(title):
        return None
    head = _flat(title)
    more = " , ".join(about_it(_INCH.sub(r"\1 pouces ", description[:READ]))) if description else ""
    return next((kind for read in (_tv, _screen, _pc) if (kind := read(head, more)) and usual_price(kind)), None)


def model_or_kind(title: str, description: str = "") -> str:
    """Modèle vendu (« thinkpad t480 »), à défaut son genre (« tv 55 4k »), sinon ""."""
    return model_of(title, description) or kind_of(title, description) or ""
