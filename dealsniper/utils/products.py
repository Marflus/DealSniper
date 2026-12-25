"""Ce que l'annonce vend vraiment : la console, ou un jeu / accessoire qui la cite.

« The legend of Zelda Echoes of Wisdom NINTENDO Switch » contient « Switch » mais vend un JEU (35 €),
pas une console (250 €). Sans cette distinction, la cote et l'IA prennent le prix de la console.
Règle, seulement quand le titre cite une plateforme de jeu : le titre d'une console commence par elle
(« Nintendo Switch OLED », « PS5 digital + manette ») ou dit « console » ; quand la plateforme n'arrive
qu'après le nom d'un produit, ou que le titre commence par « jeu », « manette »…, c'est un jeu ou un
accessoire.
"""

from __future__ import annotations

import re

from .text import _keyword_pattern, first_keyword, normalize

# Plateformes de jeu : une console se nomme en tête de titre ; un jeu ou un accessoire les cite après.
PLATFORMS = ("nintendo switch", "switch", "ps5", "ps4", "ps3", "ps2", "playstation", "xbox", "wii u", "wii",
             "3ds", "2ds", "nintendo ds", "game boy", "gameboy", "steam deck", "game cube", "gamecube")
# Premier mot d'un titre de jeu ou d'accessoire de console (« Manette PS5 », « Jeu Switch Mario »).
GAME_FIRST = {"jeu", "jeux", "game", "games", "manette", "manettes", "cartouche", "cartouches", "amiibo", "volant",
              "steelbook", "boitier", "joy-con", "joycon", "joy-cons", "controller", "chargeur", "coque", "housse",
              "etui", "station", "dock", "cable", "carte", "support", "batterie", "sacoche", "skin", "protection"}
# Mots qui peuvent précéder la plateforme dans le titre d'une console (« Lot Nintendo Switch »…).
_LEAD_WORDS = {"nintendo", "sony", "microsoft", "valve", "new", "nouvelle", "la", "le", "une", "un", "lot",
               "pack", "console", "vends", "vend", "superbe", "tres", "bon", "etat", "neuve", "neuf",
               "bonjour", "salut", "je", "j'ai", "ma", "mon", "mes", "ta", "a", "vendre", "donne", "cede", "ancienne"}
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9'-]*")
# Accessoire nommé n'importe où dans le titre (« Sony PlayStation 5 DualSense », « Nintendo Switch Joy-Con »),
# sauf après « + » / « avec » : « PS5 + manette » vend la console avec sa manette.
ACCESSORY_ANYWHERE = ("dualsense", "dualshock", "joy-con", "joy-cons", "joycon", "joycons", "manette", "manettes",
                      "controller", "amiibo", "netzteil", "chargeur", "station d'accueil", "casque",
                      "accessoire", "accessoires", "zubehor")
_BUNDLE_RE = re.compile(r"\+|\bavec\b|\bet\b|\bw/|\bincl|\bmit\b")


def game_or_accessory(title: str) -> str | None:
    """« jeu ou accessoire » si l'annonce vend un jeu / accessoire de console et non la console, sinon None."""
    text = normalize(title)
    starts = [m.start() for p in PLATFORMS if (pattern := _keyword_pattern(p)) and (m := pattern.search(text))]
    if not starts:
        return None  # pas une plateforme de jeu : rien à dire
    bundle = _BUNDLE_RE.search(text)
    head = text[:bundle.start()] if bundle else text  # ce qui est vendu, avant « + manette », « avec 2 jeux »
    if first_keyword(head, list(ACCESSORY_ANYWHERE)) and not first_keyword(head, ["console"]):
        return "jeu ou accessoire"
    if re.search(r"switch (sports|online)\b", text):  # jeu « Nintendo Switch Sports », abonnement Online
        return "jeu ou accessoire"
    if min(starts) == 0:
        return None  # le titre commence par la plateforme : c'est la console (« Game Boy Color », « PS5 »)
    words = _WORD_RE.findall(text)
    if words and words[0] in GAME_FIRST:
        return "jeu ou accessoire"
    if first_keyword(text, ["console"]):
        return None
    before = [w for w in _WORD_RE.findall(text[:min(starts)]) if w not in _LEAD_WORDS]
    # « Zelda … Switch », « FIFA 24 PS4 », « Minecraft Nintendo Switch » : un nom de produit avant la plateforme
    return "jeu ou accessoire" if before else None


