"""Cote du marché : prix réel d'un modèle, calculé à partir des annonces vues (gratuit, sans IA).

Chaque annonce vue donne une observation « modèle → prix » (ex. « thinkpad t480 » → 180 €).
La cote d'un modèle est la médiane (réduite aux valeurs centrales) des annonces EN ÉTAT DE MARCHE
des 60 derniers jours. Tant qu'il n'y en a pas assez, un échantillon d'occasions fonctionnelles est
demandé à l'API eBay (aucun plafond de prix), gardé 7 jours.

Piège : les recherches ont un prix max. Avec « thinkpad ≤ 130 € », on ne voit QUE les T480 à moins de
130 €, et leur médiane (112 €) n'est pas la cote du T480 (≈ 220 €). Chaque prix est donc enregistré avec le
plafond de la recherche qui l'a trouvé ; quand la médiane colle au plafond, la cote est dite « tronquée » :
elle ne vaut plus que comme plancher et n'écarte aucune annonce.

Peu d'annonces vues (moins de 20) : la cote est complétée par le prix de référence du modèle (reference.py), d'autant
plus qu'il y a peu d'annonces ; cinq annonces seules donnent une médiane fausse de 15 % une fois sur trois.

Modèle inconnu :
- télés, écrans, PC de jeu, PC portables courants, mini PC : leurs caractéristiques donnent un genre (« télé 4K de
  55 pouces », « PC portable RTX 3060 » : kinds.py). Les annonces du même genre se comparent entre elles, ramenées au
  même âge et à la même configuration, et complètent le prix courant du genre ;
- le reste (« Liseuse Kindle Paperwhite », « Skis Rossignol 160 ») : comparé aux autres annonces de la même recherche.
Ce sont des objets semblables, pas un même modèle : la fourchette guide l'IA et borne largement son estimation, sans
jamais écarter une annonce.

Utilisations : écarter avant l'IA une annonce dont la marge est impossible, et donner à la notation
une revente estimée fondée sur de vrais prix plutôt que sur l'intuition du modèle.
"""

from __future__ import annotations

import logging
import re
import statistics
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any

from .catalog import known_model, quantity, search_targets
from .costs import cost_of, net_margin, price_ratio
from .costs import max_buy as highest_buy
from .described import READ, model_of
from .filters import asked_for, desirable_brand, wanted_search
from .kinds import kind_of, label_of, usual_price
from .models import Ad
from .parts import configured, repair_cost, spec_bonus, stated_fault
from .reference import reference_price
from .utils.products import NOT_THE_DEVICE, accessory_kind, matches_query, query_alternatives, query_words
from .utils.text import affirmed_keyword, first_keyword, normalize, tidy

log = logging.getLogger(__name__)

MIN_SAMPLES = 5          # en dessous, la médiane n'est pas fiable
LOCAL_DAYS = 60          # fenêtre des observations locales
SAMPLE_MAX_AGE_DAYS = 7  # durée de vie d'un échantillon eBay
TRUNCATED_RATIO = 0.65   # médiane au-dessus de 65 % du prix max recherché : les plus chères manquent, cote tronquée
ENOUGH_ADS = 20          # à partir de là, la cote se passe du prix de référence
SIMILAR = "~"            # début de clé d'un genre, d'une gamme, d'une recherche : annonces semblables
SIMILAR_MIN = 8          # annonces semblables nécessaires…
SIMILAR_SPREAD = 2.5     # … et écart maximum entre leurs quartiles : au-delà, elles n'ont rien de semblable
KIND_ROOM = 1.2          # un genre : seules comptent les recherches dont le prix max dépasse d'autant son haut
INDEX_VERSION = 5        # à augmenter quand les règles de reconnaissance changent : les prix vus sont réindexés

# Mots-clés de catégorie trop vagues pour identifier un modèle (« pc portable 15 » ne veut rien dire).
GENERIC = {"pc portable", "ordinateur portable", "laptop", "mini pc", "mini-pc", "tv", "ecran", "moniteur",
           "televiseur", "television", "oled", "qled", "tiny", "nuc", "chromebook"}
# Jetons qui ne désignent pas un modèle : processeur, mémoire, puissance, taille…
NOISE = re.compile(r"^(i[3579]|r[3579]|ryzen\d?|\d+(go|gb|to|tb|mo|mb|w|v|mah|wh|hz|ghz|cm|mm|ah|g|p|k)|"
                   r"ddr\d|gen\d+|\d+(e|eme|th|nd|rd|st))$")
