"""Cote du marché : prix réel d'un modèle, calculé à partir des annonces vues (gratuit, sans IA).

Chaque annonce vue donne une observation « modèle → prix » (ex. « thinkpad t480 » → 180 €).
La cote d'un modèle est la médiane (réduite aux valeurs centrales) des annonces EN ÉTAT DE MARCHE
des 60 derniers jours. Tant qu'il n'y en a pas assez, un échantillon d'occasions fonctionnelles est
demandé à l'API eBay (aucun plafond de prix), gardé 7 jours.

Piège : les recherches ont un prix max. Avec « thinkpad ≤ 130 € », on ne voit QUE les T480 à moins de
130 €, et leur médiane (112 €) n'est pas la cote du T480 (≈ 220 €). Chaque prix est donc enregistré avec le
plafond de la recherche qui l'a trouvé ; quand la médiane colle au plafond, la cote est dite « tronquée » :
elle ne vaut plus que comme plancher et n'écarte aucune annonce.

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

from .catalog import known_model, quantity, spec_bonus
from .costs import cost_of, net_margin, price_ratio
from .costs import max_buy as highest_buy
from .filters import desirable_brand
from .models import Ad
from .reference import reference_price
from .utils.products import (
    ACCESSORY_FIRST,
    NOT_THE_DEVICE,
    game_or_accessory,
    matches_all,
    matches_query,
    part_or_accessory,
    query_alternatives,
)
from .utils.text import affirmed_keyword, first_keyword, normalize

log = logging.getLogger(__name__)

MIN_SAMPLES = 5          # en dessous, la médiane n'est pas fiable
LOCAL_DAYS = 60          # fenêtre des observations locales
SAMPLE_MAX_AGE_DAYS = 7  # durée de vie d'un échantillon eBay
TRUNCATED_RATIO = 0.65   # médiane au-dessus de 65 % du prix max recherché : les plus chères manquent, cote tronquée
INDEX_VERSION = 1        # à augmenter quand les règles de reconnaissance changent : les prix vus sont réindexés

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
BROKEN = ("hs", "h.s", "panne", "en panne", "pour pieces", "pieces detachees", "a reparer", "reparer",
          "ne s'allume", "ne demarre", "ne fonctionne", "ne marche", "casse", "cassee", "defectueux",
          "defectueuse", "bloque", "bloquee", "sans ssd", "sans disque", "sans ecran", "sans carte mere",
          "ecran fissure", "dalle cassee", "oxyde", "probleme", "bug", "pour bricoleur", "ecran noir")


def category_brands(config: dict[str, Any]) -> list[str]:
    """Mots-clés de catégorie servant de « marques » pour reconnaître un modèle (les plus longs d'abord)."""
    return sorted({k for cat in config["categories"] for k in cat.get("keywords") or []}, key=len, reverse=True)


@lru_cache(maxsize=4096)
def _brand(brand: str) -> tuple[str, re.Pattern[str] | None]:
    """Mot-clé normalisé et son expression compilée (mot entier) ; None pour un mot trop vague."""
    b = normalize(brand)
    if not b or b in GENERIC:
        return b, None
    return b, re.compile(r"(?<![a-z0-9])" + re.escape(b) + r"(?![a-z0-9])")


def model_key(title: str, brands: list[str]) -> str | None:
    """« Lenovo ThinkPad T480 i5 8Go » → « thinkpad t480 » ; None si le modèle n'est pas identifiable.
    Modèles connus d'abord (catalog.py), puis règle générale : une marque de vos catégories + un numéro."""
    return known_model(title) or _brand_and_number(title, brands)


def device_key(title: str, brands: list[str]) -> str | None:
    """Modèle de l'appareil VENDU ; None pour un jeu, une pièce ou un accessoire qui le cite : « Ventilateur ThinkPad
    T480 » n'a pas la cote d'un T480."""
    return None if game_or_accessory(title) or part_or_accessory(title) else model_key(title, brands)


def _brand_and_number(title: str, brands: list[str]) -> str | None:
    text = normalize(title)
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
    """Empreinte pour repérer une même annonce publiée sur plusieurs sites : modèle (ou mots du titre) + prix."""
    if ad.price is None:
        return None
    key = model_key(ad.title, brands)
    if not key:
        words = [t for t in re.findall(r"[a-z0-9]+", normalize(ad.title)) if len(t) > 1 and t not in STOPWORDS]
        if len(words) < 3:
            return None
        key = " ".join(sorted(set(words[:6])))
    return f"{key}|{round(ad.price)}"


def is_working(text: str) -> bool:
    """Vrai si rien n'indique une panne ou un appareil incomplet (« aucun problème » n'en est pas une)."""
    return affirmed_keyword(normalize(text), BROKEN) is None


def is_the_device(title: str) -> bool:
    """Faux pour un accessoire ou une pièce vendus seuls (leur prix fausserait la cote)."""
    text = normalize(title)
    first_words = re.findall(r"[a-z]+", text)[:2]
    if ACCESSORY_FIRST.intersection(first_words) or game_or_accessory(title) or part_or_accessory(title):
        return False  # « Zelda … Switch » : un jeu
    return first_keyword(text, list(NOT_THE_DEVICE)) is None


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


@dataclass
class Quote:
    model: str
    median: float
    count: int
    source: str  # "annonces" (vues par Deal Sniper) ou "ebay" (échantillon d'occasions)
    truncated: bool = False  # médiane collée au prix max des recherches : la vraie cote est PLUS HAUTE
    quantity: int = 1        # lot : `median` vaut pour tout le lot
    bonus: float = 0.0       # configuration haut de gamme ou neuf : peut dépasser la médiane d'autant (0,2 = +20 %)

    @property
    def ceiling(self) -> float:
        """Prix que cette annonce-ci peut atteindre en état de marche."""
        return self.median * (1 + self.bonus)

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"model": self.model, "median": self.median, "count": self.count, "source": self.source}
        if self.truncated:
            data["truncated"] = True
        if self.quantity > 1:
            data["quantity"] = self.quantity
        if self.bonus:
            data["bonus"] = self.bonus
        return data


