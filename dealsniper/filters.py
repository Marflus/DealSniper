"""Filtre gratuit (aucun appel à Claude).

Rejette, dans l'ordre : déjà vendue / réservée, annonce d'acheteur, réparation ou location, jeu, pièce ou accessoire
vendu seul, hors catégorie, hors de France, mot-clé exclu, appareil verrouillé, hors budget ou prix suspect, absence de
signal si exigé.

Ce que vous cherchez compte autant que les catégories : une annonce visée par l'une de vos recherches est gardée même
si aucune catégorie ne la couvre, avec le prix max de cette recherche.

Un mot-clé ne suffit pas à lui seul, son contexte compte : « aucune trace d'oxydation », « modèle très
recherché », « acheté neuf en 2021 », « vendu avec chargeur » sont de bonnes annonces, pas des rejets.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import unicodedata
from typing import Any

from .catalog import known_model, search_targets
from .models import UNKNOWN_SHIPPING_SITES, Ad
from .reference import reference_price
from .utils.location import foreign_country, is_overseas
from .utils.prices import has_foreign_currency
from .utils.products import (
    accessory_kind,
    accessory_words,
    matches_query,
    only_for_a_device,
    query_words,
    same_model,
)
from .utils.text import affirmed_keyword, affirmed_match, first_keyword, keyword_spans, normalize, tidy

BRAND_SIGNAL = "marque recherchée :"
SHIP_UNKNOWN = "livraison à vérifier"  # Facebook avec « livrable obligatoire » : envoi non précisé
NOT_THE_DEVICE = {"jeu ou accessoire": "pas la console elle-même", "pièce ou accessoire": "pas l'appareil complet"}

log = logging.getLogger(__name__)

# À partir de cette part du prix de l'appareil, c'est lui : « Nintendo Switch Animal Crossing » à 90 € est la console.
# Plus haut pour une pièce : un écran ou un clavier d'origine peut coûter la moitié de l'appareil.
LIKE_THE_DEVICE = {"jeu ou accessoire": 0.5, "pièce ou accessoire": 0.75}

RULES_VERSION = 6  # à augmenter quand les règles du filtre changent : les annonces écartées sont réexaminées une fois


def criteria_id(config: dict[str, Any]) -> str:
    """Empreinte courte de tout ce qui peut faire écarter une annonce. Une annonce écartée n'est réexaminée que si elle
    ne l'a pas encore été avec ces critères (réglages modifiés, règles améliorées, écartée par une autre recherche)."""
    sites = {name: [(s.get("query"), s.get("max_price")) for s in (site or {}).get("searches") or []]
             for name, site in (config.get("sites") or {}).items()}
    analyzer = config.get("analyzer") or {}
    parts = [RULES_VERSION, sites, analyzer.get("market_min_margin"),
             *(config.get(key) for key in ("filters", "categories", "location", "searches", "watchlist", "fees"))]
    return hashlib.blake2s(json.dumps(parts, sort_keys=True, default=str).encode(), digest_size=4).hexdigest()


# Mots-clés de catégorie qui désignent aussi tout autre chose : ils ne comptent qu'à côté d'un mot d'informatique
# (« Chaussures Adidas Predator », « Puma Nitro », « Légion étrangère », « aspirateur qui aspire bien »).
_NEEDS_CONTEXT = {"predator", "nitro", "aspire", "omen", "legion", "rog", "tiny"}
_PC_CONTEXT = re.compile(
    r"(?<![a-z0-9])(?:acer|asus|lenovo|hp|dell|pc|portable|laptop|ordi|ordinateur|gamer|gaming|intel|core|i[3579]|"
    r"ryzen|rtx|gtx|geforce|ssd|ram|ecran|moniteur|windows|helios|triton|strix|thinkcentre|m\d{2,3}[a-z]?|"
    r"\d+ ?(?:go|gb|to|hz|pouces))(?![a-z])")