STOPWORDS = {"de", "du", "des", "la", "le", "les", "et", "avec", "sans", "pour", "en", "a", "au", "un", "une",
             "hs", "panne", "neuf", "occasion", "tres", "bon", "etat", "lot", "noir", "blanc", "gris", "rouge",
             "bleu", "vends", "vend", "vendu", "recherche", "pc", "portable", "ordinateur", "batterie", "chargeur"}
# Annonce en panne, incomplète ou à réparer : son prix ne dit rien de la valeur d'un appareil qui marche.
BROKEN = ("hs", "h.s", "hors service", "panne", "en panne", "pour piece", "pour pieces", "pr pieces",
          "pieces detachees", "a reparer", "reparer", "ne s'allume", "ne demarre", "ne fonctionne", "ne marche",
          "ne charge", "ne tient", "ne lit", "ne detecte", "ne reconnait", "ne repond", "s'allume pas", "s'allume plus",
          "demarre pas", "demarre plus", "fonctionne pas", "fonctionne plus", "marche pas", "marche plus",
          "charge pas", "charge plus", "tient plus", "s'eteint", "non fonctionnel", "non fonctionnelle",
          "pas fonctionnel", "pas fonctionnelle", "pas entierement fonctionnel", "pas entierement fonctionnelle",
          "partiellement fonctionnel", "partiellement fonctionnelle",
          "plus d'image", "pas d'image", "plus de son", "pas de son", "non teste", "pas teste", "a changer",
          "a remplacer", "casse", "cassee", "brise", "brisee", "fissure", "fissuree", "fele", "felee", "gonflee",
          "drift", "drifte", "defectueux", "defectueuse", "bloque", "bloquee", "sans ssd", "sans disque", "sans ecran",
          "sans ram", "sans memoire", "sans carte mere", "sans processeur", "sans joy-con", "sans joycon",
          "sans manette", "incomplet", "oxyde", "probleme", "bug",
          "pour bricoleur", "ecran noir", "trait vertical", "traits verticaux", "ligne verticale", "lignes verticales",
          "trait sur l'ecran", "lignes sur l'ecran", "pixels morts", "bande noire", "vendu en l'etat",
          "vendue en l'etat")
UNTESTED = ("non teste", "pas teste", "vendu en l'etat", "vendue en l'etat")
# Dans une description, les mots trop courants ne prouvent rien : « vendu car problème de place », « magasin de pièces
# détachées », « prix bloqué ».
CLEAR_FAULTS = tuple(kw for kw in BROKEN if kw not in {"probleme", "bug", "bloque", "bloquee", "reparer",
                                                       "pieces detachees"})
# « Sans batterie » : un ordinateur ou un aspirateur incomplet, mais l'état normal d'un outil vendu nu.
_BARE_TOOL = re.compile(r"\b(?:makita|dewalt|milwaukee|bosch|ryobi|hikoki|metabo|festool|einhell|perceuse|visseuse|"
                        r"meuleuse|perforateur|scie|ponceuse|machine nue|outil)\b")


def category_brands(config: dict[str, Any]) -> list[str]:
    """Mots-clés de catégorie servant de « marques » pour reconnaître un modèle (les plus longs d'abord)."""
    return sorted({k for cat in config["categories"] for k in cat.get("keywords") or []}, key=len, reverse=True)


@lru_cache(maxsize=4096)
def _brand(brand: str) -> tuple[str, re.Pattern[str] | None]:
    """Mot-clé normalisé et son expression compilée (mot entier) ; None pour un mot trop vague."""
    b = tidy(brand)
    if not b or b in GENERIC:
        return b, None
    return b, re.compile(r"(?<![a-z0-9])" + re.escape(b) + r"(?![a-z0-9])")


def model_key(title: str, brands: list[str]) -> str | None:
    """« Lenovo ThinkPad T480 i5 8Go » → « thinkpad t480 » ; None si le modèle n'est pas identifiable.
    Modèles connus d'abord (catalog.py), puis règle générale : une marque de vos catégories + un numéro."""
    return known_model(title) or _brand_and_number(title, brands)


