"""Ce que valent la mémoire, le disque et les pièces de rechange (France, relevé de décembre 2026).

Pourquoi : l'IA les chiffre avec les prix de son apprentissage, or la mémoire et les SSD ont triplé en 2026. Un PC avec
32 Go valait 20 € de plus que le même avec 8 Go : il en vaut 80. « Sans RAM ni SSD », il coûte 65 € à compléter.

Trois usages :
- configuration : ce que processeur, mémoire et disque ajoutent ou retirent à la cote du modèle (`spec_bonus`) ;
- réparation : le coût de la pièce donné par l'IA est ramené dans les vrais prix (`repair_cost`) ;
- échec : ce que rapportent ses pièces quand l'appareil n'est pas réparable (`salvage`).

Un appareil sans modèle connu est rangé dans son genre (« pc fixe rtx 3060 », « tv 55 4k » : kinds.py), avec les mêmes
calculs ; pour une télé, l'âge remplace la configuration.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from .catalog import flat, quantity
from .described import model_of
from .kinds import base_config, card_of, model_or_kind, tv_age_bonus, usual_price
from .reference import MODELS
from .utils.text import affirmed_match, normalize

# ---------- Configuration ----------

# Barrettes DDR4 d'occasion : 40 € les 8 Go, 70-85 € les 16, 120-165 € les 32 (FlipDeal, nov. et déc. 2026 ; neuves :
# 76, 120 et 240 €). SSD d'occasion : 20-30 € les 256 Go sur leboncoin ; neufs : 72 € les 512 Go, 130 € le To.
RAM_ALONE = ((4, 12), (8, 35), (16, 75), (32, 135), (64, 260))
DISK_ALONE = ((120, 12), (240, 25), (480, 45), (960, 85), (1900, 150))
# Montés dans un PC, ils se revendent moins bien. Valeur comptée à partir de 8 Go et d'un SSD de 256 Go, aux trois
# quarts de l'écart des T480 reconditionnés : 16 Go/256 Go 299 €, 16/512 335-364 €, 16 Go/1 To 409 €, 32/512 459-481 €.
RAM_EXTRA = ((0, -20), (6, -10), (8, 0), (12, 10), (16, 25), (20, 35), (24, 50), (32, 90), (48, 130), (64, 180))
DISK_EXTRA = ((0, -10), (240, 0), (480, 15), (960, 45), (1900, 100))
ONLY_HDD = -15  # disque dur mécanique : à remplacer
CPU = (0.10, 0.0, -0.20, -0.35)  # i7 ; i5 ; i3 (M73 i3 à 99 €, i5 à 144 €) ; Celeron, Pentium : part du prix
AS_NEW = 0.15
BOUNDS = (-0.5, 1.0)

_COMPUTER = re.compile(r"^(?:thinkpad|thinkcentre|thinkstation|latitude|precision|optiplex|elitebook|elitedesk|"
                       r"probook|prodesk|zbook|macbook|imac|mac |surface|dell|hp |xps|lenovo|asus|acer|msi)")
_APPLE = re.compile(r"^(?:macbook|imac|mac )")
# Configuration de base : 16 Go et 512 Go (M1 Pro, 16 pouces), 16 Go (M4, 15 pouces) ; i7 d'office en 15 et 16 pouces.
_APPLE_PRO = re.compile(r" m\d (?:pro|max|ultra)| 20\d\d 16$")
_APPLE_16GB, _APPLE_I7 = re.compile(r" m[4-9]\b| 20\d\d 15$"), re.compile(r" 20\d\d 1[56]$")
_PHONE = re.compile(r"^(?:iphone|ipad|galaxy|google pixel|redmi|oneplus)")
# Mémoire DDR3, deux fois moins chère : ThinkPad jusqu'au T450, OptiPlex 9020, EliteDesk G1…
_DDR3 = re.compile(r"^(?:thinkpad (?:[tlxe][2-5][0-5]0[a-z]*$|[tle][45]60$|w5[0-4]|x1 carbon gen [1-3]$)|"
                   r"thinkcentre m(?:7[1-9]|8[0-3]|9[0-3])[a-z]*$|optiplex (?:\d0[12]0|[35]040)|"
                   r"(?:elite|pro)desk \d00 g1|elitebook 8\d(?:0 g[12]|[67]0)|probook \d{3} g[12]|"
                   r"latitude (?:5[45][45]0|6\d[2-4]0|7[24][45]0)|precision (?:t?1[67]\d0)|"
                   r"pc \w+ (?:i\d [1-5]$|amd a))")
# Processeur : le premier cité compte (« T480 i5, bien plus rapide qu'un i3 »).
_CPU_RE = re.compile(r"\b(?:(i[79]|ryzen [79]|r[79] pro|ultra [79])|(i5|ryzen 5|r5 pro|ultra 5)|"
                     r"(i3|ryzen 3|r3 pro|core m3|ultra 3)|(celeron|pentium|atom|athlon|sempron|n[3-6]\d{3}[a-z]?|"
                     r"g[3-6]\d{3}t?|a[46] \d{4}[a-z]?))\b")
_AS_NEW = re.compile(r"\b(?:neuf (?:sous blister|scelle|jamais)|sous blister|scellee?|jamais (?:servi|utilise|ouvert)|"
                     r"(?<!plus )(?<!pas )sous garantie|garantie? (?:jusqu|encore|\d+ (?:ans?|mois)))")

_DISK_SIZES = r"12[08]|180|2[45][06]|480|500|512|960|1000|1024"
_GLUED = re.compile(r"\b(ssd|nvme|emmc|hdd|ram)(?=\d)")  # « SSD512 »
_NO_UNIT = re.compile(rf"\b((?:ssd|nvme)(?: m\.?2| nvme| de)?) ({_DISK_SIZES})\b(?! ?(?:go|gb))|"  # « SSD 512 »…
                      rf"\b({_DISK_SIZES})(?= (?:ssd|nvme)\b)")                                    # … « 512 SSD »
_SIZE = re.compile(r"(?:\b([2-4]) ?x ?|\b)(\d{1,4}) ?(go|gb|to|tb|g(?= ?(?:de )?(?:ram|ddr|ssd)))\b")
_PAIR = re.compile(r"\b(4|8|12|16|20|24|32|40|48|64)(?: ?(?:go|gb)(?: | ?[/+|-] ?)| ?[/+|] ?|-)"  # « 16/512 »,
                   rf"({_DISK_SIZES}|1 ?t[ob])\b")                                                 # « 16 Go 512 »
_RAM_AFTER = re.compile(r"^ ?(?:de |d )?(?:ram|ddr|memoire|lpddr|so ?dimm)")
_RAM_ONLY = re.compile(r"^ ?(?:de )?(?:ram|(?:lp)?ddr)")  # « 128 Go RAM » ; mais « 128 Go de mémoire » : un disque
_RAM_BEFORE = re.compile(r"\b(?:ram|ddr[345]l?|memoire(?: vive)?)(?: de| ddr[345]l?)? ?$")
_SSD_AFTER = re.compile(r"^ ?(?:de |d |en )?(?:(?:disque(?: dur)?|stockage) )?(?:ssd|nvme|m\.?2|emmc|flash)\b")
_SSD_BEFORE = re.compile(r"\b(?:ssd|nvme|m\.?2|emmc|flash)(?: \w+)? ?$")
_HDD_AFTER = re.compile(r"^ ?(?:de |en )?(?:hdd|(?:disque )?mecanique|disque dur\b(?! ssd))")
_HDD_BEFORE = re.compile(r"\b(?:hdd|disque dur)(?: de)? ?$")
_STORED = re.compile(r"\b(?:ssd|nvme|emmc)\b")
_NEXT_SIZE = re.compile(r"^ ?(?:ssd|nvme|emmc) (?:de )?\d+ ?(?:go|gb|to|tb)\b")  # « 32 Go SSD 512 Go » : 32 = mémoire
_HDD_SIZES = {160, 250, 320, 500, 640, 750, 1000, 2000, 3000, 4000}  # sans le mot SSD, c'est peut-être un disque dur
# « extensible à 64 Go », « carte SD 32 Go » : ni la mémoire, ni le disque du PC.
_OTHER_BEFORE = re.compile(r"\b(?:max(?:i|imum)?|jusqu a|extensibles?(?: a)?|evolutif|possible|supporte|usb|cle|"
                           r"(?:micro ?)?sd)(?: de)? ?$")
_OTHER_AFTER = re.compile(r"^ ?(?:max(?:i|imum)?\b(?! \d)|(?:de )?(?:vram|gddr)|(?:micro ?)?sd\b|usb)")
# « RTX 3050 4 Go » : la mémoire de la carte. « GTX 1060 16 Go » : celle du PC, sauf pour les cartes qui en ont autant.
_CARD_BEFORE = re.compile(r"\b(?:gtx|rtx|rx|mx|quadro|geforce|radeon|nvidia)(?: ?[a-z]{0,2}\d+)?"
                          r"(?: (?:ti|xt|super))*(?: de)? ?$")
_BIG_CARD = re.compile(r"[345]090|[45]080|(?:4060|40[67]0 ti|5060|50[67]0 ti)\b|rx ?(?:6[89]|7[6-9]|9[06])")
_PC_RAM = re.compile(r"^ ?(?:de )?(?:ram|ddr[34])")


@dataclass(frozen=True)
class Specs:
    """Configuration lue dans l'annonce ; None : pas dite, ou pas claire."""

    ram: int | None = None   # Go
    disk: int | None = None  # Go
    kind: str = ""           # « ssd » ou « hdd » ; "" : pas dit


