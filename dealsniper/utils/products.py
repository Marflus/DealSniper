"""Ce que l'annonce vend vraiment : l'appareil, ou un jeu / une pièce / un accessoire qui le cite.

« The legend of Zelda Echoes of Wisdom NINTENDO Switch » contient « Switch » mais vend un JEU (35 €), pas une console
(250 €) ; « Ventilateur ThinkPad T480 » ne vaut pas un T480. À l'inverse, « MacBook clavier HS », « Dyson batterie à
changer », « PS5 pour pièces détachées » ou « Switch sans joy-con » vendent bien l'appareil : la pièce citée décrit son
état. Se tromper dans un sens fait payer trop cher, dans l'autre fait perdre les meilleures affaires.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .spelling import misspelt
from .text import first_keyword, keywords_pattern, tidy

# Plateformes de jeu : une console se nomme en tête de titre ; un jeu ou un accessoire les cite après.
PLATFORMS = ("nintendo switch", "switch", "ps5", "ps4", "ps3", "ps2", "playstation", "xbox", "wii u", "wii",
             "3ds", "2ds", "nintendo ds", "game boy", "gameboy", "steam deck", "game cube", "gamecube", "psp",
             "ps vita", "super nintendo", "snes", "nes", "nintendo 64", "n64", "megadrive", "mega drive", "dreamcast",
             "sega")
_PLATFORM = keywords_pattern(PLATFORMS)
# Premier mot d'un titre de jeu ou d'accessoire de console (« Manette PS5 », « Jeu Switch Mario »).
GAME_FIRST = {"jeu", "jeux", "game", "games", "manette", "manettes", "cartouche", "cartouches", "amiibo", "volant",
              "steelbook", "boitier", "joy-con", "joycon", "joy-cons", "joycons", "controller", "chargeur", "coque",
              "housse", "etui", "station", "dock", "cable", "carte", "support", "batterie", "sacoche", "skin",
              "protection", "lecteur", "kinect"}
# Accessoire nommé n'importe où dans le titre (« Sony PlayStation 5 DualSense », « Nintendo Switch Joy-Con »).
ACCESSORY_ANYWHERE = ("dualsense", "dualshock", "joy-con", "joy-cons", "joycon", "joycons", "manette", "manettes",
                      "controller", "amiibo", "netzteil", "chargeur", "station d'accueil", "casque", "dock", "housse",
                      "coque", "etui", "sacoche", "support", "protection", "verre trempe", "accessoire", "accessoires",
                      "zubehor")
# Jeux connus : « Nintendo Switch Mario Kart 8 » à 35 € vend le jeu, même si la console est citée en premier.
_GAMES = re.compile(
    r"\b(?:zelda|mario|pokemon|animal crossing|splatoon|smash bros|kirby|luigi|donkey kong|metroid|xenoblade|"
    r"fire emblem|minecraft|just dance|ring fit|fifa|fc ?2\d|ea sports|pes|nba|f1|wwe|ufc|call of duty|cod|"
    r"battlefield|gta|grand theft|red dead|god of war|last of us|uncharted|horizon|gran turismo|spider-?man|"
    r"assassin'?s?|far cry|cyberpunk|elden ring|dark souls|demon'?s souls|hogwarts|harry potter|resident evil|"
    r"final fantasy|diablo|overwatch|witcher|skyrim|fallout|doom|mortal kombat|tekken|street fighter|dragon ball|"
    r"naruto|one piece|sonic|crash|spyro|rayman|lego|persona|monster hunter|forza|halo|gears|rocket league|sims|"
    r"farming simulator|it takes two|ghost of|ratchet|astro bot|returnal|death stranding|metal gear|silent hill|"
    r"batman|star wars|tomb raider|hitman|watch dogs|the crew|need for speed|nfs|wrc|moto ?gp|tony hawk)\b")
# Mots qui peuvent précéder la plateforme dans le titre d'une console (« Lot Nintendo Switch », « En panne PS5 »).
_LEAD_WORDS = {"nintendo", "sony", "microsoft", "valve", "new", "nouvelle", "la", "le", "une", "un", "lot",
               "pack", "console", "vends", "vend", "superbe", "tres", "bon", "etat", "neuve", "neuf",
               "bonjour", "salut", "je", "j'ai", "ma", "mon", "mes", "ta", "a", "vendre", "donne", "cede", "ancienne",
               "bundle", "ensemble", "occasion", "urgent", "belle", "magnifique", "en", "panne", "hs", "pour", "piece",
               "pieces", "reparer", "echange", "de", "salon", "portable", "retro", "edition", "limitee", "limited",
               "collector", "complete", "blanche", "noire", "grise", "bleue", "rouge"}
# Détail que seule une console a dans son titre : « PS4 slim 500 Go 2 manettes », « Switch OLED joy-con blancs ».
_CONSOLE_DETAIL = re.compile(
    r"\b(?:console|oled|lite|slim|fat|digitale?|standard|complete|v[12]|\d{2,4} ?(?:go|gb)|[12] ?(?:to|tb))\b")
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9'-]*")
_BUNDLE_RE = re.compile(r"\+|,|&|\bavec\b|\bet\b|\bw/|\bincl|\bmit\b")

# Titre qui commence par une pièce ou un accessoire : « Chargeur ThinkPad T480 », « Batterie Dyson V10 ».
ACCESSORY_FIRST = {"chargeur", "batterie", "clavier", "coque", "housse", "etui", "dalle", "nappe", "carte",
                   "alimentation", "cable", "adaptateur", "station", "dock", "telecommande", "pied", "support",
                   "brosse", "filtre", "tete", "ventilateur", "charniere", "disque", "ssd", "ram", "memoire",
                   "sacoche", "sac", "piece", "pieces", "accessoire", "kit", "bloc", "palmrest", "capot",
                   "chassis", "dissipateur", "ventilo", "plasturgie", "docking", "vitre", "stylet", "barrette",
                   "pneu", "garde-boue", "embout", "coussinet", "ventouse", "serpilliere", "cache", "facade",
                   "joystick", "helice", "lame", "foret", "cartouche", "toner", "caddy", "socle", "poubelle", "bol",
                   "panier", "couteau", "grip", "lance", "plateau", "ventirad",
                   # boîtes, housses, hubs… y compris dans les annonces étrangères de Vinted (« Custodia », « Caja »)
                   "boite", "carton", "emballage", "caja", "scatola", "verpakking", "custodia", "funda", "case",
                   "cover", "sleeve",
                   "pochette", "hub", "film", "protection", "cargador", "bateria", "topcase", "skin",
                   "placa", "netzteil", "akku", "ladegerat", "tastatur", "teclado", "scheda", "tarjeta", "kabel",
                   "tige", "tube", "bac", "fixation", "bezel", "contour", "onderdeel", "prefiltre", "prefiltres",
                   "filtres", "keyboard", "azerty", "qwerty", "moteur"}
# Pas l'appareil lui-même : accessoire vendu seul, lot, boîte…
NOT_THE_DEVICE = ("seul", "seule", "lot de", "boite vide", "accessoire", "accessoires", "pieces detachees",
                  "compatible", "compatibles")  # « Hub USB-C … Compatible MacBook Air M1 »
# Produits complets dont le titre commence par un mot d'accessoire : « Station de travail HP Z440 » est un PC.
_COMPLETE_RE = re.compile(
    r"\b(?:station de travail|carte (?:graphique|video)|(?:disque dur|ssd|batterie) externe|"
    r"kit (?:home|enceintes?|audio|hifi|main libre|5\.1)|"
    r"station (?:meteo|electrique)|clavier (?:mecanique|gamer|gaming|sans fil|bluetooth)|nuc kit|kit nuc|"
    r"kit raspberry|(?:kit|coffret|bloc) (?:\w+ )?(?:perceuse|visseuse|perforateur|meuleuse|scie|makita|dewalt|"
    r"milwaukee|bosch|ryobi))\b")
# Mots à ignorer en tête : « Lot de 2 batteries ThinkPad », « Paire de Joy-Con », « Vends chargeur Dell ».
_LEADING = {"lot", "de", "d", "vends", "vend", "je", "bonjour", "a", "vendre", "un", "une", "des", "neuf", "neuve",
            "paire"}
_ALONE_RE = re.compile(r"([a-z-]+?)s? seule?s?\b")
_CAMERA_RE = re.compile(
    r"\b(?:canon|nikon|sony|fuji\w*|lumix|panasonic|olympus|leica|pentax|sigma|reflex|hybride|eos)\b")
# Accessoires reconnus à une expression, pas à un seul mot (« caisson de basse » est une enceinte, « boîtier nu Canon »
# un appareil photo). Écran d'un téléphone, d'un portable, d'une console : une pièce ; « Écran PC Dell » : un moniteur.
_PART_RE = re.compile(
    # … mais « Télé barres LED HS », « Moniteur rétroéclairage HS » sont des appareils en panne
    r"^(?!(?:tv|teles?|televisions?|televiseurs?|ecrans?|moniteurs?|pc) )(?:\w+ )?"
    r"(?:boitier (?:de (?:charge|recharge|chargement|protection)|vide|airpods|raspberry|ssd|disque|nvme)|"
    r"caisson etanche|coffret vide|verres? trempes?|chambres? a air|gardes? boue|repose[ -]poignets?|"
    r"(?:barres?|bandes?|rampes?|reglettes?|strips?) (?:de |a )?leds?|t[ -]?con|retro[ -]?eclairage|inverter|"
    r"(?:power|main) ?board|"
    r"lampe (?:de |pour )?(?:video ?)?projecteur|"
    r"mousses? (?:de |pour )?(?:casque|enceinte|micro|bose|sony|qc ?\d+)|"
    r"bracelets? (?:pour |de )?(?:apple watch|montre|galaxy watch|garmin))\b"
    r"|^(?:ecran|lcd|\w+ (?:ecran(?! tactile)|lcd))\b(?!.*\b(?:externe|portable|moniteur|\d+ ?hz|usb|hdmi)\b).*"
    r"\b(?:iphone|galaxy|samsung [asmz]\d{1,2}|redmi|huawei|honor|oneplus|pixel|ipad|switch|steam deck|psp|vita|"
    r"macbook|thinkpad|latitude|elitebook|probook|surface|zenbook|vivobook|ideapad|kindle)\b")


def _stem(word: str) -> str:
    """Pluriel retiré, pour comparer « blanches » et « blanche », « chaussures » et « chaussure »."""
    return word[:-1] if len(word) > 3 and word.endswith(("s", "x")) else word


# ---------- Pièce citée pour décrire l'appareil ----------
_PART_WORDS = "|".join(sorted((re.escape(w) for w in {
    *ACCESSORY_FIRST, *GAME_FIRST, *ACCESSORY_ANYWHERE, "ecran", "lecteur", "touchpad", "trackpad", "haut-parleur",
    "roue", "bouton", "gachette", "stick", "port"}), key=len, reverse=True))
# « clavier HS », « batterie à changer », « joy-con qui drift » : une panne de l'appareil, donc une affaire à réparer.
_FAULTY = re.compile(
    rf"\b(?:{_PART_WORDS})(?:e?s|x)?"
    r"(?: (?:est|sont|un|peu|tres|mere|arriere|avant|gauche|droite?|interne|principale?)){0,2} "
    r"(?:h\.?s|k\.?o|morte?|cassee?|fissuree?|felee?|brisee?|defectueu(?:x|se)|defaillante?|usee?|usagee?|fatiguee?|"
    r"faible|gonflee?|bruyante?|crevee?|abimee?|rayee?|bloquee?|perdue?|manquante?|absente?|drift\w*|qui|"
    r"a (?:changer|remplacer|reparer|revoir|refaire|nettoyer)|en panne|ne|n'|partiellement)s?(?![a-z])")
# « manette incluse », « housse offerte » : fournis avec l'appareil.
_INCLUDED = re.compile(rf"\b(?:{_PART_WORDS})(?:e?s|x)?(?: \w+)? (?:inclus|fourni|offert|compris)(?:e|s|es)?\b")
# « sans joy-con », « sans manettes ni dock » : il manque, l'appareil est quand même vendu.
_WITHOUT = re.compile(rf"\bsans (?:\w+ )?(?:{_PART_WORDS})(?:e?s|x)?(?:,? (?:ni|et|ou) (?:{_PART_WORDS})(?:e?s|x)?)*\b")
# « PS4 2 manettes 3 jeux » : fournis avec la console, nommée avant (mais « PlayStation 5 DualSense »).
_COUNTED = re.compile(
    rf"(\b(?:{'|'.join(PLATFORMS)})\b.*?)(?<!playstation)(?<!switch) (?:[1-9]|une?|deux|trois|plusieurs) "
    r"(?:manettes?|joy-?cons?|jeux?|dualsense|dualshock)\b")
_FOR_PARTS = re.compile(r"\b(?:pour|pr|en|ou) pieces?(?: detachees?)?\b")  # « HS pour pièces détachées » : l'appareil


@lru_cache(maxsize=4096)  # demandé pour le jeu, la pièce, puis les mots d'accessoire
def _what_is_sold(text: str) -> str:
    """Titre normalisé sans les pièces citées pour décrire l'état ou le contenu de l'appareil vendu."""
    words = _WORD_RE.findall(text)
    # « Manette HS PS5 » vend la manette ; « Batterie HS MacBook Pro » vend le MacBook.
    pad_first = bool(words) and words[0] in {"manette", "manettes", "joy-con", "joy-cons", "joycon", "joycons",
                                             "casque", "volant", "dualsense", "dualshock", "controller"}
    for pattern in (_FOR_PARTS, _WITHOUT, _INCLUDED, *(() if pad_first else (_FAULTY,))):
        text = pattern.sub(" ", text)
    while (shorter := _COUNTED.sub(r"\1", text)) != text:  # « 2 manettes 3 jeux » : l'un après l'autre
        text = shorter
    return " ".join(text.split())


def game_or_accessory(title: str) -> str | None:
    """« jeu ou accessoire » si l'annonce vend un jeu / accessoire de console et non la console, sinon None.

    Seulement quand le titre cite une plateforme : une console se nomme en tête (« Nintendo Switch OLED », « PS5
    digital + manette ») ou dit « console » ; quand la plateforme n'arrive qu'après le nom d'un produit, ou que le
    titre commence par « jeu », « manette »…, c'est un jeu ou un accessoire."""
    text = _what_is_sold(tidy(title))
    platform = _PLATFORM.search(text)
    if not platform:
        return None  # pas une plateforme de jeu : rien à dire
    before = _WORD_RE.findall(text[:platform.start()])  # ce qui précède la console (rien pour « Game Boy Color »)
    if re.search(r"(?:\+|\bet|\bavec) (?:\w+ )?console\b", text):
        return None  # « Jeux + console PS3 »
    if next((w for w in before if w not in _LEADING), None) in GAME_FIRST:
        return "jeu ou accessoire"
    bundle = _BUNDLE_RE.search(text)
    head = text[:bundle.start()] if bundle else text  # ce qui est vendu, avant « + manette », « avec 2 jeux »
    if re.search(r"switch (sports|online)\b", text):  # jeu « Nintendo Switch Sports », abonnement Online
        return "jeu ou accessoire"
    if _CONSOLE_DETAIL.search(head) and not re.search(r"\b(?:accessoires?|zubehor|netzteil)\b", head):
        return None
    # « Zelda … Switch », « FIFA 24 PS4 », « Minecraft Nintendo Switch » : un nom de produit avant la plateforme
    names = {w for w in before if w not in _LEAD_WORDS and not w.isdigit()}
    if names or first_keyword(head, list(ACCESSORY_ANYWHERE)) or _GAMES.search(head):
        return "jeu ou accessoire"
    return None