PriceRow = tuple[float, float | None]  # (prix, plafond de la recherche : 0 = aucun, None = inconnu)


def quote_from_rows(rows: list[PriceRow]) -> tuple[float, int, bool] | None:
    """(médiane, nombre d'annonces, tronquée) à partir de prix trouvés sous des plafonds différents.

    Les recherches sans plafond, puis les plus larges, donnent la vue la plus juste. On élargit l'échantillon aux
    recherches plus serrées tant que leur plafond ne déforme pas la médiane ; sinon on garde la vue la plus large.
    """
    unknown = [price for price, cap in rows if cap is None]
    # Plafond inconnu (prix enregistrés par une ancienne version) : tassés sous un maximum, ils sont suspects.
    squeezed = len(unknown) >= 8 and max(unknown) <= 1.25 * statistics.median(unknown)
    levels = sorted({(cap or float("inf")) if cap is not None else (max(unknown) if squeezed else float("inf"))
                     for _, cap in rows}, reverse=True)
    widest: tuple[float, int, bool] | None = None
    best: tuple[float, int, bool] | None = None
    for level in levels:
        prices = [price for price, cap in rows
                  if (float("inf") if cap == 0 or (cap is None and not squeezed) else
                      max(unknown) if cap is None else cap) >= level]
        median = central_median(prices)
        if median is None:
            continue
        truncated = median > TRUNCATED_RATIO * level
        widest = widest or (median, len(prices), truncated)
        if not truncated:
            best = (median, len(prices), False)
    return best or widest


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
        self.sites: dict[str, list[tuple[list[list[str]], float | None]]] = {}
        for name, site in (config.get("sites") or {}).items():
            site = site or {}
            searches = [*(common if site.get("common_searches", True) else []), *(site.get("searches") or [])]
            self.sites[name] = [(query_alternatives(str(s.get("query") or "")),
                                 float(s["max_price"]) if s.get("max_price") else None) for s in searches]

    def cap(self, site: str, title: str) -> float | None:
        """Plafond de la recherche la plus large qui a pu trouver ce titre ; 0 = sans plafond, None = inconnu."""
        searches = self.sites.get(site)
        if not searches:
            return None
        prices = ([p for words, p in searches if any(matches_all(title, w) for w in words)]
                  or [p for words, p in searches if any(matches_query(title, w) for w in words)]
                  or [p for _, p in searches])
        return 0.0 if any(p is None for p in prices) else max(p for p in prices if p is not None)