@lru_cache(maxsize=8192)  # relu à chaque affichage de la liste
def specs(text: str) -> Specs:
    """« i5 16 Go / SSD 512 Go » → 16 Go de mémoire, SSD de 512 Go."""
    told = _GLUED.sub(r"\1 ", normalize(text))
    words = _NO_UNIT.sub(lambda m: f"{m[1]} {m[2]} go" if m[1] else f"{m[3]} go", flat(told))
    rams: list[tuple[int, bool]] = []  # (taille, dit « RAM » à côté)
    disks: list[tuple[int, str]] = []  # (taille, « ssd », « hdd » ou "")
    small: list[int] = []              # 32 ou 64 Go sans précision : mémoire, ou petit disque ?
    for m in _SIZE.finditer(words):
        before, after = words[max(0, m.start() - 26):m.start()], words[m.end():m.end() + 24]
        if _OTHER_BEFORE.search(before) or _OTHER_AFTER.search(after):
            continue
        size = int(m[2]) * int(m[1] or 1) * (1000 if m[3] in ("to", "tb") else 1)
        card = _CARD_BEFORE.search(before)
        if card and not _PC_RAM.search(after) and (size < 16 or (size < 32 and _BIG_CARD.search(card[0]))):
            continue
        named = bool(_RAM_AFTER.search(after) or _RAM_BEFORE.search(before))
        kind = "" if named else "ssd" if _SSD_AFTER.search(after) else "hdd" if _HDD_AFTER.search(after) \
            else "ssd" if _SSD_BEFORE.search(before) else "hdd" if _HDD_BEFORE.search(before) else ""
        if (2 <= size < 100 and (named or size not in (32, 64) and not (kind and size > 32))) \
                or (size <= 256 and _RAM_ONLY.search(after)):
            rams.append((size, named))
        elif size >= 100 or (size >= 32 and kind and not _NEXT_SIZE.search(after)):
            disks.append((size, kind))
        elif size >= 32:
            small.append(size)
    if (not rams or not disks) and not small and (pair := _PAIR.search(told)):
        rams = rams or [(int(pair[1]), False)]
        disks = disks or [(1000 if pair[2][-1] in "ob" else int(pair[2]), "")]
    for size in small:
        if not rams:
            rams.append((size, False))
        elif not disks:
            disks.append((size, ""))
    sizes = {size for size, named in rams if named} or {size for size, _ in rams}
    ram = sizes.pop() if len(sizes) == 1 else None
    if not disks:
        return Specs(ram)
    disk, kind = max(disks, key=lambda found: (("hdd", "", "ssd").index(found[1]), found[0]))  # le SSD, s'il y en a un
    if not kind and (_STORED.search(words) or disk not in _HDD_SIZES):
        kind = "ssd"
    return Specs(ram, disk, kind)