def part_or_accessory(title: str) -> str | None:
    """« pièce ou accessoire » quand le titre vend une pièce détachée ou un accessoire seul
    (« Ventilateur ThinkPad T480 », « Clavier … T480 », « Chargeur seul »), et non l'appareil : sans ce
    signal, l'IA estimait un ventilateur à 6 € au prix d'un ThinkPad réparé (135 €)."""
    text = _what_is_sold(tidy(title))
    words = _WORD_RE.findall(text)
    while words and (words[0] in _LEADING or re.fullmatch(r"x?\d{1,2}x?", words[0])):
        words = words[1:]
    complete = _COMPLETE_RE.search(text)  # « Ventilateur carte graphique GTX 1060 » reste un ventilateur
    if complete and " vide" not in text and (complete.start() == 0 or not words
                                             or _stem(words[0]) not in ACCESSORY_FIRST or words[0] in complete.group()):
        return None
    # « Dyson batterie V10 » aussi ; mais « T480 clavier AZERTY » nomme déjà l'appareil avant.
    first = words[:2] if words and words[0].isalpha() else words[:1]
    stems = {w for word in first for w in (word, _stem(word))}  # « batteries » → « batterie »
    # « Chargeur seul », « manette seule » ; mais « PC seul » ou « machine seule » vendent bien l'appareil
    alone = any(m.group(1) in ACCESSORY_FIRST or m.group(1) in GAME_FIRST for m in _ALONE_RE.finditer(text)
                if not (m.group(1) == "boitier" and _CAMERA_RE.search(text)))
    if ACCESSORY_FIRST.intersection(stems) or alone or _PART_RE.search(text) \
            or first_keyword(text, ["pieces detachees", "piece detachee"]):
        return "pièce ou accessoire"
    return None


