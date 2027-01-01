"""Bénéfice espéré : ce qu'une annonce rapporterait en moyenne, en restant prudent. C'est lui qui fait le classement.

Classer par bénéfice affiché met en tête… les valeurs surestimées : plus l'estimation se trompe vers le haut, plus
l'annonce paraît belle. Cinq corrections, essayées sur des milliers d'annonces simulées de valeur connue :
- valeur prudente : l'estimation est ramenée vers ce que le prix demandé laisse deviner (un vendeur sait à peu près ce
  que vaut son objet), d'autant plus que sa source est fragile ;
- réparation : elle ne réussit pas toujours ; ratée, l'appareil se revend pour pièces (dans un PC, la mémoire et le
  disque seuls valent parfois plus que le reste) ;
- prix trop beau : arnaque ou contrefaçon possible, moins grave sur un site qui protège l'achat ;
- négociation : une remise de 10 % s'obtient souvent, une de 30 % rarement ;
- remise en main propre : la route et le temps comptent (60 km pour gagner 20 €, non ; pour 200 €, oui).

Ce calcul ne change ni l'achat max ni le bénéfice affichés (costs.py) : il sert à trier.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from .costs import RESALE_COSTS, net_margin
from .utils.text import normalize

# Part de l'estimation gardée dans la valeur prudente, selon d'où elle vient (le reste : déduit du prix demandé).
DEEP_TRUST = {"élevée": 0.95, "moyenne": 0.85}  # prix vérifiés sur le web par l'analyse approfondie
QUOTE_TRUST, REFERENCE_TRUST = 0.90, 0.85       # cote de nombreuses annonces ; prix de référence
FEW_ADS_TRUST, SIMILAR_TRUST = 0.75, 0.65       # quelques annonces du modèle ; même genre, annonces semblables
AI_TRUST = 0.50                                 # aucun prix réel : l'IA seule
SOLID = 8       # nombre d'annonces à partir duquel une cote est solide
FRAGILE = 0.70  # en dessous, la valeur est à confirmer quand le prix frôle l'achat max

ASKED, ASKED_BROKEN = 0.85, 0.65  # prix demandé / valeur en marche ; en panne : (prix + pièce) / valeur réparé
KNOWN_FAULT, UNKNOWN_FAULT = (0.55, 0.04), (0.25, 0.05)  # chances de réparer : (base, par point de facilité)
FOR_PARTS = 0.25   # réparation ratée : revente pour pièces, en part de la valeur…
SALVAGED = 0.7     # … ou sa mémoire et son disque, s'ils valent plus (moins les frais, et ceux qui ne marchent plus)
WASTED_PART = 0.5  # la pièce achetée n'est perdue qu'une fois sur deux (on voit souvent avant de l'acheter)
# (prix / valeur, risque) : annoncé en marche mais beaucoup trop bon marché, c'est souvent une arnaque, un défaut caché
# ou autre chose que l'appareil. Reliés par des droites.
TOO_CHEAP = ((0.08, 0.85), (0.15, 0.65), (0.25, 0.38), (0.35, 0.16), (0.50, 0.04), (0.65, 0.0))
DISCOUNTS = ((0.0, 1.0), (0.10, 0.6), (0.20, 0.3), (0.30, 0.1))  # (remise demandée, chance de l'obtenir)
WIN_AUCTION = 0.35  # chance d'emporter une enchère sans dépasser l'achat max
NEARBY, TRAVEL = 10, 0.55  # au-delà de 10 km : € par km de distance, aller-retour compris (carburant et temps)

UNKNOWN_FAULT_RE = re.compile(r"inconnu|indetermin|non precis|a diagnostiquer|\?")
COPIED_RE = re.compile(r"\b(?:airpods|galaxy buds|jbl|beats|airwrap|supersonic)\b")  # contrefaits en masse…
COPIED = ((0.30, 0.95), (0.45, 0.75), (0.60, 0.30), (0.70, 0.0))  # … surtout quand ils sont bien trop bon marché
COPY_ALERT = 0.30  # risque à partir duquel « contrefaçon possible » est affiché


@dataclass(frozen=True)
class Prospect:
    gain: float   # bénéfice espéré (€), au prix demandé ou négocié
    share: float  # le même, rapporté à l'argent mis (achat + pièce)
    value: float  # revente typique, estimation prudente
    odds: float   # chances de réussir la réparation (1 : rien à réparer)
    risk: float   # risque d'arnaque ou de contrefaçon deviné au prix


def curve(points: Sequence[tuple[float, float]], x: float) -> float:
    """Valeur en x de la ligne brisée qui relie ces points."""
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def trust_of(market: Mapping[str, Any], deep: Mapping[str, Any], reference: Any = None) -> float:
    """Confiance dans la revente typique : prix vérifiés > vraie cote > repère > genre, annonces semblables > IA."""
    if deep.get("revente_typique") or deep.get("revente_basse"):
        return DEEP_TRUST.get(str(deep.get("confiance")), SIMILAR_TRUST)
    if market.get("high"):
        return SIMILAR_TRUST
    if market.get("median") and not market.get("truncated"):
        if int(market.get("count") or 0) >= SOLID:
            return QUOTE_TRUST
        return REFERENCE_TRUST if market.get("completed") else FEW_ADS_TRUST
    if reference:
        return REFERENCE_TRUST
    return SIMILAR_TRUST if market.get("median") else AI_TRUST


def repair_odds(analysis: Mapping[str, Any]) -> float:
    """Chances de réussir la réparation, d'après la panne et sa facilité."""
    if analysis.get("type_affaire") != "reparation":
        return 1.0
    fault = str(analysis.get("panne_probable") or "").strip().lower()
    ease = analysis.get("facilite_reparation")
    base, step = UNKNOWN_FAULT if not fault or UNKNOWN_FAULT_RE.search(fault) else KNOWN_FAULT
    return min(0.95, base + step * float(5 if ease is None else ease))