def quote_key(title: str, config: dict[str, Any], brands: list[str] | None = None, description: str = "") -> str | None:
    """À quoi comparer le prix de cette annonce : son modèle (« thinkpad t480 »), sinon son genre (« ~tv 55 4k »), sa
    recherche ou sa gamme (« ~kindle paperwhite », « ~lenovo ideapad ») : des annonces semblables, pas un même modèle.
    None pour un jeu, une pièce ou un accessoire que vous ne cherchez pas : « Ventilateur ThinkPad T480 » n'a pas la
    cote d'un T480."""
    kind, family = accessory_kind(title), None
    if not kind:
        if model := model_of(title, description):
            return model
        if genre := kind_of(title, description):
            return SIMILAR + genre
        family = _brand_and_number(title, category_brands(config) if brands is None else brands)
        if family and any(c.isdigit() for c in family):
            return family
    search = wanted_search(title, config)
    if search and (not kind or asked_for(title, config)):
        return SIMILAR + " ".join(query_words(str(search["query"])))
    return SIMILAR + family if family else None


def _brand_and_number(title: str, brands: list[str]) -> str | None:
    text = tidy(title)
    best: tuple[int, str] | None = None
    for brand in brands:
        b, pattern = _brand(brand)
        if pattern is None:
            continue
        m = pattern.search(text)
        if m and (best is None or m.start() < best[0] or (m.start() == best[0] and len(b) > len(best[1]))):
            best = (m.start(), b)
    if best is None:
        return None
    start, brand = best
    tokens = re.findall(r"[a-z0-9]+", text[start + len(brand):])[:5]
    for i, token in enumerate(tokens):
        if not any(c.isdigit() for c in token) or NOISE.match(token):
            continue
        before = tokens[i - 1] if i else ""
        named = before.isalpha() and len(before) >= 3 and before not in STOPWORDS  # « quietcomfort 35 »
        screen_size = token.isdigit() and len(token) < 3 and (10 <= int(token) <= 17 or not (i == 0 or named))
        if screen_size:
            continue  # « 13 », « 15 » : taille d'écran, pas un modèle
        key = f"{brand} {before} {token}" if named and i == 1 else f"{brand} {token}"
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if re.fullmatch(r"g\d{1,2}", nxt):  # EliteBook 840 G5
            key += f" {nxt}"
        return key
    if any(c.isdigit() for c in brand):  # le mot-clé est déjà un modèle (« m720q »)
        return brand
    words = [t for t in tokens[:2] if t.isalpha() and len(t) >= 3 and t not in STOPWORDS]
    return f"{brand} {words[0]}" if words else None


def fingerprint(ad: Ad, brands: list[str]) -> str | None:
    """Empreinte pour repérer une même annonce publiée sur plusieurs sites : modèle (ou mots du titre) + prix. D'après
    le titre seul : tous les sites ne donnent pas la description dans leur liste."""
    if ad.price is None:
        return None
    key = model_key(ad.title, brands)
    if not key:
        words = [t for t in re.findall(r"[a-z0-9]+", tidy(ad.title)) if len(t) > 1 and t not in STOPWORDS]
        if len(words) < 3:
            return None
        key = " ".join(sorted(set(words[:6])))
    return f"{key}|{round(ad.price)}"


def is_working(text: str) -> bool:
    """Vrai si rien n'indique une panne ou un appareil incomplet (« aucun problème » n'en est pas une)."""
    flat = normalize(text)
    return affirmed_keyword(flat, BROKEN) is None and not _lacks_battery(flat)


def _lacks_battery(text_normalized: str) -> bool:
    return "sans batterie" in text_normalized and _BARE_TOOL.search(text_normalized) is None


@lru_cache(maxsize=8192)  # relu à chaque affichage de la liste
def stated_flaw(title: str, description: str = "") -> str | None:
    """Ce que l'annonce avoue elle-même : panne, appareil incomplet ou non testé. Contrôle l'IA, qui lit vite."""
    head, told = normalize(title), normalize(description[:400])
    word = affirmed_keyword(head, BROKEN) or affirmed_keyword(told, CLEAR_FAULTS)
    if word in UNTESTED:
        return "non testé, vendu en l'état"
    if (word or "").startswith(("sans ", "incomplet")) or (word is None and _lacks_battery(f"{head} {told}")):
        return "annoncé incomplet"
    return "panne citée dans l'annonce" if word else None