Sampler = Callable[[str], Awaitable[list[tuple[str, float]]]]


def free_score(ratio: float | None, desirable: bool = False) -> int:
    """Note du mode sans IA : le coût réel rapporté à l'achat max ; +1 pour une marque recherchée rentable."""
    if ratio is None:
        return 5
    score = 8 if ratio <= 0.9 else 7 if ratio <= 1 else 5 if ratio <= 1.25 else 4 if ratio <= 1.6 else 2
    return min(score + 1, 10) if desirable and ratio <= 1.6 else score


def free_estimate(ad: Ad, quote: Quote, haircut: float = 0.9, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Estimation SANS IA, à partir de la cote du marché seule (mode sans IA).

    Pas de diagnostic de panne ni de facilité : juste une revente et une marge fondées sur les prix réels.
    """
    resale = float(round(quote.median * haircut))
    cost = None if ad.price_mode == "enchere" else cost_of(ad, config)
    limit = highest_buy(quote.median)
    brand = bool(desirable_brand(ad))
    broken = not is_working(f"{ad.title} {ad.description[:200]}")
    return {
        "type_affaire": "reparation" if broken else "revente_directe",
        "score_rentabilite": free_score(price_ratio(cost.total, limit) if cost else None, brand),
        "panne_probable": "" if broken else "aucune",
        "valeur_revente_estimee": resale, "valeur_revente_ia": None,
        "marge_nette_estimee": float(round(net_margin(resale, cost.total))) if cost else None,
        "cout_piece_estime": 0.0, "valeur_typique": quote.median, "achat_max": limit, "source_revente": "cote",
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
        return device_key(ad.title, self.brands)

    def observation(self, ad: Ad) -> tuple[str, str, float, int, str, float | None] | None:
        """Ce que l'annonce apprend sur la cote : (uid, modèle, prix, en état de marche, site, plafond), ou None."""
        key = self.key(ad)
        if not key or ad.price is None or ad.price < max(self.min_price, 5) or ad.price_mode == "enchere":
            return None
        if not is_the_device(ad.title) or quantity(ad.title) != 1:
            return None
        # Prix hors port : c'est lui que touche le vendeur, donc vous à la revente.
        return (ad.uid, key, ad.price, int(is_working(f"{ad.title} {ad.description[:300]}")), ad.source,
                self.caps.cap(ad.source, ad.title))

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
        if unit is None:
            return None
        low, _ = reference_price(ad.title, self.config) or (0, 0)
        # Peu d'annonces, très au-dessous du repère de prix : échantillon douteux, même prudence qu'une cote tronquée.
        doubtful = unit.count < 10 and unit.median < 0.7 * low
        return replace(unit, median=unit.median * count, quantity=count, truncated=unit.truncated or doubtful,
                       bonus=spec_bonus(f"{ad.title} {ad.description[:300]}", key))

    async def _quote(self, key: str) -> Quote | None:
        found = quote_from_rows(await self.db.price_rows(key, LOCAL_DAYS))
        local = Quote(key, found[0], found[1], "annonces", found[2]) if found else None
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