@lru_cache(maxsize=8192)  # relu à chaque affichage de la liste
def _often_copied(title: str) -> bool:
    return COPIED_RE.search(normalize(title)) is not None


def copy_risk(title: str, price: float, value: float) -> float:
    """Risque de contrefaçon : objet souvent copié, vendu bien moins cher que l'original d'occasion."""
    return curve(COPIED, price / value) if _often_copied(title) else 0.0


def trip_cost(distance: float | None) -> float:
    """Aller chercher l'objet : carburant et temps, aller-retour."""
    return TRAVEL * max(0.0, (distance or 0) - NEARBY)


def prospect(title: str, price: float, cost: float, typical: float, piece: float, trust: float,
             analysis: Mapping[str, Any], *, limit: float | None = None, auction: bool = False,
             protected: bool = False, suspect: bool = True, trip: float = 0.0, spare: float = 0.0) -> Prospect:
    """Bénéfice espéré d'une annonce affichée `price` € (`cost` tout compris) et estimée `typical` €.

    `limit` : achat max, utile pour une enchère ; `suspect` : un prix très bas doit-il inquiéter (pas pour une
    pièce) ? ; `trip` : coût du déplacement quand il faut aller chercher l'objet ; `spare` : ce que valent, vendues
    seules, les pièces d'un PC en panne (parts.salvage)."""
    odds = repair_odds(analysis)
    works = odds == 1.0
    asked = cost / ASKED if works else (cost + piece) / ASKED_BROKEN
    value = math.exp(trust * math.log(max(1.0, typical)) + (1 - trust) * math.log(max(1.0, asked)))
    risk = 0.0
    if works and suspect and not auction:
        risk = max(curve(TOO_CHEAP, price / value), copy_risk(title, price, value))

    def gain(paid: float) -> float:
        done = net_margin((1 - RESALE_COSTS) * value, paid, piece)
        failed = max(FOR_PARTS * value, SALVAGED * spare) - paid - WASTED_PART * piece
        lost = 5.0 if protected else paid
        return (1 - risk) * (odds * done + (1 - odds) * failed) - risk * lost - trip

    if auction:  # le prix va monter : au mieux on l'emporte, quelque part sous l'achat max
        paid = max(cost, (cost + (limit or 0)) / 2)
        best = WIN_AUCTION * gain(paid), paid
    else:
        best = max((chance * gain(cost - discount * price), cost - discount * price) for discount, chance in DISCOUNTS)
    return Prospect(best[0], best[0] / max(15.0, best[1] + piece), value, odds, risk)