# Mot-clé → ce qui montre que l'annonce vend autre chose que l'appareil (« Meuble TV », « Écran solaire »).
_OTHER_THINGS = {
    "tv": r"meubles?|bancs?|tables?|buffet|etagere|commode|console tv|colonne|consoles? tv",
    "television": r"meubles?|bancs?|tables?|buffet|etagere",
    "ecran": r"solaire|spf ?\d*|total|cheminee|pare-?feu|anti-?bruit|protege|protections?|tissu|projection",
    "switch": r"reseau|ethernet|gigabit|\d+ ports?|kvm|poe|rj45|cisco|netgear|tp-?link|d-?link|zyxel|ubiquiti|"
              r"hdmi \d|peritel|cherry|gateron|mecaniques?",
    "marshall": r"pat'? ?patrouille|paw patrol|peluche|deguisement|figurine|pompier",
}
# « Support mural TV », « Télécommande TV LG » : l'accessoire d'un écran, pas l'écran (« TV + support mural » reste).
_SCREENS = {"tv", "television", "televiseur", "ecran", "moniteur", "oled", "qled"}
_SCREEN_EXTRA = re.compile(r"(?:supports?|bras|pieds?|fixations?|telecommandes?|antennes?|housses?|decodeur|cables?)"
                           r"(?![a-z0-9])")
# « Nintendo Switch OLED », « iPhone 12 écran cassé » : l'écran d'un autre appareil, pas un téléviseur.
_HAS_A_SCREEN = re.compile(r"^(?:iphone|ipad|galaxy|google pixel|redmi|oneplus|macbook|imac|thinkpad|latitude|"
                           r"elitebook|probook|zbook|surface|nintendo|steam deck|ps vita|apple watch|gopro|garmin|"
                           r"rog ally|legion go)")
# « Livre Raspberry Pi », « Robe Bose taille M » : ni l'un ni l'autre ne s'allume.
_NOT_A_DEVICE = re.compile(
    r"(?:(?:vends?|lot|de|un|une|\d+) )*(?:livres?|romans?|mangas?|bd|magazines?|revues?|manuels?|notices?|dvd|"
    r"vinyles?|posters?|affiches?|figurines?|peluches?|puzzles?|robes?|jupes?|t-?shirts?|tee-?shirts?|polos?|pulls?|gilets?|"
    r"sweats?|vestes?|manteaux?|blousons?|pantalons?|jeans?|shorts?|chemises?|chaussures?|baskets?|bottes?|sandales?|"
    r"casquettes?|bonnets?|echarpes?|ceintures?|stickers?|autocollants?|mugs?|tasses?|porte-?cles?|parfums?)"
    r"(?![a-z0-9])")
_OTHER_RES = {k: re.compile(rf"(?<![a-z0-9])(?:{v})(?![a-z0-9])") for k, v in _OTHER_THINGS.items()}


def _means_something_else(keyword: str, text: str) -> bool:
    """Vrai si ce mot-clé de catégorie désigne ici autre chose que l'appareil recherché."""
    kw = normalize(keyword)
    if kw in _NEEDS_CONTEXT:
        return _PC_CONTEXT.search(text.replace(kw, " ", 1)) is None
    if kw in _SCREENS and (_SCREEN_EXTRA.match(text) or _HAS_A_SCREEN.match(known_model(text) or "")):
        return True
    thing = _NOT_A_DEVICE.match(text)
    if thing and kw not in thing.group():  # sauf si c'est justement ce que vise la catégorie
        return True
    other = _OTHER_RES.get(kw)
    return bool(other and other.search(text)) and not (kw == "switch" and "nintendo" in text)


