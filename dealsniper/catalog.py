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
from collections.abc import Callable
from functools import lru_cache

from .utils.products import matches_all, query_variants, query_words, same_model
from .utils.text import normalize

Match = re.Match[str]
Rule = tuple[re.Pattern[str], Callable[[Match, str], str | None]]

_PC_WORDS = re.compile(r"\b(?:pc|portable|laptop|ordinateur|ordi|notebook|core|i[3579]|ryzen|ssd|windows|ddr[345])\b")
_BUILD_WORDS = re.compile(r"\b(?:pc|portable|laptop|ordinateur|ordi|tour|config|setup|i[3579]|ryzen|legion|omen|"
                          r"nitro|predator|katana|strix|tuf|raider|alienware|station)\b")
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


def _gen(text: str, after: int, width: int = 34) -> str:
    """« gen 3 », « G3 », « 3e génération » juste après la position donnée → " gen 3", sinon ""."""
    m = re.search(r"\b(?:gen(?:eration)? ?|g)(\d{1,2})\b|\b(\d{1,2})(?:e|eme|th|nd|rd|st)? gen(?:eration)?\b",
                  text[after:after + width])
    number = int(m.group(1) or m.group(2)) if m else 0
    return f" gen {number}" if 1 <= number <= 14 else ""


def _thinkpad(m: Match, text: str) -> str | None:
    family, number, suffix = m.group("letter"), m.group("number"), m.group("suffix") or ""
    named = "thinkpad" in text
    if not named and (family + number not in _KNOWN_THINKPAD
                      or not ("lenovo" in text or _PC_WORDS.search(text))):
        return None
    if "thinkstation" in text or "thinkcentre" in text:
        return None
    # À partir du T14 / X13 / E14, le numéro ne change plus : c'est la génération qui fait le prix.
    generation = _gen(text, m.end()) if len(number) == 2 or family + number == "p1" else ""
    return f"thinkpad {family}{number}{suffix}{generation}"


def _thinkpad_x1(m: Match, text: str) -> str:
    return f"thinkpad x1 {m.group(1)}{_gen(text, m.end())}"


def _thinkcentre(m: Match, text: str) -> str | None:
    model = m.group(1)
    tiny = model[-1] in "qx" and len(model) >= 4  # « m720q », « m75q », « m920x » : se suffit à lui-même
    if "thinkpad" in text or not (tiny or re.search(r"\b(?:thinkcentre|tiny|lenovo)\b", text)):
        return None
    return f"thinkcentre {model}{_gen(text, m.end()) if model in ('m70q', 'm75q', 'm80q', 'm90q') else ''}"


def _macbook(m: Match, text: str) -> str | None:
    family = f"macbook {m.group(1)}" if m.group(1) else "macbook"
    chip = re.search(r"\bm([1-6])(?: ?(pro|max|ultra))?\b", text)
    if chip:  # la puce fait le prix : « MacBook Air 2020 » existe en Intel et en M1
        variant = chip.group(2) or ""
        if variant == "pro" and re.search(r"\bm\d pro\b", text) is None:
            variant = ""
        return f"{family} m{chip.group(1)}{' ' + variant if variant else ''}"
    year = re.search(r"\b(20(?:0[6-9]|1\d|2\d))\b", text)
    if year:
        return f"{family} {year.group(1)}"
    number = re.search(r"\b(a\d{4})\b", text)
    return f"{family} {number.group(1)}" if number else None


def _imac(m: Match, text: str) -> str | None:
    chip = re.search(r"\bm([1-6])\b", text)
    if chip:
        return f"imac m{chip.group(1)}"
    size, year = re.search(r"\b(20|21|24|27)(?:[.,]5)?\b", text[m.end():]), re.search(r"\b(20[01]\d|202\d)\b", text)
    return f"imac {size.group(1)} {year.group(1)}" if size and year else None