@lru_cache(maxsize=16384)
def accessory_kind(title: str) -> str | None:
    """« jeu ou accessoire », « pièce ou accessoire », ou None si l'annonce vend l'appareil lui-même."""
    return game_or_accessory(title) or part_or_accessory(title)


# Jamais un produit complet à eux seuls, contrairement à un clavier, un SSD ou un chargeur.
_ONLY_FOR_A_DEVICE = {"housse", "coque", "etui", "pochette", "sleeve", "cover", "skin", "film", "protection", "vitre",
                      "verre", "boite", "ecran", "sacoche", "stylet", "nappe", "charniere", "palmrest", "capot",
                      "cache", "coussinet", "mousse", "embout", "pneu", "garde-boue", "chambre", "bracelet", "facade",
                      "dalle"}
_ACCESSORY_WORDS = {_stem(w).replace("-", "")
                    for w in (*ACCESSORY_FIRST, *GAME_FIRST, *ACCESSORY_ANYWHERE, *_ONLY_FOR_A_DEVICE)}


@lru_cache(maxsize=16384)
def accessory_words(text: str) -> frozenset[str]:
    """Mots de pièce ou d'accessoire réellement vendus par un titre, ou visés par une recherche (« sans batterie » et
    « clavier HS » n'en vendent pas)."""
    words = {_stem(w).replace("-", "") for w in _WORD_RE.findall(_what_is_sold(tidy(text)))}
    return frozenset(words & _ACCESSORY_WORDS)