def is_the_device(title: str) -> bool:
    """Faux pour un jeu, un accessoire ou une pièce vendus seuls (leur prix fausserait la cote)."""
    return accessory_kind(title) is None and first_keyword(normalize(title), list(NOT_THE_DEVICE)) is None


def central_median(prices: list[float]) -> float | None:
    """Médiane des valeurs centrales (on retire 20 % en haut et en bas : annonces fantaisistes)."""
    if len(prices) < MIN_SAMPLES:
        return None
    values = sorted(prices)
    cut = len(values) // 5
    median = statistics.median(values[cut:len(values) - cut] or values)
    # Prix sans rapport avec l'appareil (housses, boîtes à 5-15 € pour une cote de 300 €) : écartés, puis
    # médiane recalculée. Sans cela, 6 accessoires donnaient au MacBook Air M1 une cote de 139 €.
    kept = [p for p in values if p >= median / 3]
    if len(kept) != len(values) and len(kept) >= MIN_SAMPLES:
        cut = len(kept) // 5
        median = statistics.median(kept[cut:len(kept) - cut] or kept)
    return round(median, 0)


def common_range(prices: list[float]) -> tuple[float, float] | None:
    """Fourchette courante d'annonces semblables : la moitié d'entre elles s'y trouve. None s'il y en a trop peu, ou si
    elles sont trop différentes pour se comparer (« ski » : de la paire de bâtons aux skis neufs)."""
    middle = central_median(prices)
    kept = [p for p in prices if middle and p >= middle / 3]
    if len(kept) < SIMILAR_MIN:
        return None
    low, _, high = statistics.quantiles(kept, n=4)
    return (round(low), round(high)) if high <= SIMILAR_SPREAD * low else None


@dataclass
class Quote:
    model: str
    median: float
    count: int
    source: str  # "annonces" (vues par Deal Sniper), "ebay" (échantillon d'occasions) ou "repère" (prix courant)
    truncated: bool = False  # médiane collée au prix max des recherches : la vraie cote est PLUS HAUTE
    quantity: int = 1        # lot : `median` vaut pour tout le lot
    completed: bool = False  # peu d'annonces : médiane complétée par le prix de référence du modèle
    low: float = 0.0         # annonces semblables (modèle inconnu) : fourchette courante de leurs prix, sinon 0
    high: float = 0.0
    label: str = ""          # genre reconnu, « télé 4K de 55 pouces » : prix adaptés à son âge, à sa configuration

    def value_of(self, ad: Ad) -> float:
        """Prix que cette annonce-ci peut atteindre en état de marche, d'après sa configuration."""
        return self.median if self.high else configured(ad.title, ad.description, self.median, self.model)

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"model": self.model, "median": self.median, "count": self.count, "source": self.source}
        if self.truncated:
            data["truncated"] = True
        if self.quantity > 1:
            data["quantity"] = self.quantity
        if self.completed:
            data["completed"] = True
        if self.high:
            data.update(low=self.low, high=self.high)
        if self.label:
            data["label"] = self.label
        return data


PriceRow = tuple[float, float | None]  # (prix, plafond de la recherche : 0 = aucun, None = inconnu)


def quote_from_rows(rows: list[PriceRow]) -> tuple[float, int, bool] | None:
    """(médiane, nombre d'annonces, tronquée) à partir de prix trouvés sous des plafonds différents."""
    found = _best_view(rows)
    return (found[0], len(found[1]), found[2]) if found else None


def _best_view(rows: list[PriceRow]) -> tuple[float, list[float], bool] | None:
    """(médiane, prix retenus, tronquée).

    Les recherches sans plafond, puis les plus larges, donnent la vue la plus juste. On élargit l'échantillon aux
    recherches plus serrées tant que leur plafond ne déforme pas la médiane ; sinon on garde la vue la plus large.
    """
    unknown = [price for price, cap in rows if cap is None]
    # Plafond inconnu (prix enregistrés par une ancienne version) : tassés sous un maximum, ils sont suspects.
    squeezed = len(unknown) >= 8 and max(unknown) <= 1.25 * statistics.median(unknown)
    levels = sorted({(cap or float("inf")) if cap is not None else (max(unknown) if squeezed else float("inf"))
                     for _, cap in rows}, reverse=True)
    widest: tuple[float, list[float], bool] | None = None
    best: tuple[float, list[float], bool] | None = None
    for level in levels:
        prices = [price for price, cap in rows
                  if (float("inf") if cap == 0 or (cap is None and not squeezed) else
                      max(unknown) if cap is None else cap) >= level]
        median = central_median(prices)
        if median is None:
            continue
        truncated = median > TRUNCATED_RATIO * level
        widest = widest or (median, prices, truncated)
        if not truncated:
            best = (median, prices, False)
    return best or widest