def _mac_mini(m: Match, text: str) -> str | None:
    chip = re.search(r"\bm([1-6])(?: (pro))?\b", text) or re.search(r"\b(20[01]\d|202\d)\b", text)
    return f"mac mini {chip.group(0)}" if chip else None


_IPAD_YEARS = {"2017": "5", "2018": "6", "2019": "7", "2020": "8", "2021": "9", "2022": "10"}  # iPad simple


def _ipad(m: Match, text: str) -> str | None:
    family, tail = m.group(1), text[m.end():m.end() + 40]
    name = f"ipad {family}" if family else "ipad"
    size = re.search(r"\b(11|12[.,]9|13)\b", tail) if family == "pro" else None
    chip = re.search(r"\bm([1-5])\b", tail)
    without_size = re.sub(r"\b\d{1,2}[.,]\d\b|\b1[13]\b", " ", tail)
    number = re.search(r"\b(\d{1,2})(?:e|eme|ere|th|nd|rd|st)?(?: ?gen(?:eration)?)?\b(?![.,]\d)"
                       r"(?! ?(?:go|gb|pouces|p\b))", without_size)
    year = re.search(r"\b(20[12]\d)\b", tail)
    detail = f"m{chip.group(1)}" if chip else number.group(1) if number and int(number.group(1)) <= 11 else \
        year.group(1) if year else ""
    if not family:
        detail = _IPAD_YEARS.get(detail, detail)
    if not detail and not size:
        return None
    return " ".join(p for p in (name, size.group(1).replace(",", ".") if size else "", detail) if p)


def _iphone(m: Match, text: str) -> str:
    number, variant = m.group(1), (m.group(2) or "").strip()
    if number == "se":
        year = re.search(r"\b(2016|2020|2022)\b", text)
        return f"iphone se {year.group(1)}" if year else "iphone se"
    return f"iphone {number}{' ' + variant if variant else ''}"


def _steam_deck(m: Match, text: str) -> str:
    tail = text[m.end():]
    big = re.search(r"\b1 ?(?:to|tb)\b", tail)
    if "oled" in text:
        return "steam deck oled 1to" if big else "steam deck oled"
    size = re.search(r"\b(64|256|512)(?: ?(?:go|gb))?\b", tail)
    return f"steam deck {size.group(1)}" if size else "steam deck"


def _playstation(m: Match, text: str) -> str:
    number, tail = m.group(1), text[m.end():m.end() + 40]
    if re.search(r"\bpro\b", tail) and not re.search(r"\bmanette pro\b", tail):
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


def _gpu(m: Match, text: str) -> str | None:
    if _BUILD_WORDS.search(text):
        return None  # « PC gamer RTX 3070 » : le prix du PC, pas de la carte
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


def _mini(text: str) -> str:
    return " mini" if re.search(r"\b(?:mini|dm|micro|mff|tiny)\b", text) else ""


def _hp_desktop(m: Match, text: str) -> str | None:
    model = re.search(r"\b(\d{3}) ?(g\d{1,2})\b", text)
    return f"{m.group(1)} {model.group(1)} {model.group(2)}{_mini(text)}" if model else None


def _dell_number(family: str, digits: str = r"\d{4}") -> Callable[[Match, str], str | None]:
    def key(m: Match, text: str) -> str | None:
        # « Latitude E7470 » et « Latitude 7470 » : le même PC
        found = re.search(rf"\b[em]?({digits})\b(?! ?(?:go|gb|mah|mhz))", text[m.end():m.end() + 30]) \
            or re.search(rf"\b[em]?({digits})\b(?! ?(?:go|gb|mah|mhz))", text[max(0, m.start() - 12):m.start()])
        if not found or found.group(1) in {str(y) for y in range(2008, 2030)}:
            return None
        return f"{family} {found.group(1)}{_micro(text) if family == 'optiplex' else ''}"
    return key


# « Dell 7490 i5 » : numéros propres aux Latitude (un Inspiron ou un XPS n'en a pas de semblables).
_LATITUDES = "72[5789]0|73[789]0|74[4-9]0|e[5-7][2-5][3-7]0"
_OPTIPLEX = "30[4-9]0|50[4-9]0|70[1-9]0|90[12]0"