def categorize(ad: Ad, categories: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Catégorie de l'annonce, d'après son titre, puis son modèle (« Lenovo T480 » est un ThinkPad, « HP 840 G5 » un
    EliteBook), puis sa description, qui cite souvent d'autres modèles."""
    title, model = tidy(ad.title), ad.model or ""
    family = " ".join(w for w in model.split() if not any(c.isdigit() for c in w))  # « elitedesk mini »
    for text in (title, f"{model} | {family}", normalize(ad.description[:300])):
        for cat in categories:
            keywords = cat.get("keywords") or []
            if first_keyword(text, keywords) and any(
                    not _means_something_else(kw, title) for kw in keywords if first_keyword(text, [kw])):
                return cat
    return None


def all_searches(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Recherches communes et propres à chaque site activé."""
    searches = list(config.get("searches") or [])
    for site in (config.get("sites") or {}).values():
        if (site or {}).get("enabled", True):
            searches += (site or {}).get("searches") or []
    return [s for s in searches if s.get("query")]


def wanted_search(title: str, config: dict[str, Any], model: str | None = None) -> dict[str, Any] | None:
    """La plus précise de vos recherches qui vise ce titre (ou ce modèle, lu dans la description), sinon None."""
    found = [s for s in all_searches(config) if search_targets(str(s["query"]), title, model)]
    return max(found, key=lambda s: len(query_words(str(s["query"]))), default=None)


def search_budget(ad: Ad, config: dict[str, Any]) -> float | None:
    """Prix max le plus haut des recherches configurées qui visent ce modèle (« macbook air m1 ≤ 380 € »), sinon
    None. Un prix choisi pour un modèle précis passe avant le budget, plus général, de sa catégorie."""
    return max((float(s["max_price"]) for s in all_searches(config)
                if s.get("max_price") is not None and search_targets(str(s["query"]), ad.title, ad.model)),
               default=None)


def accessory_of(ad: Ad, config: dict[str, Any], search: dict[str, Any] | None = None) -> str | None:
    """« jeu ou accessoire » / « pièce ou accessoire » quand l'annonce vend autre chose que l'appareil qu'elle cite.

    Le prix départage les titres ambigus : « Nintendo Switch Animal Crossing » à 180 € est la console. Un accessoire qui
    ne cite aucun appareil connu (« Clavier Logitech MX Keys ») est un produit comme un autre."""
    kind = accessory_kind(ad.title)
    if not kind:
        return None
    model = known_model(ad.title)
    low, _ = (reference_price(model, config) if model else None) or (0, 0)
    if low and ad.price is not None and ad.price_mode != "enchere" and ad.price >= LIKE_THE_DEVICE[kind] * low:
        return None
    if kind.startswith("pièce") and not model:
        title = tidy(ad.title)
        named = any(first_keyword(title, cat.get("keywords") or []) for cat in config["categories"])
        if not named and not (search and only_for_a_device(ad.title)):
            return None
    return kind


def asked_for(title: str, config: dict[str, Any]) -> bool:
    """Une de vos recherches vise-t-elle ce jeu, cette pièce ou cet accessoire (« manette ps5 », « ssd 1 to ») ?"""
    words = accessory_words(title)
    return any((accessory_kind(query) or accessory_words(query) & words) and matches_query(title, query_words(query))
               for query in (str(s["query"]) for s in all_searches(config)))


def location_problem(ad: Ad, location_cfg: dict[str, Any]) -> str | None:
    """Raison de rejet liée à la localisation, ou None si l'annonce est en France."""
    if not location_cfg.get("france_only", True):
        return None
    text = f"{ad.title} {ad.description} {ad.location or ''}"
    country = foreign_country(text)
    if country:
        return f"hors de France ({country})"
    if has_foreign_currency(text):
        return "hors de France (devise étrangère)"
    if location_cfg.get("exclude_overseas", True) and is_overseas(f"{ad.location or ''} {ad.description}"):
        return "hors de France métropolitaine (DOM-TOM)"
    return None


# « Vendu avec chargeur », « Vendu pour pièces » (titre), « réservé aux bricoleurs » : l'annonce est toujours en vente.
_SOLD_DESCRIBES = {"avec", "pour", "sans", "en", "comme", "car", "suite", "cause", "tel", "telle", "hs", "complet",
                   "complete", "seul", "seule", "par", "dans", "au", "aux", "neuf", "neuve"}
# « Modèle plus disponible en magasin », « est réservé aux pros » : on ne parle pas de cette annonce.
_NOT_THIS_AD = re.compile(r"\s*(?:en magasins?|en boutiques?|dans le commerce|a la vente|a l'achat|chez|en neuf|neufs?|"
                          r"sur le (?:site|marche)|nulle part|partout|aux)(?![a-z])")


def sold_problem(ad: Ad, filters: dict[str, Any]) -> str | None:
    """Annonce déjà vendue, réservée ou en cours d'achat (indiqué par le site, le titre ou la description)."""
    if not ad.available:
        return "déjà vendue ou réservée"
    title = re.sub(r"[^a-z0-9' ]+", " ", normalize(ad.title)).split()
    describes = len(title) > 1 and title[1] in _SOLD_DESCRIBES
    edges = " ".join(([] if describes else title[:1]) + title[-1:])  # « vendu pour pièces » ne doit pas compter
    kw = first_keyword(edges, filters.get("sold_title_keywords"))
    if kw:
        return f"déjà vendue ou réservée ({kw})"
    text = normalize(ad.description)
    phrases = filters.get("sold_phrases")
    if first_keyword(text, phrases):
        for kw in phrases or []:
            if any(not _NOT_THIS_AD.match(text, end) for _, end in keyword_spans(text, kw)):
                return f"déjà vendue ou réservée ({kw})"
    return None


# « acheté neuf », « modèle recherchée » : participes (avec accent), qui décrivent l'objet vendu.
_PARTICIPLE_RE = re.compile(r"(?<![a-zà-ÿ])(?:r?achet|recherch)é(?:e|s|es)?(?![a-zà-ÿ])", re.IGNORECASE)
_UNACCENTED_RE = re.compile(  # les mêmes, écrits sans accent
    r"(?<![a-z])(?:(?:tres|plus|peu|assez|ultra|super|hyper|fort|bien|modele|et|si) recherche(?:e|s|es)?"
    r"|achete(?:e|s|es)? (?=neuf|neuve|en (?:19|20)\d\d|chez|il y a|le \d|\d+ ?(?:€|euro|eur)|recemment|l'an))")


def buyer_ad(title: str, keywords: list[str] | None) -> str | None:
    """Mot d'acheteur du titre (« Recherche PS5 », « J'achète vos MacBook »), sans confondre avec un objet
    « très recherché » ou « acheté neuf en 2021 »."""
    raw = unicodedata.normalize("NFC", title).strip()
    first = _PARTICIPLE_RE.match(raw)
    if not (first and first.group().lower().startswith("recherché")):  # « Recherché : PS5 » reste un acheteur
        raw = _PARTICIPLE_RE.sub(" ", raw)
    return first_keyword(_UNACCENTED_RE.sub(" ", normalize(raw)), keywords)


# « Réparation iPhone toutes marques », « Location PS5 » : un service, pas un objet à vendre.
_SERVICE_RE = re.compile(
    r"(?:(?:je|on) repar(?:e|ons)|reparations?|depannages?|deblocages?|desimlockages?|formatage|(?:je )?loue|"
    r"locations?|a louer|recuperation (?:de |des )?donnees|installation (?:de )?windows)(?![a-z])"
    r"|.*(?<![a-z])(?:a louer|en location)(?![a-z])")
# « Réparation à prévoir », « Réparation ou pièces » : un appareil en panne, bien à vendre.
_TO_REPAIR_RE = re.compile(
    r"reparations? (?:a|ou|et|pour|necessaires?|faciles?|simples?|possibles?|legeres?|mineures?|requises?|recentes?|"
    r"obligatoires?|faites?|effectuees?|urgentes?)(?![a-z])"
    r"|(?<![a-z])(?:a (?:prevoir|faire|effectuer)|pour pieces?|hs|en panne|cassee?s?|fissuree?s?)(?![a-z])")


def service_ad(title: str) -> bool:
    """Réparation, dépannage ou location proposés : rien à acheter."""
    text = re.sub(r"[^a-z0-9' ]+", " ", normalize(title)).strip()
    return _SERVICE_RE.match(text) is not None and _TO_REPAIR_RE.search(text) is None


# Compte, BIOS ou gestion d'entreprise encore actifs : sans le vendeur, l'appareil ne vaut que ses pièces.
# « Bloqué sur le BIOS » n'en est pas un : l'ordinateur ne trouve plus son disque.
_LOCK = r"(?:bloque|verrouille|lock|locke)(?:e|s|es)?"
_CLOUD = r"(?:i-? ?cloud|frp|mdm|apple id|compte (?:apple|i-? ?cloud|google|samsung|xiaomi|mi)|google|activation)"
_BIOS = r"(?:bios|efi|uefi)"
_SMALL = r"(?:(?:par|avec|le|la|un|du|de|compte|code|mot de passe|est|encore|toujours|reste|{more}) |l'){{0,3}}"
_JOINED = r"[ (:/,-]+" + _SMALL.format(more="sur|au|a|en|niveau")
LOCKED_RE = re.compile("(?<![a-z0-9])(?:" + "|".join((
    _LOCK + _JOINED + _CLOUD, _LOCK + r"[ (:/,-]+" + _SMALL.format(more="protege") + _BIOS,
    f"(?:{_CLOUD}|{_BIOS})" + _JOINED + _LOCK)) + ")(?![a-z0-9])")
# Mot de passe perdu : grave sur un téléphone, une tablette ou un Mac, sans conséquence pour une session Windows.
_CODE_LOST_RE = re.compile(
    r"(?<![a-z])(?:(?:mot de passe|code)(?: (?:pin|i-?cloud|apple|google|de (?:verrouillage|deverrouillage)))?"
    r"(?: (?:est|a ete))? (?:oublie|perdu|inconnu)|(?:oublie|perdu|(?:ai|a|avons|connais|connait) (?:pas|plus)|sans) "
    r"(?:le|mon|son) (?:mot de passe|code))(?! (?:de (?:la )?)?(?:windows|session|wi-?fi|bluetooth))(?![a-z])")
# « Échange T480 contre PS4 », « échange uniquement » ; « échange possible » reste une vente.
_SWAP_RE = re.compile(r"^(?:j'|je )?echanges?(?! (?:possible|accepte|envisageable|ou|et))(?![a-z])"
                      r"|(?<![a-z])(?:echanges?|troc) (?:contre|uniquement|seulement)(?![a-z])")


def locked(text_normalized: str) -> bool:
    """L'annonce dit-elle que l'appareil est verrouillé (« bloqué iCloud », « BIOS toujours verrouillé ») ?"""
    return affirmed_match(text_normalized, LOCKED_RE) is not None


def _refuses_locked(keywords: list[str]) -> bool:
    """Vos mots exclus citent-ils un verrouillage ? Alors toutes ses tournures comptent, pas seulement les vôtres."""
    return any(re.search(r"icloud|bios|frp|google", normalize(kw)) for kw in keywords)


def catch_in_text(title: str, description: str) -> str | None:
    """Ce qui empêche un achat simple et que le texte annonce : appareil verrouillé, échange demandé."""
    text = normalize(f"{title} {description[:800]}")
    if locked(text) or affirmed_match(text, _CODE_LOST_RE):
        return "appareil peut-être verrouillé"
    return "échange demandé" if _SWAP_RE.search(normalize(title)) else None


# Tournures inoffensives qui contiennent un mot exclu : « vole très bien » (drone), « verre trempé fissuré »
# (seule la protection est abîmée), « impact écologique ».
_HARMLESS_RE = re.compile(
    r"vole (?:tres |super |encore |toujours )*(?:bien|parfaitement|correctement|nickel|droit|longtemps)"
    r"|(?:verre trempe|film|vitre de protection|protection d'ecran|protege.ecran)(?: [a-z']+){0,2}"
    r" (?:fissure|casse)(?:e|s|es)?"
    r"|impact (?:ecologique|environnemental|carbone|sur l'environnement|visuel)")


def exclusion_problem(text_normalized: str, keywords: list[str]) -> str | None:
    """Premier mot-clé exclu réellement affirmé par l'annonce, sinon None."""
    return affirmed_keyword(_HARMLESS_RE.sub(" ", text_normalized), keywords)


def check(ad: Ad, config: dict[str, Any]) -> str | None:
    """Raison du rejet, ou None si l'annonce passe. Renseigne `ad.category` et `ad.signals`."""
    filters = config["filters"]
    reason = sold_problem(ad, filters)
    if reason:
        return reason
    # Recherche ponctuelle (un ou plusieurs modèles) : les sites renvoient aussi des articles voisins.
    groups = filters.get("query_groups") or ([filters["query_words"]] if filters.get("query_words") else [])
    if groups and not any(matches_query(f"{ad.title} {ad.description}", words) for words in groups):
        return "hors sujet (trop peu de mots de la recherche)"
    # Modèle précis cherché (« thinkpad t480 ») : les autres modèles de la marque ne sont pas ce qui est demandé.
    models = filters.get("query_models")
    found = {name for name in (known_model(ad.title), ad.model) if name} if models else set()
    if found and not any(same_model(wanted, name) for wanted in models for name in found):
        return f"hors sujet (autre modèle : {ad.model})"
    cat, search = categorize(ad, config["categories"]), wanted_search(ad.title, config, ad.model)
    if cat is None and search:  # visée par une de vos recherches : elle lui donne son nom et son prix max
        name = re.sub(r"\s*\([^)]*\)", "", str(search["query"])).strip() or str(search["query"])
        cat = {"name": name[:1].upper() + name[1:], "max_budget": search_budget(ad, config)}
    ad.category = cat["name"] if cat else None

    kw = buyer_ad(ad.title, filters.get("buyer_ad_keywords"))
    if kw:
        return f"annonce d'acheteur ({kw})"
    if service_ad(ad.title):
        return "réparation ou location, pas un objet à vendre"
    kind = accessory_of(ad, config, search)
    if kind:  # dit à l'IA de ne pas estimer le prix de l'appareil cité dans le titre
        ad.signals = [f"{kind} ({NOT_THE_DEVICE[kind]})"]
        if filters.get("drop_accessories", True) and not asked_for(ad.title, config):
            return f"{kind} seul"
    if cat is None:
        if filters.get("drop_uncategorized", True):
            return "hors catégorie"
        cat = {"name": "Autre", "max_budget": filters.get("default_max_budget", 100)}
        ad.category = cat["name"]

    reason = location_problem(ad, config["location"])
    if reason:
        return reason

    title_n = tidy(ad.title)
    full_n = f"{title_n} {normalize(ad.description)}"

    excluded = (filters.get("global_exclude_keywords") or []) + (cat.get("exclude_keywords") or [])
    kw = exclusion_problem(full_n, excluded)
    if kw:
        return f"mot-clé exclu : {kw}"
    if _refuses_locked(excluded) and locked(full_n):
        return "appareil verrouillé (compte ou BIOS)"

    # Critères éliminatoires choisis avant une recherche (livraison, type de vendeur, prix max absolu).
    ship_unknown = False
    if filters.get("delivery") == "ship" and not ad.shippable:
        if ad.source not in UNKNOWN_SHIPPING_SITES:
            return "pas de livraison"
        ship_unknown = True  # Facebook : on ne sait pas, on garde et on prévient
    wanted, seller = filters.get("seller_type"), (ad.seller or {}).get("type")
    if wanted in ("pro", "particulier") and seller and seller != wanted:  # type inconnu : gardée
        return "vendeur professionnel" if seller == "pro" else "vendeur particulier"
    total = ad.total_price
    hard_max = filters.get("max_price")
    if hard_max is not None and total is not None and total > float(hard_max):
        return f"au-dessus de votre prix max ({total:.0f} € > {float(hard_max):.0f} €)"
    if total is None:
        if not filters.get("keep_unknown_price", True):
            return "prix inconnu"
    else:
        # Prix max choisi pour une recherche : il remplace le budget de la catégorie.
        ignore = hard_max is not None or filters.get("ignore_category_budget")
        max_budget = None if ignore else cat.get("max_budget")
        if max_budget is not None and total > float(max_budget):
            wanted_max = search_budget(ad, config)  # recherche dédiée à ce modèle : son prix max l'emporte
            if wanted_max is None or (ad.price or total) > wanted_max:
                return f"hors budget ({total:.0f} € > {max(float(max_budget), wanted_max or 0):.0f} €)"
        min_price = float(cat.get("min_price", filters.get("min_price", 0)) or 0)
        if ad.price is not None and ad.price < min_price and ad.price_mode != "enchere":
            return f"prix suspect ({ad.price:.0f} € < {min_price:.0f} €)"

    candidates = cat.get("include_keywords", []) + filters.get("deal_signals", [])
    nature = ad.signals if kind else []
    ad.signals = [k for k in dict.fromkeys(candidates) if first_keyword(full_n, [k])]
    if cat.get("require_include") and not ad.signals:
        return "aucun signal de panne simple ni de bonne affaire"
    if ship_unknown:
        ad.signals.append(SHIP_UNKNOWN)
    ad.signals += nature
    brand = first_keyword(title_n, filters.get("desirable_brands", []))
    if brand and not kind:  # marque recherchée (qualité, cote stable) : se revend plus vite et plus cher
        ad.signals.append(f"{BRAND_SIGNAL} {brand}")
    return None


def desirable_brand(ad: Ad) -> str | None:
    """La marque recherchée repérée dans le titre (signal posé par `check`), sinon None."""
    return next((s.split(":", 1)[1].strip() for s in ad.signals if s.startswith(BRAND_SIGNAL)), None)