def only_for_a_device(title: str) -> bool:
    """« Housse Kindle », « Pneu trottinette Xiaomi » : n'existe que pour l'appareil cité."""
    return bool(accessory_words(title) & _ONLY_FOR_A_DEVICE)


# « taille » : Vinted ajoute « Taille : » à presque tout, ce mot seul ne dit rien de la recherche.
_QUERY_STOPWORDS = {"de", "du", "des", "la", "le", "les", "et", "avec", "sans", "pour", "en", "a", "au", "aux",
                    "un", "une", "d", "l", "ou", "sur", "taille", "pointure", "t"}


_CONDITIONS = {"parts": " (pour pièces)", "used": " (occasion)"}


def search_name(query: str, condition: str | None = None) -> str:
    """Nom d'une recherche, quelle que soit la casse, avec l'état demandé à eBay : « thinkpad (pour pièces) »."""
    return " ".join(query.lower().split()) + _CONDITIONS.get(condition or "", "")


def query_words(query: str) -> list[str]:
    """Mots significatifs d'une recherche (« chaussures blanches taille 43 » → chaussure, blanche, taille, 43)."""
    words = [w.strip("'-") for w in _WORD_RE.findall(tidy(query))]
    return [_stem(w) for w in words if w and w not in _QUERY_STOPWORDS]