def _micro(text: str) -> str:
    return " micro" if re.search(r"\b(?:micro|mff|mini|tiny|usff)\b", text) else ""


def _surface(m: Match, text: str) -> str:
    return f"surface {m.group(1)} {m.group(2)}{'+' if m.group(3) else ''}"


def _sonos(m: Match, text: str) -> str:
    name = re.sub(r"\s+", " ", m.group(1))
    second = re.match(r" (?:gen(?:eration)? ?)?(2)\b", text[m.end():])
    return f"sonos {name}{' 2' if second and name in ('beam', 'move', 'roam') else ''}"


def _tool(m: Match, text: str) -> str:
    """Outil sans fil : la référence sans son suffixe de coffret, et « + batterie » si elle est fournie."""
    battery = re.search(r"\b(?:batteries?|accus?)\b", text)
    without = re.search(r"\bsans (?:batteries?|accus?)\b|\bnue?\b|\bsolo\b|\bbody only\b", text)
    return f"{m.group(1)} {m.group(2)}{' + batterie' if battery and not without else ''}"


def _raspberry(m: Match, text: str) -> str:
    ram = re.search(r"\b(1|2|4|8|16) ?(?:go|gb|g)\b", text[m.end():])
    board = m.group(1).replace(" ", "")
    return f"raspberry pi {board}{f' {ram.group(1)}go' if ram and board[0] in '45' else ''}"


def _galaxy(m: Match, text: str) -> str:
    variant = (m.group(2) or "").strip().replace("+", "plus")
    return f"galaxy {re.sub(r' +', ' ', m.group(1))}{' ' + variant if variant else ''}"


def _airpods(m: Match, text: str) -> str:
    found = re.search(r"^ ?(?:gen(?:eration)? ?)?([2-4])(?:e|eme|nd|rd|th)?\b", text[m.end():])
    return " ".join(p for p in ("airpods", m.group(1), found and found.group(1)) if p)


def _fixed(template: str) -> Callable[[Match, str], str | None]:
    """Clé composée des groupes trouvés : « quietcomfort {1} »."""
    def key(m: Match, text: str) -> str:
        groups = [(g or "").strip() for g in m.groups()]
        return re.sub(r"\s+", " ", template.format("", *groups)).strip()
    return key


def _rule(pattern: str, key: Callable[[Match, str], str | None]) -> Rule:
    return re.compile(r"(?<![a-z0-9])(?:" + pattern + r")(?![a-z0-9])"), key