def _at(table: tuple[tuple[int, int], ...], size: int) -> int:
    """Valeur de la dernière ligne qui ne dépasse pas `size`."""
    return next((euros for least, euros in reversed(table) if size >= least), 0)


@lru_cache(maxsize=8192)
def spec_bonus(text: str, model: str, price: float) -> float:
    """Écart dû à la configuration, en part de `price`, le prix courant du modèle ou du genre : + 0,54 pour un T480 de
    195 € avec 32 Go et 512 Go, - 0,48 pour un M720q de 150 € à Celeron et 4 Go ; à l'âge pour une télé. Vaut aussi pour
    un appareil neuf."""
    words, model = flat(text), model.lstrip("~")
    share, config, cpu = 0.0, specs(text), _CPU_RE.search(words)
    usual = base_config(model)  # genre de PC : son processeur ou sa carte graphique sont déjà dans le prix
    if _APPLE.match(model):  # mémoire soudée : l'écart suit le prix du Mac
        pro, better_cpu = _APPLE_PRO.search(model), cpu and cpu.lastindex == 1 and not _APPLE_I7.search(model)
        share = 0.15 * ((config.ram or 0) > (16 if pro or _APPLE_16GB.search(model) else 8)) \
            + 0.10 * ((config.disk or 0) > (512 if pro else 256)) + 0.10 * bool(better_cpu)
    elif (usual or _COMPUTER.match(model)) and price > 0:
        ram, disk = usual or (8, 256)
        share = CPU[(cpu.lastindex or 2) - 1] if cpu and not usual else 0.0
        if config.ram:
            share += (_at(RAM_EXTRA, config.ram) - _at(RAM_EXTRA, ram)) * (0.5 if _DDR3.match(model) else 1) / price
        if config.disk and config.kind:
            found = _at(DISK_EXTRA, config.disk) if config.kind == "ssd" else ONLY_HDD
            share += (found - _at(DISK_EXTRA, disk)) / price
    elif _PHONE.match(model):
        share = 0.15 if (config.disk or 0) >= 480 else 0.08 if (config.disk or 0) >= 240 else 0.0
    else:
        share = tv_age_bonus(text, model)
    if _AS_NEW.search(words) and not (share > 0 and model.startswith("tv ")):  # une télé récente : déjà compté
        share += AS_NEW
    return round(min(BOUNDS[1], max(BOUNDS[0], share)), 2)