# ---------- Genres (kinds.py) ----------

def _kind_quote(key: str, rows: list[PriceRow]) -> Quote | None:
    """Prix d'un genre : son prix courant (relevé dans kinds.py), remplacé peu à peu par les annonces vues. Celles d'une
    recherche au prix max trop bas n'y comptent pas ; trop peu nombreuses et bien moins chères, elles sont douteuses."""
    usual = usual_price(key)
    if not usual:
        return None
    known = (float(usual[0]), sum(usual) / 2, float(usual[1]))  # bas, milieu, haut
    found, count = known, 0
    seen = _best_view([row for row in rows if not row[1] or row[1] >= KIND_ROOM * usual[1]])
    spread = common_range(seen[1]) if seen and not seen[2] else None
    if seen and spread and not (len(seen[1]) < 10 and seen[0] < 0.7 * usual[0]):
        found, count = (spread[0], seen[0], spread[1]), len(seen[1])
    share = min(1.0, count / ENOUGH_ADS)
    low, median, high = (float(round(share * a + (1 - share) * b)) for a, b in zip(found, known, strict=True))
    return Quote(key, median, count, "annonces" if count else "repère", completed=0 < count < ENOUGH_ADS,
                 low=low, high=high, label=label_of(key))


def _for_this_ad(unit: Quote, title: str, description: str) -> Quote | None:
    """Prix du genre, adapté à cette annonce : âge de la télé, mémoire et disque du PC, nombre d'appareils du lot."""
    count = quantity(title)
    if count is None:
        return None
    factor = count * (1 + spec_bonus(f"{title} {description[:READ]}", unit.model, unit.median))
    return replace(unit, median=float(round(unit.median * factor)), low=float(round(unit.low * factor)),
                   high=float(round(unit.high * factor)), quantity=count)


@lru_cache(maxsize=16384)  # relu à chaque affichage de la liste
def usual_quote(title: str, description: str = "") -> Quote | None:
    """Prix courant d'une annonce dont seul le genre est connu, sans regarder les annonces vues."""
    kind = kind_of(title, description)
    unit = _kind_quote(SIMILAR + kind, []) if kind else None
    return _for_this_ad(unit, title, description) if unit else None


def unit_price(title: str, description: str, key: str, price: float) -> float:
    """Prix à retenir pour la cote : celui d'un genre est ramené à l'âge et à la configuration courants."""
    if not label_of(key):
        return price
    return round(price / (1 + spec_bonus(f"{title} {description[:READ]}", key, price)), 2)


def monthly_quotes(rows: Iterable[tuple[str, float, float | None]]) -> tuple[list[dict[str, Any]], bool]:
    """Cote mois par mois pour le graphique de la fiche, à partir de (mois, prix, plafond) : même calcul que la cote
    affichée. Renvoie ([{date, prix, count}], plancher) : les mois « tronqués » par le prix max des recherches sont
    laissés de côté ; s'ils le sont tous, ils sont donnés quand même, mais ce ne sont que des planchers."""
    months: dict[str, list[PriceRow]] = {}
    for month, price, cap in rows:
        months.setdefault(month, []).append((price, cap))
    quotes = [(month, *found) for month, prices in sorted(months.items()) if (found := quote_from_rows(prices))]
    solid = [quote for quote in quotes if not quote[3]]
    return ([{"date": month, "prix": round(median), "count": count} for month, median, count, _ in solid or quotes],
            bool(quotes) and not solid)