RULES: list[Rule] = [
    # --- ordinateurs Lenovo
    _rule(r"(?:thinkpad )?x1 ?(carbon|yoga|nano|extreme|tablet|titanium)", _thinkpad_x1),
    _rule(r"(?P<letter>[tlxepw]) ?(?P<number>\d{3})(?P<suffix>[spi]?)", _thinkpad),
    _rule(r"(?P<letter>[tlxep])(?P<number>1[2-6]|1|[45]\d|7[0-3])(?P<suffix>[spiv]?)", _thinkpad),
    _rule(r"thinkstation (?:\w+ )?(p\d{3}[a-z]?)(?: (?:\w+ )?(tiny))?", _fixed("thinkstation {1} {2}")),
    _rule(r"(m\d{2,3}[qestnvx]?)", _thinkcentre),
    _rule(r"thinkcentre neo (\d{2}[a-z])", _fixed("thinkcentre neo {1}")),
    # --- Dell
    _rule(r"latitude", _dell_number("latitude")),
    _rule(r"precision", _dell_number("precision")),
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
    _rule(r"i ?phone (1[0-9]|[4-8]s?|xs|xr|x|se)((?: (?:mini|plus|pro|max|air)| ?e(?![a-z])){0,2})", _iphone),
    _rule(r"air ?pods(?: (pro|max))?", _airpods),
    _rule(r"(?:apple )?watch (?:series? ?)?(se|ultra|\d{1,2})(?: (2))?(?= |$)", _fixed("apple watch {1} {2}")),
    # --- Microsoft
    _rule(r"surface pro 2017", _fixed("surface pro 5")),
    _rule(r"surface (pro|laptop|go|book) (x|\d{1,2})(\+| plus)?", _surface),
    # --- consoles
    _rule(r"steam ?deck", _steam_deck),
    _rule(r"(?:ps|playstation) ?([1-5])", _playstation),
    _rule(r"ps ?vita", _fixed("ps vita")),
    _rule(r"xbox ?(series [xs]|one(?: [xs])?|360)", _xbox),
    _rule(r"switch", _switch),
    _rule(r"rog ally(?: (x))?", _fixed("rog ally {1}")),
    _rule(r"legion go(?: (s))?", _fixed("legion go {1}")),
    _rule(r"ps portal|playstation portal", _fixed("ps portal")),
    _rule(r"wii u", _fixed("wii u")),
    # --- cartes graphiques
    _rule(r"(rtx|gtx) ?(\d{3,4})( ?(?:ti super|ti|super))?", _gpu),
    _rule(r"(rx) ?(4[678]0|5[5-9]0|5[567]00|6[4-9][05]0|7[6-9][05]0|90[67]0)( ?(?:xtx|xt|gre))?", _gpu),
    # --- téléphones Android
    # « Samsung S23 » sans « galaxy », mais pas « SSD Samsung M2 »
    _rule(r"(?:galaxy|samsung(?= (?:s[12]\d|a[0-7]\d|note|z flip|z fold|tab)(?![a-z]))) "
          r"((?:s|a|m|note|tab s|tab a|z flip|z fold) ?\d{1,3})((?: ?(?:ultra|plus|\+|fe|lite)){0,2})", _galaxy),
    _rule(r"pixel (\d{1,2}a?)((?: (?:pro|xl|fold)){0,2})", _fixed("google pixel {1} {2}")),
    _rule(r"redmi (note \d{1,2}[a-z]?|\d{1,2}[a-z]?)((?: (?:pro|plus)){0,2})", _fixed("redmi {1} {2}")),
    _rule(r"oneplus (\d{1,2}[rt]?|nord(?: ?\d| ce ?\d?)?)( pro)?", _fixed("oneplus {1} {2}")),
    # --- audio
    _rule(r"(w[hf]) ?1000 ?xm ?(\d)", _fixed("sony {1}-1000xm{2}")),
    _rule(r"(?:quiet ?comfort|qc) ?(\d{2}|ultra)", _fixed("bose quietcomfort {1}")),
    _rule(r"soundlink (mini|revolve|flex|micro|max|color)(?: ?(\+|plus|2|ii))?", _fixed("bose soundlink {1} {2}")),
    _rule(r"soundtouch (\d{2,3})", _fixed("bose soundtouch {1}")),
    _rule(r"sonos (era ?\d{3}|play ?\d|one|five|beam|arc|ray|roam|move|sub mini|sub|playbar|playbase|amp|connect)",
          _sonos),
    _rule(r"jbl (charge|flip|boombox|xtreme|clip|go|pulse|partybox) ?(\d{1,3})", _fixed("jbl {1} {2}")),
    # --- maison
    _rule(r"dyson (?:\w+ ){0,3}?(v\d{1,2}|dc ?\d{2}|airwrap|supersonic|airstrait|corrale|360 \w+|[aht]p?m?\d{2})",
          _fixed("dyson {1}")),
    _rule(r"roborock (s\d{1,2}|q\d{1,2}|e\d|qrevo)(?: (maxv ultra|pro ultra|maxv|max|pure|pro|plus|\+))?",
          _fixed("roborock {1} {2}")),
    _rule(r"roomba (\d{3}|[ijse]\d)(\+)?", _fixed("roomba {1} {2}")),
    _rule(r"thermomix (?:\w+ )?tm ?(\d{1,2})", _fixed("thermomix tm{1}")),
    # --- outils sans fil : « Makita visseuse DHP484 » et « Makita DHP484RTJ » = même machine
    _rule(r"(makita|dewalt|hikoki|metabo|ryobi) (?:[\w+]+ ){0,4}?([a-z]{2,4}\d{3})[a-z0-9]*", _tool),
    _rule(r"(milwaukee) (?:\w+ ){0,3}?(m1[28] ?[a-z]{2,6}\d{0,2})", _tool),
    # --- photo, drones, imprimantes 3D, cartes
    _rule(r"go ?pro (?:hero ?)?(\d{1,2}|max)", _fixed("gopro hero {1}")),
    _rule(r"dji ((?:mavic |osmo )?(?:mini|air|pro|pocket|action|avata|fpv|mavic|neo))(?: (\d)s?)?( pro)?",
          _fixed("dji {1} {2} {3}")),
    _rule(r"canon (?:eos )?(\d{1,4}d|r\d{0,2}|m\d{1,3})(?: mark (ii|iii|iv|\d))?", _fixed("canon {1} {2}")),
    _rule(r"nikon (d\d{2,4}|z ?\d{1,2})( ii)?", _fixed("nikon {1} {2}")),
    _rule(r"sony (?:alpha )?a?(7[rsc]?|6\d00)(?: (?:mark )?(ii|iii|iv|v))?(?= |$)", _fixed("sony a{1} {2}")),
    _rule(r"ender ?(\d)((?: (?:v\d|s1|pro|max|neo|se|ke|plus)){0,3})", _fixed("ender {1} {2}")),
    _rule(r"bambu ?lab (a1 mini|a1|p1s|p1p|x1c?|h2d)", _fixed("bambu lab {1}")),
    _rule(r"raspberry(?: pi)? ?(\d ?b?\+?|zero ?2?|400|500)", _raspberry),
    _rule(r"garmin (fenix|forerunner|venu|epix|instinct|vivoactive|edge) (\d{1,4}[a-z]?)( pro| plus| solar)?",
          _fixed("garmin {1} {2} {3}")),
]