def configured(title: str, description: str, price: float, model: str | None = None) -> float:
    """`price`, la cote ou le repère du modèle (du lot entier pour un lot), adapté à la configuration annoncée."""
    unit = price / (quantity(title) or 1)
    return price * (1 + spec_bonus(f"{title} {description[:300]}", model or model_of(title, description) or "", unit))


# ---------- Revente pour pièces ----------

# Mémoire démontable ; ailleurs elle est soudée, en tout ou partie (X1 Carbon, T480s, X280, Latitude 7400…).
_REMOVABLE = re.compile(r"^(?:thinkcentre|thinkstation|optiplex|precision|elitedesk|prodesk|zbook|probook|hp z|"
                        r"thinkpad (?:t4[0-8]0p?|t5[0-8]0p?|x2[2-7]0|l(?!13\b)\d+|e\d+|p[57]\d|w\d+)(?: gen \d+)?$|"
                        r"latitude (?:[56]|7[234][5-9]0)|elitebook 8[2-5][05]|"
                        r"pc (?:fixe|mini (?:i\d|ryzen)|portable [gr]tx))")


def salvage(title: str, description: str, fault: str = "", model: str | None = None) -> dict[str, float]:
    """{pièce : ce qu'elle rapporte, vendue seule} dans un PC (du lot entier pour un lot) : mémoire et disque annoncés,
    carte graphique d'une tour. Ne comptent pas : la mémoire soudée, et la pièce en panne (`fault`)."""
    model = (model or model_or_kind(title, description)).lstrip("~")
    if not (base_config(model) or _COMPUTER.match(model)) or _APPLE.match(model) or model.startswith("surface"):
        return {}
    config, broken, units = specs(f"{title} {description[:300]}"), normalize(fault), quantity(title) or 1
    found = {CARD: float((_card_price(model) or (0, 0))[0])}
    if config.ram and _REMOVABLE.match(model):
        found[RAM] = _at(RAM_ALONE, config.ram) * (0.5 if _DDR3.match(model) else 1)
    if config.disk and config.kind == "ssd":
        found[DISK] = _at(DISK_ALONE, config.disk)
    return {part: value * units for part, value in found.items() if value and not _DEVICE[part][0].search(broken)}


def memory_prices() -> str:
    """Les mêmes prix, en clair pour l'IA."""
    ram = ", ".join(f"{size} Go {_at(RAM_ALONE, size)} €" for size in (8, 16, 32))
    small, middle, large = (_at(DISK_ALONE, size) for size in (256, 512, 1000))
    return f"barrette DDR4 {ram} (DDR3 : moitié) ; SSD 256 Go {small} €, 512 Go {middle} €, 1 To {large} €"


# ---------- Réparation ----------