@lru_cache(maxsize=4096)
def _tokens(text: str) -> tuple[str, ...]:
    """Mots du texte (« mini-pc » en compte deux), plus les mots voisins collés : « mac book » → « macbook »,
    « joy-con » → « joycon »."""
    tokens = [t for w in _WORD_RE.findall(tidy(text)) for t in w.strip("'").split("-") if t]
    return (*tokens, *(a + b for a, b in zip(tokens, tokens[1:], strict=False)))


def matches_query(text: str, words: list[str]) -> bool:
    """Vrai si le texte contient assez de mots de la recherche : un seul pour une recherche d'un ou deux mots,
    la moitié au moins à partir de trois (« macbook air m1 » : « iPad Air » ne suffit plus).
    Début de mot dans les deux sens (« t480 » trouve « t480s », « blanche » trouve « blanc ») ; mots collés
    aussi (« Mac Book » compte pour « macbook »), et une faute dans un mot long (« trotinette »)."""
    if not words:
        return True
    tokens = _tokens(text)

    def found(word: str) -> bool:
        word = word.replace("-", "")
        return any(t.startswith(word) or (len(t) >= 4 and word.startswith(t)) or misspelt(t, word) for t in tokens)

    needed = 1 if len(words) < 3 else -(-len(words) // 2)
    return sum(found(w) for w in words) >= needed


_TITLE_NOISE = _QUERY_STOPWORDS | {"vends", "vend", "vendre", "tres", "bon", "etat", "parfait", "comme", "neuf",
                                   "neuve"}


def same_title(a: str, b: str, share: float = 0.6) -> bool:
    """Vrai si deux titres disent la même chose : au moins 60 % de mots communs (« Lenovo ThinkPad T480 i5 8Go » et
    « ThinkPad T480 i5 8 Go »), et non deux annonces différentes d'un même modèle."""
    def words(title: str) -> set[str]:
        text = re.sub(r"(\d)\s+(go|gb|to|tb|ko|mah|w|cm|mm)\b", r"\1\2", tidy(title))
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


def query_variants(query: str) -> list[str]:
    """Variantes d'une recherche ; la syntaxe eBay « thinkpad (t480,t490) » en donne deux."""
    group = re.search(r"\(([^)]*)\)", query)
    if not group:
        return [query]
    rest = query[:group.start()] + " " + query[group.end():]
    return [f"{rest} {choice}" for choice in group.group(1).split(",") if choice.strip()]


def query_alternatives(query: str) -> list[list[str]]:
    """Mots de chaque variante d'une recherche."""
    return [words for variant in query_variants(query) if (words := query_words(variant))]


def matches_all(text: str, words: list[str]) -> bool:
    """Vrai si tous les mots de la recherche sont dans le texte (début de mot : « t480 » trouve « t480s »), à une
    faute près dans un mot long."""
    tokens = _tokens(text)
    return bool(words) and all(any(t.startswith(w) or misspelt(t, w) for t in tokens)
                               for w in (word.replace("-", "") for word in words))