def _flat(title: str) -> str:
    """Titre normalisé, ponctuation retirée : « Play:1 » → « play 1 », « 840-G5 » → « 840 g5 »."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+.]+|\.(?!\d)", " ", normalize(title))).strip()


@lru_cache(maxsize=16384)  # le même titre est demandé par le filtre, la cote, le repère et le classement
def known_model(title: str) -> str | None:
    """Clé du premier modèle connu cité dans le titre, sinon None."""
    text = _flat(title)
    best: tuple[int, int, str] | None = None
    for order, (pattern, key) in enumerate(RULES):
        for m in pattern.finditer(text):
            if best and m.start() > best[0]:
                break  # une règle précédente a trouvé un modèle cité plus tôt
            name = key(m, text)
            if name:
                if best is None or (m.start(), order) < best[:2]:
                    best = (m.start(), order, name)
                break
    return best[2] if best else None


@lru_cache(maxsize=1024)
def _query(query: str) -> list[tuple[list[str], str | None]]:
    return [(query_words(variant), known_model(variant)) for variant in query_variants(query)]


def search_targets(query: str, title: str) -> bool:
    """Cette recherche vise-t-elle ce titre ? Tous ses mots, ou le même modèle écrit autrement : « sony wh-1000xm4 » et
    « Casque Sony WH1000XM4 », « optiplex micro » et « Dell OptiPlex 7060 MFF »."""
    found = known_model(title)
    text = f"{title} {found}" if found else title
    return any(same_model(model, found) if model and found else matches_all(text, words)
               for words, model in _query(query))


_LOT_RE = re.compile(r"\blot (?:de |d')?(\d{1,2})\b(?! ?(?:go|gb|to|cm|mm|pouces|w|v|ah)\b)|^(\d{1,2}) ?x (?=[a-z])|"
                     r"\bx ?(\d{1,2})$")


def quantity(title: str) -> int | None:
    """Nombre d'appareils vendus ensemble : 3 pour « Lot de 3 ThinkPad T480 », 1 par défaut ; None pour un lot
    dont le nombre n'est pas dit (sa cote ne peut pas être calculée)."""
    text = re.split(r" \+ | avec | et ", _flat(title))[0]  # « PS5 + lot de 5 jeux » : une seule console
    m = _LOT_RE.search(text)
    if m:
        return max(1, int(next(g for g in m.groups() if g)))
    return None if re.search(r"^lot\b|\blot (?:de |d'|pc|ordinateurs?)", text) else 1