SCREEN, BATTERY, KEYBOARD, DISK, RAM = "écran", "batterie", "clavier", "disque", "mémoire"
CHARGER, POWER, HDMI, STICK, DRIVE = "chargeur", "alimentation", "port HDMI", "joystick", "lecteur"
HINGE, CARD = "charnière", "carte graphique"
PANEL, BACKLIGHT, TCON, BOARD = "dalle", "rétroéclairage", "carte T-con", "carte mère"  # télés et moniteurs
_DEVICE_WORDS = {
    SCREEN: r"ecrans?(?! (?:noir|bleu))|dalle|lcd|vitre(?! arriere)|tactile",  # « écran noir » : pas forcément l'écran
    BATTERY: r"batteries?|accus?",
    KEYBOARD: r"(?<!touche )(?<!touches )(?<!touche de )claviers?",  # une seule touche ne coûte presque rien
    DISK: r"ssd|(?<!lecteur )(?<!lecteur de )disques?(?: durs?)?(?! de jeu)|hdd|nvme",
    RAM: r"ram|barrettes?|memoire(?: vive)?",
    CHARGER: r"chargeurs?|bloc secteur|transfo(?:rmateur)?",
    POWER: r"alim(?:entation)?",
    HDMI: r"hdmi",
    STICK: r"joysticks?|sticks?|drift\w*|joy ?-?cons?",
    DRIVE: r"lecteur(?: (?:de )?disques?| blu ?-?ray| cd| dvd)?|blu ?-?ray",
    HINGE: r"charnieres?",
    CARD: r"cartes? (?:graphiques?|video)|gpu",
}
# « L'écran ne s'allume plus » ne dit rien de la dalle ; « Écran HS Dell » non plus : c'est le moniteur.
_CRACKED = "casse|fissure|fele|brise|abime"
_TV_WORDS = {
    PANEL: rf"dalle|ecrans?(?= (?:\w+ )?(?:{_CRACKED}|hs|h\.s))",
    BACKLIGHT: r"retro ?-?eclairage|backlight|(?:barres?|bandes?|barrettes?|rampes?|rubans?) (?:de |a )?leds?|"
               r"leds?(?= (?:hs|h\.s|grille|mort|a changer))",
    TCON: r"t[ -]?con",
    POWER: r"alim(?:entation)?|power ?board",
    BOARD: r"cartes? mere|main ?board",
}
_MONITOR_WORDS = {**_TV_WORDS, PANEL: rf"dalle|ecrans?(?= (?:\w+ )?(?:{_CRACKED}))"}
_LAPTOP = r"(?:thinkpad|latitude|elitebook|probook|zbook)\b"
_DESKTOP = r"(?:thinkcentre|thinkstation|optiplex|elitedesk|prodesk|precision|pc mini)\b"