class SearchCaps:
    """Sous quel prix chaque site a-t-il été fouillé pour un titre donné ? (d'après config.yaml)"""

    def __init__(self, config: dict[str, Any]):
        common = config.get("searches") or []
        self.sites: dict[str, list[tuple[str, float | None]]] = {}
        for name, site in (config.get("sites") or {}).items():
            site = site or {}
            searches = [*(common if site.get("common_searches", True) else []), *(site.get("searches") or [])]
            self.sites[name] = [(str(s.get("query") or ""), float(s["max_price"]) if s.get("max_price") else None)
                                for s in searches]

    def cap(self, site: str, title: str, model: str | None = None) -> float | None:
        """Plafond de la recherche la plus large qui a pu trouver ce titre ; 0 = sans plafond, None = inconnu."""
        searches = self.sites.get(site)
        if not searches:
            return None
        prices = ([p for query, p in searches if search_targets(query, title, model)]
                  or [p for query, p in searches if any(matches_query(title, w) for w in query_alternatives(query))]
                  or [p for _, p in searches])
        return 0.0 if any(p is None for p in prices) else max(p for p in prices if p is not None)


Sampler = Callable[[str], Awaitable[list[tuple[str, float]]]]


def free_score(ratio: float | None, desirable: bool = False) -> int:
    """Note du mode sans IA : le coût réel rapporté à l'achat max ; +1 pour une marque recherchée rentable."""
    if ratio is None:
        return 5
    score = 8 if ratio <= 0.9 else 7 if ratio <= 1 else 5 if ratio <= 1.25 else 4 if ratio <= 1.6 else 2
    return min(score + 1, 10) if desirable and ratio <= 1.6 else score


GUESSED_PART = 0.15  # pièce inconnue : 15 % de la valeur de l'appareil, en moyenne


def guess_repair(title: str, description: str, typical: float) -> tuple[float, str]:
    """(coût des pièces, panne) d'une annonce que l'IA n'a pas lue : la pièce que le vendeur dit cassée ou absente, à
    son vrai prix ; sinon un coût moyen et une panne inconnue ("")."""
    fault = stated_fault(title, description)
    return round(repair_cost(GUESSED_PART * typical, title, fault, description)), fault