# Ce qui fait valoir un appareil plus que la médiane de son modèle (part du prix).
_COMPUTER_KEY = re.compile(r"^(?:thinkpad|thinkcentre|thinkstation|latitude|precision|optiplex|elitebook|elitedesk|"
                           r"probook|prodesk|zbook|macbook|imac|mac |surface|dell|hp |xps|lenovo|asus|acer|msi)")
_PHONE_KEY = re.compile(r"^(?:iphone|ipad|galaxy|google pixel|redmi|oneplus)")
_STORAGE = r"(?! ?(?:ssd|emmc|hdd|nvme|m\.?2|de (?:stockage|ssd|disque)|stockage|flash))"  # « 64 Go SSD » : pas la RAM
_BIG_RAM = re.compile(rf"\b(?:32|64) ?(?:go|gb)\b{_STORAGE}")
_BIG_DISK = re.compile(r"(?<!hdd )(?<!disque dur )(?<!disque )\b[12] ?(?:to|tb)\b"
                       r"(?! ?(?:hdd|de disque dur|disque dur))")
_APPLE_KEY = re.compile(r"^(?:macbook|mac mini|imac)\b.* m[1-3]$")  # version de base : 8 Go / 256 Go
_APPLE_RAM = re.compile(rf"\b(?:16|24) ?(?:go|gb)\b{_STORAGE}|\b(?:16|24) (?:256|512|1 ?(?:to|tb))\b")  # « 16/512 »
_APPLE_DISK = re.compile(r"\b512\b|\b[12] ?(?:to|tb)\b")
_AS_NEW = re.compile(r"\b(?:neuf (?:sous blister|scelle|jamais)|sous blister|scellee?|jamais (?:servi|utilise|ouvert)|"
                     r"(?<!plus )(?<!pas )sous garantie|garantie? (?:jusqu|encore|\d+ (?:ans?|mois)))")
MAX_BONUS = 0.30


@lru_cache(maxsize=8192)  # recalculé à chaque affichage de la liste
def spec_bonus(text: str, key: str) -> float:
    """Part à ajouter à la cote du modèle pour une configuration haut de gamme ou un appareil neuf (0 à 0,30) :
    un T480 i7 32 Go 1 To se revend plus cher que le T480 médian."""
    flat = _flat(text)
    bonus = 0.0
    if _APPLE_KEY.match(key):
        bonus += 0.15 * bool(_APPLE_RAM.search(flat)) + 0.10 * bool(_APPLE_DISK.search(flat))
    elif _COMPUTER_KEY.match(key):
        if re.search(r"\b(?:i[79]|core i[79]|ryzen [79]|r[79] pro|ultra [79])\b", flat):
            bonus += 0.10
        if _BIG_RAM.search(flat) and not key.startswith("surface go"):
            bonus += 0.15
        if _BIG_DISK.search(flat):
            bonus += 0.10
    elif _PHONE_KEY.match(key):
        if re.search(r"\b(?:512 ?(?:go|gb)|1 ?(?:to|tb))\b", flat):
            bonus += 0.15
        elif re.search(r"\b256 ?(?:go|gb)\b", flat):
            bonus += 0.08
    if _AS_NEW.search(flat):
        bonus += 0.15
    return round(min(MAX_BONUS, bonus), 2)