# (appareil, {pièce : (bas, haut)}), du plus précis au plus général. Pièces compatibles correctes, montées par vos
# soins. Relevé de décembre 2026 : SOSav et iFixit (téléphones, consoles, Mac), Grosbill, LDLC et eBay (PC), Kaufland et
# Leroy Merlin (batteries Dyson), FlipDeal et leboncoin (mémoire, SSD) ; de janvier 2027 : eBay, leboncoin et Rue du
# Commerce (télés), Kaufland, iPC et eBay (PC portables courants). Un prix absent d'ici reste celui de l'IA.
PARTS: tuple[tuple[re.Pattern[str], dict[str, tuple[int, int]]], ...] = tuple(
    (re.compile("^" + device), prices) for device, prices in (
        (r"iphone (?:x[rs]?|11)\b", {SCREEN: (27, 60), BATTERY: (16, 25)}),
        (r"iphone 1[2-5]\b", {SCREEN: (31, 100), BATTERY: (16, 30)}),
        (r"ipad (?:air [4-6]|pro)\b", {SCREEN: (140, 250)}),
        (r"ipad (?:[5-9]|10)$", {SCREEN: (35, 90)}),
        (r"macbook (?:air|pro) (?:m1|2018|2019|2020)$", {SCREEN: (180, 450), BATTERY: (40, 120), KEYBOARD: (60, 130)}),
        (r"macbook (?:air|pro) (?:m\d|201[5-7])$", {BATTERY: (40, 130)}),
        (r"surface pro [4-7]\b", {SCREEN: (85, 200)}),
        (r"nintendo switch oled", {SCREEN: (125, 170), BATTERY: (18, 40), STICK: (8, 31)}),
        (r"nintendo switch lite", {SCREEN: (45, 70), BATTERY: (18, 40), STICK: (8, 20)}),
        (r"nintendo switch$", {SCREEN: (20, 50), BATTERY: (18, 40), STICK: (8, 31)}),
        (r"steam deck oled", {SCREEN: (100, 130), BATTERY: (60, 80), STICK: (20, 40)}),
        (r"steam deck", {SCREEN: (100, 200), BATTERY: (60, 185), STICK: (20, 40)}),
        (r"ps5", {HDMI: (5, 20), POWER: (45, 80), DRIVE: (60, 140)}),
        (r"ps4", {HDMI: (5, 20), POWER: (45, 95)}),
        (r"dyson v[678]\b", {BATTERY: (30, 50)}),
        (r"dyson v1[01]\b", {BATTERY: (45, 115)}),
        (r"dyson v1[2-5]\b", {BATTERY: (55, 115)}),
        (_LAPTOP, {SCREEN: (50, 120), BATTERY: (30, 85), KEYBOARD: (34, 50), CHARGER: (15, 50), HINGE: (22, 64)}),
        (_DESKTOP, {CHARGER: (15, 50), POWER: (15, 60)}),
        (r"pc portable",
         {SCREEN: (40, 120), BATTERY: (30, 93), KEYBOARD: (34, 50), CHARGER: (15, 50), HINGE: (22, 64)}),
        (r"pc fixe", {POWER: (35, 90)}),
        (r"tv ", {BACKLIGHT: (12, 60), TCON: (20, 45), POWER: (20, 75), BOARD: (27, 88)}),
    ))
_NEW_DISK, _NEW_RAM, _NEW_DDR3 = (25, 72), (35, 80), (15, 40)  # de quoi rendre un PC vendable : 256 à 512 Go, 8 à 16 Go
# Panne plus lourde que la pièce citée, ou inconnue : l'estimation de l'IA peut dépasser le prix de la pièce.
_DEEPER = re.compile(r"\b(?:cartes? mere|oxyd\w*|liquide|eaux?|court.circuit|gpu|puce|chipset|soudure|inconnue?|"
                     r"(?:n'|ne s')allume|demarre (?:pas|plus)|\w*boot\w*|autres?)\b")
MIN_REPAIR = 5  # même un nettoyage demande un peu de matériel

# « sans SSD ni RAM », « problème de batterie », « écran cassé », « batterie ne tient plus » : dit par l'annonce. Une
# pièce citée dans la panne (`[0]`), la même dite cassée ou absente (`[1]`).
_MISSING = (r"\b(?:sans|ni|pas (?:de|d')|manque(?:nt)?(?: juste| seulement)?|(?:probleme|panne|defaut|souci)s?"
            r"(?: de| d'| du| sur| au niveau de)?)(?: |(?<='))(?:l'|(?:la|le|les|un|une|son|sa|ses) )?")
_BROKEN = (r"(?: (?:est|sont|tactile|lcd|oled|interne|externe|gauche|droite?|un peu|tres|totalement|completement|"
           r"legerement)){0,2} (?:hs|h\.s|mort|casse|fissure|brise|fele|defectueu|gonfle|grille|use|manquant|abime|"
           r"a (?:changer|remplacer|prevoir|reparer)|ne (?:fonctionne|marche|tient|charge))")
# Des lignes ou un choc sur l'écran d'une télé : la dalle.
_LINES = (r"\b(?:traits?|lignes?|bandes?) (?:\w+ ){0,2}?(?:verticale?s?|horizontale?s?|noires?|blanche?s?|"
          r"de couleurs?|(?:sur|a|dans) l'ecran)\b|\b(?:impacts?|chocs?) (?:\w+ ){0,2}?(?:l'ecran|la dalle)\b")
_Parts = dict[str, tuple[re.Pattern[str], re.Pattern[str]]]


def _compiled(parts: dict[str, str]) -> _Parts:
    return {part: (re.compile(rf"\b(?:{words})\b"),
                   re.compile(rf"{_MISSING}(?:{words})\b|\b(?:{words}){_BROKEN}" + f"|{_LINES}" * (part == PANEL)))
            for part, words in parts.items()}