# Pas l'appareil lui-même : accessoire vendu seul, lot, boîte…
NOT_THE_DEVICE = ("seul", "seule", "lot de", "boite vide", "accessoire", "accessoires", "pieces detachees",
                  "compatible", "compatibles")  # « Hub USB-C … Compatible MacBook Air M1 »
# Titre qui commence par une pièce ou un accessoire : « Chargeur ThinkPad T480 », « Batterie Dyson V10 ».
ACCESSORY_FIRST = {"chargeur", "batterie", "clavier", "coque", "housse", "etui", "dalle", "nappe", "carte",
                   "alimentation", "cable", "adaptateur", "station", "dock", "telecommande", "pied", "support",
                   "brosse", "filtre", "tete", "ventilateur", "charniere", "disque", "ssd", "ram", "memoire",
                   "sacoche", "sac", "piece", "pieces", "accessoire", "kit", "bloc", "palmrest", "capot",
                   "chassis", "dissipateur", "ventilo", "plasturgie", "docking",
                   # boîtes, housses, hubs… y compris dans les annonces étrangères de Vinted (« Custodia », « Caja »)
                   "boite", "caja", "scatola", "verpakking", "custodia", "funda", "case", "cover", "sleeve",
                   "pochette", "hub", "film", "protection", "cargador", "bateria", "topcase", "skin",
                   "placa", "netzteil", "akku", "ladegerat", "tastatur", "teclado", "scheda", "tarjeta", "kabel",
                   "tige", "tube", "bac", "fixation", "bezel", "contour", "onderdeel", "prefiltre", "prefiltres",
                   "filtres", "keyboard", "azerty", "qwerty", "moteur"}
# Produits complets dont le titre commence par un mot d'accessoire : « Station de travail HP Z440 » est un PC.
_COMPLETE_RE = re.compile(
    r"\b(?:station de travail|carte (?:graphique|video)|(?:disque dur|ssd|batterie) externe|"
    r"station (?:meteo|electrique)|clavier (?:mecanique|gamer|gaming|sans fil|bluetooth)|nuc kit|kit nuc|"
    r"kit raspberry|(?:kit|coffret|bloc) (?:\w+ )?(?:perceuse|visseuse|perforateur|meuleuse|scie|makita|dewalt|"
    r"milwaukee|bosch|ryobi))\b")
# Mots à ignorer en tête : « Lot de 2 batteries ThinkPad », « Vends chargeur Dell ».
_LEADING = {"lot", "de", "d", "vends", "vend", "je", "bonjour", "a", "vendre", "un", "une", "des", "neuf", "neuve"}
_ALONE_RE = re.compile(r"([a-z-]+?)s? seule?s?\b")


def part_or_accessory(title: str) -> str | None:
    """« pièce ou accessoire » quand le titre vend une pièce détachée ou un accessoire seul
    (« Ventilateur ThinkPad T480 », « Clavier … T480 », « Chargeur seul »), et non l'appareil : sans ce
    signal, l'IA estimait un ventilateur à 6 € au prix d'un ThinkPad réparé (135 €)."""
    text = normalize(title)
    if _COMPLETE_RE.search(text):
        return None
    words = _WORD_RE.findall(text)
    while words and (words[0] in _LEADING or re.fullmatch(r"x?\d{1,2}x?", words[0])):
        words = words[1:]
    first = {w for word in words[:2] for w in (word, _stem(word))}  # « batteries » → « batterie »
    # « Chargeur seul », « manette seule » ; mais « PC seul » ou « machine seule » vendent bien l'appareil
    alone = any(m.group(1) in ACCESSORY_FIRST or m.group(1) in GAME_FIRST for m in _ALONE_RE.finditer(text))
    if ACCESSORY_FIRST.intersection(first) or alone or first_keyword(text, ["pieces detachees", "piece detachee"]):
        return "pièce ou accessoire"
    return None


