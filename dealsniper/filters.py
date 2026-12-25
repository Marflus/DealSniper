"""Filtre gratuit (aucun appel à Claude).

Rejette, dans l'ordre : déjà vendue / réservée, hors catégorie, hors de France, annonce d'acheteur,
mot-clé exclu, hors budget ou prix suspect, absence de signal si exigé.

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

from .catalog import known_model
from .models import UNKNOWN_SHIPPING_SITES, Ad
from .utils.location import foreign_country, is_overseas
from .utils.prices import has_foreign_currency
from .utils.products import (
    game_or_accessory,
    matches_all,
    matches_query,
    part_or_accessory,
    query_alternatives,
    same_model,
)
from .utils.text import affirmed_keyword, first_keyword, keyword_spans, normalize

BRAND_SIGNAL = "marque recherchée :"
SHIP_UNKNOWN = "livraison à vérifier"  # Facebook avec « livrable obligatoire » : envoi non précisé

log = logging.getLogger(__name__)

RULES_VERSION = 2  # à augmenter quand les règles du filtre changent : les annonces écartées sont réexaminées une fois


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
_OTHER_RES = {k: re.compile(rf"(?<![a-z0-9])(?:{v})(?![a-z0-9])") for k, v in _OTHER_THINGS.items()}


def _means_something_else(keyword: str, text: str) -> bool:
    """Vrai si ce mot-clé de catégorie désigne ici autre chose que l'appareil recherché."""
    kw = normalize(keyword)
    if kw in _NEEDS_CONTEXT:
        return _PC_CONTEXT.search(text.replace(kw, " ", 1)) is None
    if kw in _SCREENS and _SCREEN_EXTRA.match(text):
        return True
    other = _OTHER_RES.get(kw)
    return bool(other and other.search(text)) and not (kw == "switch" and "nintendo" in text)


def categorize(ad: Ad, categories: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Catégorie de l'annonce : le titre prime sur la description (qui cite souvent d'autres modèles)."""
    title = normalize(ad.title)
    for text in (title, normalize(ad.description[:300])):
        for cat in categories:
            keywords = cat.get("keywords") or []
            if first_keyword(text, keywords) and any(
                    not _means_something_else(kw, title) for kw in keywords if first_keyword(text, [kw])):
                return cat
    return None


def search_budget(ad: Ad, config: dict[str, Any]) -> float | None:
    """Prix max le plus haut des recherches configurées qui visent ce modèle (« macbook air m1 ≤ 380 € »), sinon
    None. Un prix choisi pour un modèle précis passe avant le budget, plus général, de sa catégorie."""
    searches = list(config.get("searches") or [])
    for site in (config.get("sites") or {}).values():
        if (site or {}).get("enabled", True):
            searches += (site or {}).get("searches") or []
    prices = [float(s["max_price"]) for s in searches
              if s.get("max_price") is not None and any(matches_all(ad.title, words)
                                                        for words in query_alternatives(str(s.get("query") or "")))]
    return max(prices, default=None)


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
    found = known_model(ad.title) if models else None
    if found and not any(same_model(wanted, found) for wanted in models):
        return f"hors sujet (autre modèle : {found})"
    cat = categorize(ad, config["categories"])
    if cat is None:
        if filters.get("drop_uncategorized", True):
            return "hors catégorie"
        cat = {"name": "Autre", "max_budget": filters.get("default_max_budget", 100)}
    ad.category = cat["name"]

    reason = location_problem(ad, config["location"])
    if reason:
        return reason

    title_n = normalize(ad.title)
    full_n = f"{title_n} {normalize(ad.description)}"

    kw = buyer_ad(ad.title, filters.get("buyer_ad_keywords"))
    if kw:
        return f"annonce d'acheteur ({kw})"

    kw = exclusion_problem(full_n, (filters.get("global_exclude_keywords") or []) + (cat.get("exclude_keywords") or []))
    if kw:
        return f"mot-clé exclu : {kw}"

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
    ad.signals = [k for k in dict.fromkeys(candidates) if first_keyword(full_n, [k])]
    if cat.get("require_include") and not ad.signals:
        return "aucun signal de panne simple ni de bonne affaire"
    if ship_unknown:
        ad.signals.append(SHIP_UNKNOWN)
    kind = game_or_accessory(ad.title)
    if kind:  # dit à l'IA de ne pas estimer le prix de la console citée dans le titre
        ad.signals.append(f"{kind} (pas la console elle-même)")
    elif part := part_or_accessory(ad.title):  # « Ventilateur ThinkPad T480 » : pas le prix du PC
        kind = part
        ad.signals.append(f"{part} (pas l'appareil complet)")
    brand = first_keyword(title_n, filters.get("desirable_brands", []))
    if brand and not kind:  # marque recherchée (qualité, cote stable) : se revend plus vite et plus cher
        ad.signals.append(f"{BRAND_SIGNAL} {brand}")
    return None


def desirable_brand(ad: Ad) -> str | None:
    """La marque recherchée repérée dans le titre (signal posé par `check`), sinon None."""
    return next((s.split(":", 1)[1].strip() for s in ad.signals if s.startswith(BRAND_SIGNAL)), None)