_DEVICE, _SCREENS = _compiled(_DEVICE_WORDS), {"tv": _compiled(_TV_WORDS), "ecran": _compiled(_MONITOR_WORDS)}
_TV = re.compile(r"\b(?:tv|teles?|televiseurs?|televisions?)\b")
# « Écran HS Dell » vend un moniteur ; « Écran OK, batterie HS » parle de celui d'un appareil.
_MONITOR = re.compile(r"moniteur\b|ecran (?:hs )?(?:pc|gam\w+|(?:d')?ordi\w*|\d\d|samsung|lg|dell|hp|asus|acer|aoc|"
                      r"iiyama|benq|philips|msi|lenovo|viewsonic)\b")
# Télé qui a le son sans l'image : le plus souvent, ses bandes de LED (Spareka, Underdog, commentreparer.com).
_NO_PICTURE = re.compile(r"\b(?:pas|plus|sans|aucune) (?:d'|de |l')?images?\b|\becran (?:\w+ )?noir\b|"
                         r"\bn'affiche (?:plus|pas|rien)\b")
_SOUND = re.compile(
    r"\b(?:du|le|mais|a|bon|avec) son\b(?! (?:pied|support|socle|carton|emballage|cable|cordon))|"
    r"\bson (?:est |toujours |tres )?(?:ok|fonctionn\w*|marche|present|bon|nickel|parfait|impeccable)\b")
_MUTE = re.compile(r"\b(?:ni|pas|plus|sans|aucun) (?:de |du |le )?son\b")


def _parts_of(title: str, model: str) -> _Parts:
    """Une télé n'a ni clavier, ni batterie ; et « écran » y désigne souvent l'appareil."""
    words = normalize(title)
    kind = model.split()[0] if model else "tv" if _TV.search(words) else "ecran" if _MONITOR.match(words) else ""
    return _SCREENS.get(kind, _DEVICE)


@lru_cache(maxsize=8192)
def stated_fault(title: str, description: str = "") -> str:
    """Pièces que l'annonce dit elle-même cassées ou absentes (« écran, batterie ») ; "" si rien n'est clair."""
    words, model = normalize(f"{title}. {description[:400]}"), model_or_kind(title, description)
    parts = _parts_of(title, model)
    found = [part for part, (_, stated) in parts.items() if affirmed_match(words, stated)
             and (part != CARD or card_of(model))]  # soudée dans un portable : c'est alors la carte mère
    if parts is _SCREENS["tv"] and not found and _NO_PICTURE.search(words) and _SOUND.search(words) \
            and not _MUTE.search(words):
        return f"{BACKLIGHT} (probable)"
    return ", ".join(found)


def _card_price(model: str) -> tuple[int, int] | None:
    """Prix de la carte graphique d'une tour, vendue seule."""
    card = card_of(model)
    return MODELS.get(card) or MODELS.get(f"{card} xt") if card else None


def _price(model: str, part: str) -> tuple[int, int] | None:
    if part in (PANEL, CARD):  # la dalle d'une télé vaut la télé
        return usual_price(model) if part == PANEL else _card_price(model)
    if part in (DISK, RAM) and (base_config(model) or _COMPUTER.match(model)) and not _APPLE.match(model):
        return _NEW_DISK if part == DISK else _NEW_DDR3 if _DDR3.match(model) else _NEW_RAM
    return next((prices[part] for device, prices in PARTS if part in prices and device.match(model)), None)


@lru_cache(maxsize=8192)
def part_prices(title: str, fault: str, description: str = "") -> dict[str, tuple[int, int]]:
    """Pièces citées dans la panne dont le prix est connu pour cet appareil : {pièce : (bas, haut)}."""
    model, words = model_or_kind(title, description), normalize(fault)
    return {part: price for part, (named, _) in _parts_of(title, model).items()
            if named.search(words) and (price := _price(model, part))}


def repair_cost(estimate: float, title: str, fault: str, description: str = "") -> float:
    """Coût des pièces d'une réparation : l'estimation, ramenée dans les vrais prix quand la pièce est connue. « Dalle
    ou rétroéclairage » : l'une des deux, pas leur somme."""
    prices, words = part_prices(title, fault, description).values(), normalize(fault)
    if not prices:
        return max(estimate, MIN_REPAIR)
    lows, highs = zip(*prices, strict=True)
    low, high = (min(lows), max(highs)) if " ou " in words else (sum(lows), sum(highs))
    high *= quantity(title) or 1
    return max(estimate, low) if _DEEPER.search(words) else float(min(max(estimate, low), high))