def free_estimate(ad: Ad, quote: Quote, haircut: float = 0.9, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Estimation SANS IA, à partir de la cote du marché seule (mode sans IA).

    Pas de diagnostic : une revente et une marge fondées sur les prix réels, et la pièce que l'annonce dit cassée ou
    absente (sinon, une panne inconnue).
    """
    typical = float(round(quote.value_of(ad)))
    resale = float(round(typical * haircut))
    cost = None if ad.price_mode == "enchere" else cost_of(ad, config)
    brand = bool(desirable_brand(ad))  # annonces semblables (`high`) : estimation approximative, « à vérifier »
    broken = not is_working(f"{ad.title} {ad.description[:200]}")
    piece, fault = guess_repair(ad.title, ad.description, typical) if broken else (0.0, "aucune")
    limit = highest_buy(typical, piece)
    return {
        "type_affaire": "reparation" if broken else "revente_directe",
        "score_rentabilite": free_score(price_ratio(cost.total, limit) if cost else None, brand),
        "panne_probable": fault,
        "valeur_revente_estimee": resale, "valeur_revente_ia": None,
        "marge_nette_estimee": float(round(net_margin(resale, cost.total, piece))) if cost else None,
        "cout_piece_estime": piece, "valeur_typique": typical, "achat_max": limit,
        "source_revente": "courants" if quote.label else "semblables" if quote.high else "cote",
        "cout_reel": cost.total if cost else None, "sans_ia": True, "realiste": True,
        "marque_recherchee": brand,
    }


class Market:
    def __init__(self, db, config: dict[str, Any], sampler: Sampler | None = None, samples_per_pass: int = 10):
        self.db = db
        self.config = config
        self.brands = category_brands(config)
        self.caps = SearchCaps(config)
        self.min_price = float(config["filters"].get("min_price") or 0)
        self.sampler = sampler
        self.samples_per_hour = samples_per_pass
        self._reset()

    def _reset(self) -> None:
        """Cotes recalculées et quota d'échantillons eBay renouvelé chaque heure (mode surveillance continue)."""
        self.samples_left = self.samples_per_hour
        self._cache: dict[str, Quote | None] = {}
        self._since = time.monotonic()

    def key(self, ad: Ad) -> str | None:
        return quote_key(ad.title, self.config, self.brands, ad.description)

    def observation(self, ad: Ad) -> tuple[str, str, float, int, str, float | None] | None:
        """Ce que l'annonce apprend sur la cote : (uid, modèle, prix, en état de marche, site, plafond), ou None."""
        key = self.key(ad)
        if not key or ad.price is None or ad.price < max(self.min_price, 5) or ad.price_mode == "enchere":
            return None
        if first_keyword(normalize(ad.title), list(NOT_THE_DEVICE)) or quantity(ad.title) != 1:
            return None
        # Prix hors port : c'est lui que touche le vendeur, donc vous à la revente.
        return (ad.uid, key, unit_price(ad.title, ad.description, key, ad.price),
                int(is_working(f"{ad.title} {ad.description[:300]}")), ad.source,
                self.caps.cap(ad.source, ad.title, ad.model))

    async def observe(self, ads: list[Ad]) -> None:
        """Enregistre le prix de chaque annonce dont le modèle est identifiable (aucune requête)."""
        await self.db.record_prices([row for ad in ads if (row := self.observation(ad))])

    async def refresh_index(self) -> int:
        """Une seule fois après une mise à jour des règles : reprend toutes les annonces en base pour refaire leur
        modèle et leur plafond. Les modèles nouvellement reconnus ont ainsi une cote tout de suite."""
        if self.db.index_version() >= INDEX_VERSION:
            return 0
        rows = []
        for seen_at, data in self.db.all_ads():
            if not (data.get("title") and data.get("url") and data.get("source")):
                continue  # ligne incomplète d'une très ancienne version
            row = self.observation(Ad.from_dict(data))
            if row:
                rows.append((*row, seen_at))
        self.db.rebuild_prices(rows, INDEX_VERSION)
        self._reset()
        return len(rows)

    async def quote(self, ad: Ad) -> Quote | None:
        """Cote de l'annonce (du lot entier pour « Lot de 3 ThinkPad T480 »), ou None si inconnue."""
        key = self.key(ad)
        count = quantity(ad.title)
        if not key or count is None:  # lot sans nombre : cote impossible à calculer
            return None
        if time.monotonic() - self._since > 3600:
            self._reset()
        if key not in self._cache:
            self._cache[key] = await self._quote(key)
        unit = self._cache[key]
        if unit is None or unit.label:
            return _for_this_ad(unit, ad.title, ad.description) if unit else None
        if key.startswith(SIMILAR):
            return replace(unit, median=unit.median * count, low=unit.low * count, high=unit.high * count,
                           quantity=count)
        median, completed = unit.median, False
        low, high = reference_price(ad.title, self.config, ad.description) or (0, 0)
        # Peu d'annonces, très au-dessous du repère de prix : échantillon douteux, même prudence qu'une cote tronquée.
        doubtful = unit.count < 10 and unit.median < 0.7 * low
        if high and unit.count < ENOUGH_ADS and not (unit.truncated or doubtful):
            share = unit.count / ENOUGH_ADS
            median, completed = float(round(share * unit.median + (1 - share) * (low + high) / 2)), True
        return replace(unit, median=median * count, quantity=count, truncated=unit.truncated or doubtful,
                       completed=completed)

    async def _quote(self, key: str) -> Quote | None:
        rows = await self.db.price_rows(key, LOCAL_DAYS)
        if label_of(key):
            return _kind_quote(key, rows)
        found = _best_view(rows)
        if key.startswith(SIMILAR):
            usual = common_range(found[1]) if found and not found[2] else None
            return Quote(key, found[0], len(found[1]), "annonces", low=usual[0], high=usual[1]) \
                if found and usual else None
        local = Quote(key, found[0], len(found[1]), "annonces", found[2]) if found else None
        if local and not local.truncated:
            return local
        samples = await self.db.market_sample(key, SAMPLE_MAX_AGE_DAYS)
        if samples is None and self.sampler and self.samples_left > 0:
            self.samples_left -= 1
            try:
                offers = await self.sampler(key)
            except Exception as exc:  # cote indisponible : l'IA estimera seule
                log.debug("Échantillon eBay impossible pour « %s » : %s", key, exc)
                return local
            samples = [p for title, p in offers
                       if p >= max(self.min_price, 5) and is_working(title) and is_the_device(title)
                       and model_key(title, self.brands) == key]
            await self.db.save_market_sample(key, samples)
        median = central_median(samples or [])
        return Quote(key, median, len(samples), "ebay") if median and samples else local
