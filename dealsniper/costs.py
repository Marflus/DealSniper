"""Une seule règle d'argent pour toute l'application : ce qu'un achat coûte vraiment, le bénéfice visé et le
prix à ne pas dépasser.

La note rapide, l'analyse approfondie, le classement, la négociation et les achats s'en servent tous : une carte
« à acheter » ne peut plus être contredite par sa fiche.

- coût réel = prix + port + frais acheteur obligatoires (Vinted : 5 % + 0,70 €, ajoutés au paiement) ;
- bénéfice net = revente − 10 % (frais, négociation) − pièce − coût réel ;
- achat max = le coût réel qui laisse encore la marge visée : 30 % de la revente, au moins 10 €.

Les frais se règlent dans config.yaml (`fees`). Le port Vinted n'est pas donné dans la liste : il est estimé.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .config import DEFAULT_FEES
from .models import SHIPPING_SITES, Ad

RESALE_COSTS = 0.10  # frais et négociation à la revente
TARGET_SHARE = 0.30  # bénéfice net visé : 30 % de la revente…
TARGET_MIN = 10      # … et au moins 10 € (choix de Marius : un objet revendu 25 € peut encore valoir le coup)
NEGOTIABLE = 1.25    # jusqu'à 25 % au-dessus de l'achat max, une négociation peut suffire


def target_profit(typical: float | None) -> float:
    """Bénéfice net visé (€) : proportionnel à la revente (un fixe de +30 € rendait les petits objets
    impossibles à acheter : achat max négatif pour une revente de 25 €)."""
    return round(max(TARGET_MIN, TARGET_SHARE * float(typical or 0)))


def max_buy(typical: float | None, piece: float = 0.0) -> float | None:
    """Coût total à ne pas dépasser pour viser la marge : revente − 10 % (frais, négociation) − pièce
    − marge visée (30 % de la revente, au moins 10 €)."""
    return round(typical * (1 - RESALE_COSTS) - piece - target_profit(typical)) if typical else None


def net_margin(resale: float, cost: float, piece: float = 0.0) -> float:
    """Bénéfice net d'un achat à `cost` revendu `resale`."""
    return round(resale - cost - piece - RESALE_COSTS * resale, 2)


@dataclass(frozen=True)
class Cost:
    """Ce que l'achat coûte vraiment."""

    total: float
    fees: float = 0.0        # frais acheteur ajoutés par le site au paiement
    shipping: float = 0.0    # port, affiché ou estimé
    estimated: bool = False  # port estimé (le site ne le donne pas dans sa liste)

    def as_dict(self) -> dict[str, Any]:
        return {"total": self.total, "fees": self.fees, "shipping": self.shipping, "estimated": self.estimated}


def _rule(source: str, shipping: float | None, config: dict[str, Any] | None) -> dict[str, Any] | None:
    """Frais du site pour un achat livré ; None s'il n'y en a pas (remise en main propre, site sans frais)."""
    if shipping is None and source not in SHIPPING_SITES:
        return None
    rule = (config or {}).get("fees", DEFAULT_FEES) or {}
    return rule.get(source) or None


def _parts(rule: dict[str, Any]) -> tuple[float, float, float]:
    percent, fixed, shipping = (float(rule.get(k) or 0) for k in ("percent", "fixed", "shipping"))
    return percent / 100, fixed, shipping


def purchase_cost(price: float | None, shipping: float | None, source: str,
                  config: dict[str, Any] | None = None) -> Cost | None:
    """Coût réel d'une annonce ; None si son prix est inconnu."""
    if price is None:
        return None
    rule = _rule(source, shipping, config)
    if rule is None:
        return Cost(round(price + (shipping or 0), 2), shipping=shipping or 0.0)
    percent, fixed, usual = _parts(rule)
    fees = round(price * percent + fixed, 2)
    port = shipping or usual  # 0 ou None : envoi possible, tarif non affiché
    return Cost(round(price + fees + port, 2), fees, port, estimated=not shipping and port > 0)


def cost_of(ad: Ad | dict[str, Any], config: dict[str, Any] | None = None) -> Cost | None:
    """Coût réel d'une annonce (objet ou dictionnaire de l'interface)."""
    if isinstance(ad, Ad):
        return purchase_cost(ad.price, ad.shipping, ad.source, config)
    return purchase_cost(ad.get("price"), ad.get("shipping"), str(ad.get("source") or ""), config)


def offer_for(limit: float | None, shipping: float | None, source: str,
              config: dict[str, Any] | None = None) -> float | None:
    """Prix à proposer au vendeur pour que l'achat complet (port, frais) ne dépasse pas `limit`."""
    if limit is None:
        return None
    rule = _rule(source, shipping, config)
    if rule is None:
        return float(math.floor(limit - (shipping or 0)))
    percent, fixed, usual = _parts(rule)
    return float(math.floor((limit - fixed - (shipping or usual)) / (1 + percent) + 1e-9))


def price_ratio(cost: float, limit: float | None) -> float:
    """Coût réel rapporté à l'achat max : 1 = pile la marge visée, 0,5 = deux fois moins cher, 1,3 = trop cher.
    Quand aucun prix ne laisse la marge (achat max nul ou négatif) : 9."""
    if limit is None or limit <= 0:
        return 9.0
    return min(9.0, cost / limit)


def cap_score(score: int, ratio: float) -> int:
    """Note plafonnée par le prix : au-dessus de l'achat max, 6/10 au plus ; trop cher même en négociant, 4/10."""
    if ratio > NEGOTIABLE:
        return min(score, 4)
    return min(score, 6) if ratio > 1 else score