# « taille » : Vinted ajoute « Taille : » à presque tout, ce mot seul ne dit rien de la recherche.
_QUERY_STOPWORDS = {"de", "du", "des", "la", "le", "les", "et", "avec", "sans", "pour", "en", "a", "au", "aux",
                    "un", "une", "d", "l", "ou", "sur", "taille", "pointure", "t"}


def query_words(query: str) -> list[str]:
    """Mots significatifs d'une recherche (« chaussures blanches taille 43 » → chaussure, blanche, taille, 43)."""
    words = [w.strip("'-") for w in _WORD_RE.findall(normalize(query))]
    return [_stem(w) for w in words if w and w not in _QUERY_STOPWORDS]


def _stem(word: str) -> str:
    """Pluriel retiré, pour comparer « blanches » et « blanche », « chaussures » et « chaussure »."""
    return word[:-1] if len(word) > 3 and word.endswith(("s", "x")) else word


def matches_query(text: str, words: list[str]) -> bool:
    """Vrai si le texte contient assez de mots de la recherche : un seul pour une recherche d'un ou deux mots,
    la moitié au moins à partir de trois (« macbook air m1 » : « iPad Air » ne suffit plus).
    Début de mot dans les deux sens (« t480 » trouve « t480s », « blanche » trouve « blanc ») ; mots collés
    aussi (« Mac Book » compte pour « macbook »)."""
    if not words:
        return True
    tokens = [t for t in (w.strip("'-") for w in _WORD_RE.findall(normalize(text))) if t]
    tokens += [a + b for a, b in zip(tokens, tokens[1:], strict=False)]  # « mac book » → « macbook »

    def found(word: str) -> bool:
        return any(t.startswith(word) or (len(t) >= 4 and word.startswith(t)) for t in tokens)

    needed = 1 if len(words) < 3 else -(-len(words) // 2)
    return sum(found(w) for w in words) >= needed


_TITLE_NOISE = _QUERY_STOPWORDS | {"vends", "vend", "vendre", "tres", "bon", "etat", "parfait", "comme", "neuf",
                                   "neuve"}


def same_title(a: str, b: str, share: float = 0.6) -> bool:
    """Vrai si deux titres disent la même chose : au moins 60 % de mots communs (« Lenovo ThinkPad T480 i5 8Go » et
    « ThinkPad T480 i5 8 Go »), et non deux annonces différentes d'un même modèle."""
    def words(title: str) -> set[str]:
        text = re.sub(r"(\d)\s+(go|gb|to|tb|ko|mah|w|cm|mm)\b", r"\1\2", normalize(title))
        return {w for w in re.findall(r"[a-z0-9]+", text) if w not in _TITLE_NOISE}

    left, right = words(a), words(b)
    if not left or not right:
        return False
    return len(left & right) / len(left | right) >= share


def same_model(wanted: str, found: str) -> bool:
    """Vrai si le modèle trouvé est celui cherché ou l'une de ses variantes : « ps5 » accepte « ps5 digital »,
    « thinkpad t480 » accepte « thinkpad t480s » mais pas « thinkpad l480 » ; un titre moins précis que la recherche
    (« steam deck » pour « steam deck oled ») est gardé."""
    short, long = sorted((wanted, found), key=len)
    return long.startswith(short) and not long[len(short):len(short) + 1].isdigit()


def query_alternatives(query: str) -> list[list[str]]:
    """Mots de chaque variante d'une recherche ; la syntaxe eBay « thinkpad (t480,t490) » en donne deux."""
    group = re.search(r"\(([^)]*)\)", query)
    if not group:
        return [words] if (words := query_words(query)) else []
    rest = query[:group.start()] + " " + query[group.end():]
    found = [query_words(f"{rest} {choice}") for choice in group.group(1).split(",") if choice.strip()]
    return [words for words in found if words]


def matches_all(text: str, words: list[str]) -> bool:
    """Vrai si tous les mots de la recherche sont dans le texte (début de mot : « t480 » trouve « t480s »)."""
    tokens = [t for t in (w.strip("'-") for w in _WORD_RE.findall(normalize(text))) if t]
    tokens += [a + b for a, b in zip(tokens, tokens[1:], strict=False)]
    return bool(words) and all(any(t.startswith(w) for t in tokens) for w in words)
