"""Classement unique et explicable : « quelle annonce regarder en premier ? »

Un indice de 0 à 100 et un verdict, les mêmes partout : liste, résultats de recherche, tri rapide, ordre des
notifications, choix des fiches à lire. Avant, chaque écran triait à sa façon et des dizaines d'annonces notées 7/10
arrivaient à égalité.

Verdict, d'après le coût réel (port et frais compris) comparé à l'achat max (costs.py : marge visée de 30 %, au moins
10 €) :
- à acheter  : au prix affiché, la marge visée est atteinte et rien d'inquiétant ;
- à vérifier : le prix est bon, mais un point est à contrôler d'abord (panne inconnue, prix trop beau, enchère…) ;
- à négocier : jusqu'à 25 % trop cher, un prix à proposer est donné ;
- à passer   : trop cher même en négociant, ou risque d'arnaque élevé d'après l'onglet Analyse.

Indice : le prix (50 points), le bénéfice en euros (25), la facilité de revente (10), puis des points en plus ou en
moins (réparation, fiabilité de l'estimation, risques, fraîcheur, distance, goûts). Chaque verdict a sa plage, pour que
le tri et l'étiquette ne se contredisent jamais. Les raisons les plus lourdes sont données en clair.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from textwrap import shorten
from typing import Any

from .analyzer import typical_of
from .catalog import known_model, spec_bonus
from .costs import NEGOTIABLE, cost_of, max_buy, net_margin, offer_for, price_ratio
from .filters import BRAND_SIGNAL, SHIP_UNKNOWN
from .market import is_working
from .models import SHIPPING_SITES, UNKNOWN_SHIPPING_SITES, Ad
from .reference import reference_price
from .utils.text import normalize

BUY, CHECK, BARGAIN, PASS = "acheter", "verifier", "negocier", "passer"
LABELS = {BUY: "À acheter", CHECK: "À vérifier", BARGAIN: "À négocier", PASS: "À passer"}
BANDS = {BUY: (60, 100), CHECK: (40, 79), BARGAIN: (30, 69), PASS: (0, 39)}  # plage d'indice de chaque verdict

# Courbes : (valeur, points), reliées par des droites.
VALUE = ((0.5, 50), (1.0, 34), (1.25, 18), (1.6, 6), (2.2, 0))              # coût réel / achat max
GAIN = ((0, 0), (10, 3), (20, 6), (40, 11), (70, 16), (100, 20), (150, 25))  # bénéfice net au prix affiché (€)
AI_NOTE = {1: -15, 2: -15, 3: -12, 4: -8, 5: -4, 6: 0, 7: 2, 8: 4, 9: 5, 10: 6}
SOLID = 8  # nombre d'annonces à partir duquel une cote est solide
# Prix si bas qu'il faut se méfier (part de la valeur) ; l'achat est protégé sur Vinted et eBay.
TOO_GOOD, TOO_GOOD_PROTECTED = 0.30, 0.22
UNKNOWN_FAULT = re.compile(r"inconnu|indetermin|non precis|a diagnostiquer|\?")

Reason = tuple[float, str]


def _curve(points: Sequence[tuple[float, float]], x: float) -> float:
    if x <= points[0][0]:
        return points[0][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:], strict=False):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return points[-1][1]


def _hours_since(stamp: Any, now: datetime) -> float | None:
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (now - (when if when.tzinfo else when.replace(tzinfo=UTC))).total_seconds() / 3600


def is_accessory(signals: Sequence[str] | None) -> bool:
    """Jeu, pièce ou accessoire vendu seul (signal posé par filters.check)."""
    return any(s.startswith(("jeu ou accessoire", "pièce ou accessoire")) for s in signals or ())


def taste_points(tastes: Mapping[str, tuple[int, int]] | None, category: str | None) -> float:
    """−5 à +5 selon vos favoris et achats (et, trois fois moins, vos masquées) dans cette catégorie."""
    liked, hidden = (tastes or {}).get(category or "?", (0, 0))
    disliked = 0.3 * hidden  # on masque souvent pour le prix, pas parce que la catégorie déplaît
    return 5 * (liked - disliked) / (liked + disliked + 4)


def expected_value(ad: Ad, config: dict[str, Any] | None = None) -> float | None:
    """Revente typique attendue avant toute analyse : cote du modèle (avec sa configuration), sinon repère de prix."""
    market = ad.market or {}
    ref = reference_price(ad.title, config)
    if market.get("median") and not (market.get("truncated") and ref):
        return float(market["median"]) * (1 + float(market.get("bonus") or 0))
    if ref:
        return sum(ref) / 2 * (1 + spec_bonus(f"{ad.title} {ad.description[:300]}", known_model(ad.title) or ""))
    return None


def promise(ad: Ad, config: dict[str, Any] | None = None) -> tuple[bool, bool, float, float]:
    """Ordre d'analyse (le plus petit d'abord), utile quand le budget IA ou le plafond d'annonces s'arrête en route :
    veilles, puis appareils les mieux placés face à leur valeur, puis pièces et accessoires. Avant, les moins chères
    passaient d'abord : un support à 6 € devant un ThinkPad T480 à 90 €."""
    cost, typical = cost_of(ad, config), expected_value(ad, config)
    accessory = is_accessory(ad.signals)
    ratio = 1.0  # valeur inconnue : après les bonnes affaires probables, avant ce qui est trop cher
    if cost and typical and not accessory:
        piece = 0.0 if is_working(f"{ad.title} {ad.description[:300]}") else 0.15 * typical
        ratio = price_ratio(cost.total, max_buy(typical, piece))
    hints = [s for s in ad.signals if s != SHIP_UNKNOWN and not is_accessory([s])]
    return (not ad.watched, accessory, round(ratio - 0.05 * min(3, len(hints)), 3), cost.total if cost else 1e9)


def rank_item(item: Mapping[str, Any], config: dict[str, Any] | None = None,
              tastes: Mapping[str, tuple[int, int]] | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Indice, verdict et raisons d'une annonce (dictionnaire de l'interface, marge et note déjà à jour)."""
    now = now or datetime.now(UTC)
    analysis: Mapping[str, Any] = item.get("analysis") or {}
    market: Mapping[str, Any] = item.get("market") or {}
    deep: Mapping[str, Any] = item.get("market_deep") or {}
    source = str(item.get("source") or "")
    auction = item.get("price_mode") == "enchere"
    signals = item.get("signals") or []
    description = str(item.get("description") or "")
    reference = None if deep or market.get("median") else reference_price(str(item.get("title") or ""), config)

    cost = cost_of(dict(item), config)
    typical, piece = _worth(item, analysis, market, deep, reference)
    limit = max_buy(typical, piece) if typical else None
    ratio = price_ratio(cost.total, limit) if cost and typical else None
    margin = analysis.get("marge_nette_estimee")
    if margin is None and cost and typical:
        margin = net_margin(0.9 * typical, cost.total, piece)

    good: list[Reason] = []
    bad: list[Reason] = []

    def add(points: float, text: str) -> None:
        (good if points > 0 else bad).append((points, text))

    points = 0.0
    if ratio is not None and typical and cost:
        points += _curve(VALUE, ratio) + _curve(GAIN, max(0.0, margin or 0))
        under = round(100 * (1 - cost.total / typical))
        if ratio <= 1:
            add(50 - 30 * ratio, f"{under} % sous sa valeur")
        elif limit and limit > 0:
            add(-20 * ratio, f"{cost.total - limit:.0f} € au-dessus de l'achat max")
        else:
            add(-30, "aucun prix ne laisse de marge")
    else:
        points += 20
        add(-9, "prix à demander" if cost is None else "valeur inconnue")

    checks: list[str] = []  # ce qui empêche de dire « à acheter » les yeux fermés
    points += _sale(analysis, add) + _repair(analysis, add, checks)
    points += _trust(analysis, market, deep, reference, description, add, checks)
    points += _risks(item, analysis, deep, source, auction, cost.total if cost else None, typical, add, checks)
    points += _delivery(item, source, add)
    points += _moment(item, now, add)
    if is_accessory(signals):
        points -= 10
        add(-10, "pièce ou accessoire seul")
        checks.append("pièce ou accessoire")
    brand = next((s.split(":", 1)[1].strip() for s in signals if s.startswith(BRAND_SIGNAL)), None)
    if brand:
        points += 2
        add(2, "marque recherchée")
    if item.get("watched"):
        points += 6
        add(6, "correspond à une veille")
    taste = taste_points(tastes, item.get("category"))
    points += taste
    if taste >= 1.5:
        add(taste, "catégorie que vous aimez")

    ai_note = _ai_note(analysis)
    scam = (deep.get("arnaque") or {}).get("niveau") == "élevé"
    if scam:
        verdict = PASS  # aucun prix ne rattrape une arnaque probable
    elif ratio is None:
        verdict = CHECK
    elif ratio > (1 if auction else NEGOTIABLE) or (ai_note is not None and ai_note <= 2 and not deep):
        verdict = PASS  # une enchère déjà au-dessus de l'achat max ne redescendra pas
    elif ratio > 1:
        verdict = BARGAIN
    else:
        verdict = CHECK if checks else BUY
    low, high = BANDS[verdict]
    index = min(high, max(low, points))
    if ratio is None:
        index = min(index, 55)
    if scam:
        index = min(index, 10)
    offer = offer_for(limit, item.get("shipping"), source, config) if limit and limit > 0 else None
    offer = offer if offer and offer > 0 else None
    check = checks[0] if verdict == CHECK and checks else None
    paid = "" if cost is None else _euros(cost.total) + (" tout compris" if cost.total > float(item["price"]) else "")
    headline, advice = _advice(verdict, ratio, cost is not None, paid, limit, offer, auction, check)
    if scam:
        headline = "À éviter : risque d'arnaque élevé"
        advice = "Quel que soit le prix, ne payez rien avant d'avoir vu et essayé l'objet."
    return {
        "index": round(index), "order": round(index + min(200, max(-100, points)) / 1000, 4),  # départage les égalités
        "verdict": verdict, "label": LABELS[verdict], "check": check, "headline": headline, "advice": advice,
        "limit": limit if limit and limit > 0 else None, "offer": offer,
        "ratio": None if ratio is None else round(ratio, 2), "margin": margin,
        "plus": [text for _, text in sorted(good, reverse=True)[:4]],
        "minus": [text for _, text in sorted(bad)[:4]],
    }


def _euros(value: float) -> str:
    return f"{value:,.0f}\u00a0€".replace(",", "\u202f")  # insécable : jamais « € » seul à la ligne


def _advice(verdict: str, ratio: float | None, priced: bool, paid: str, limit: float | None, offer: float | None,
            auction: bool, check: str | None) -> tuple[str, str]:
    """Verdict en clair : (titre, phrase), les mêmes sur la carte, la fiche et l'onglet Analyse."""
    if limit is None or ratio is None:
        if priced:
            return "Valeur inconnue", "L'analyse approfondie peut chercher son vrai prix de revente."
        return "Prix à demander", f"Intéressant jusqu'à {_euros(offer)}." if offer else "Aucun prix dans l'annonce."
    if limit <= 0:
        return "À passer", "Aucun prix d'achat ne laisse la marge visée."
    top = _euros(limit)
    if auction:
        if verdict == PASS:
            return "À passer", f"L'enchère dépasse déjà l'achat max ({top})."
        return f"Enchérir jusqu'à {_euros(offer or limit)}", "Au-delà, la marge visée n'est plus atteinte."
    if verdict == BUY:
        return "À acheter", f"{paid} pour un achat max de {top} : la marge visée est là."
    if verdict == CHECK:
        return f"À vérifier : {check}", f"Bon prix ({paid} pour un achat max de {top}), ce point est à contrôler avant."
    if verdict == BARGAIN:
        over = f"{paid}, soit {_euros(ratio * limit - limit)} au-dessus de l'achat max ({top})."
        return (f"À négocier : proposez {_euros(offer)}" if offer else "À négocier"), over
    if ratio <= NEGOTIABLE:
        return "À passer", "Le prix est bon, mais l'IA y voit un gros risque (panne lourde, lot douteux…)."
    return "À passer", f"Trop cher : {paid} pour un achat max de {top}."


def rank_ad(ad: Ad, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Classement d'une annonce fraîchement analysée (notifications, choix des fiches à lire)."""
    return rank_item(ad.to_dict(), config)


def order_key(item: Mapping[str, Any]) -> tuple[bool, float, float]:
    """Clé de tri d'une annonce classée (`rank`) : disparues à la fin, puis indice, puis bénéfice."""
    rank = item.get("rank") or {}
    return bool(item.get("gone")), -(rank.get("order") or 0), -(rank.get("margin") or 0)


def mark_copies(items: list[dict[str, Any]]) -> None:
    """Annonce remise en ligne à l'identique sur le même site : une seule carte (`copies` : liens des autres),
    les doublons portent `copy_of`. Un titre très court (« PS5 ») ne suffit pas à dire que c'est la même.
    La carte gardée est celle dont vous avez déjà décidé : masquée une fois, l'annonce ne revient pas par sa copie."""
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for item in items:
        title = normalize(str(item.get("title") or ""))
        if item.get("price") is not None and len(title.split()) >= 3:
            key = (item.get("status"), item.get("source"), title, item["price"], item.get("location"),
                   (item.get("seller") or {}).get("name"))
            groups.setdefault(key, []).append(item)
    for same in groups.values():
        best, *others = sorted(same, key=lambda i: (not i.get("hidden"), bool(i.get("gone")), not i.get("favorite"),
                                                    not i.get("reviewed"), order_key(i)))
        if others:
            best["copies"] = [{"uid": o["uid"], "url": o["url"]} for o in others]
        for other in others:
            other["copy_of"] = best["uid"]


# ---------- Composantes de l'indice ----------

def _worth(item: Mapping[str, Any], analysis: Mapping[str, Any], market: Mapping[str, Any], deep: Mapping[str, Any],
           reference: tuple[int, int] | None) -> tuple[float | None, float]:
    """(revente typique, coût des pièces) : prix vérifiés, sinon analyse de l'IA, sinon cote ou repère."""
    if checked := deep.get("revente_typique") or deep.get("revente_basse"):
        return float(checked), float(analysis.get("cout_piece_estime") or 0)
    if analysis.get("valeur_revente_estimee"):
        return typical_of(dict(analysis)), float(analysis.get("cout_piece_estime") or 0)
    if item.get("status") == "rejected" and is_accessory(item.get("signals")):
        return None, 0.0
    if market.get("median"):
        return float(market["median"]) * (1 + float(market.get("bonus") or 0)), 0.0
    return (sum(reference) / 2, 0.0) if reference else (None, 0.0)


def _ai_note(analysis: Mapping[str, Any]) -> int | None:
    """Note de l'IA avant plafonnement par le prix ; ignorée si elle avait sous-estimé le modèle."""
    if not analysis or analysis.get("sans_ia"):
        return None
    note = analysis.get("score_ia", analysis.get("score_rentabilite"))
    if note is None:
        return None
    if typical_of(dict(analysis)) > float(analysis.get("valeur_revente_ia") or 1e9) + 0.01:
        return max(int(note), 6)
    return int(note)


def _sale(analysis: Mapping[str, Any], add) -> float:
    ease = analysis.get("facilite_vente")
    if ease is None:
        return 5.0
    if ease >= 8:
        add(4 + ease / 5, "se revend vite")
    elif ease <= 4:
        add(ease - 9, "difficile à revendre")
    return (int(ease) - 1) * 10 / 9


def _repair(analysis: Mapping[str, Any], add, checks: list[str]) -> float:
    if not analysis:
        return 0.0
    if analysis.get("type_affaire") != "reparation":
        add(3, "rien à réparer")
        return 5.0
    fault = str(analysis.get("panne_probable") or "").strip().lower()
    ease = analysis.get("facilite_reparation")
    points = 0.0
    if not fault or UNKNOWN_FAULT.search(fault):
        points -= 5
        add(-8, "panne inconnue")
        checks.append("panne inconnue")
    if ease is not None and ease <= 4:
        add(-9, "réparation difficile")
        checks.append("réparation difficile")
        return points - 8
    if ease is not None and ease >= 8:
        add(4, "réparation facile")
        return points + 3
    return points


def _trust(analysis: Mapping[str, Any], market: Mapping[str, Any], deep: Mapping[str, Any],
           reference: tuple[int, int] | None, description: str, add, checks: list[str]) -> float:
    """Peut-on croire l'estimation ? Prix réels vérifiés > cote solide > repère > avis de l'IA seule."""
    points = 0.0
    count = int(market.get("count") or 0)
    if deep:
        level = deep.get("confiance")
        points += {"élevée": 8, "moyenne": 4}.get(str(level), -4)
        if level == "faible":
            add(-7, "analyse approfondie peu sûre")
            checks.append("peu de prix réels trouvés")
        else:
            add(7, "prix vérifiés sur le web")
    elif market.get("high"):  # modèle inconnu, comparé aux annonces de la même recherche
        add(2, f"comparée à {count} annonces semblables")
        if analysis.get("sans_ia"):
            checks.append("valeur approximative")
    elif count >= SOLID and not market.get("truncated"):
        points += 4
        add(5, f"cote fiable ({count} annonces)")
    elif market.get("completed"):
        points += 3
        add(3, "cote et prix de référence")
    elif market or reference:
        points += 1
    else:
        points -= 4
        add(-3, "valeur estimée par l'IA seule")
    note = _ai_note(analysis)
    if note is not None and not deep:
        points += AI_NOTE.get(note, 0)
        if note <= 4:
            add(-10, "l'IA y voit un risque")
            checks.append("l'IA y voit un risque")
    # Description utile : la liste Vinted donne seulement « État : … | Marque : … | Taille : … »
    told = re.sub(r"(?:^|\|)\s*(?:marque|taille|modèle|modele|couleur)\s*:[^|]*", "", description, flags=re.IGNORECASE)
    if analysis and len(told.strip()) < 15 and not deep:
        points -= 3
        add(-4, "peu d'informations sur l'état")
    return points


def _risks(item: Mapping[str, Any], analysis: Mapping[str, Any], deep: Mapping[str, Any], source: str, auction: bool,
           cost: float | None, typical: float | None, add, checks: list[str]) -> float:
    points = 0.0
    if auction:
        points -= 6
        add(-7, "enchère : le prix va monter")
        checks.append("enchère en cours")
    seller = item.get("seller") or {}
    positive, reviews = seller.get("positive_pct"), seller.get("reviews")
    if positive is not None and float(positive) < 95:
        points -= 6
        add(-7, f"vendeur à {float(positive):.0f} % d'avis positifs")
        checks.append("vendeur mal noté")
    elif reviews is not None and int(reviews) < 5:
        points -= 4
        add(-5, "vendeur avec très peu d'avis")
    protected = source in SHIPPING_SITES or source == "ebay"
    threshold = TOO_GOOD_PROTECTED if protected else TOO_GOOD
    works = analysis.get("type_affaire") != "reparation"
    if cost and typical and works and not auction and not is_accessory(item.get("signals")) \
            and cost < threshold * typical:
        points -= 10
        add(-11, "prix anormalement bas")
        checks.append("prix anormalement bas")
    scam = (deep.get("arnaque") or {}).get("niveau")  # onglet Analyse
    if scam == "élevé":
        points -= 20
        add(-20, "risque d'arnaque élevé")
    elif scam == "moyen":
        points -= 4
        add(-5, "risque d'arnaque moyen")
    photo = deep.get("photo") or {}
    if photo.get("etat") == "mauvais":
        points -= 6
        add(-8, "photo : état mauvais")
        checks.append("photo : état mauvais")
    elif alerts := photo.get("alertes"):  # déjà comptées dans la revente vérifiée : à savoir, sans pénalité
        add(-6, "photo : " + shorten(str(alerts[0]), 60, placeholder="…"))
    return points


def _delivery(item: Mapping[str, Any], source: str, add) -> float:
    distance = item.get("distance_km")
    if item.get("shippable") or source in SHIPPING_SITES or item.get("shipping") is not None:
        return 1.0 if distance is not None and distance <= 15 else 0.0
    if distance is not None:
        if distance <= 15:
            add(4, f"à {distance:.0f} km")
            return 3.0
        if distance > 50:
            add(-5 - distance / 50, f"à {distance:.0f} km, sans envoi")
            return -15.0 if distance > 200 else -8.0 if distance > 100 else -3.0
        return 0.0
    if source in UNKNOWN_SHIPPING_SITES:
        add(-2, "envoi non précisé")
        return -3.0
    return 0.0


def _moment(item: Mapping[str, Any], now: datetime, add) -> float:
    """Fraîcheur (les meilleures affaires partent en quelques heures) et baisse de prix récente."""
    points = 0.0
    age = _hours_since(item.get("first_seen") or item.get("seen_at"), now)
    if age is not None:
        if age < 6:
            points += 4
            add(3, "vient d'arriver")
        elif age < 24:
            points += 2
        elif age > 30 * 24:
            points -= 6
            add(-4, f"vue il y a {age / 24:.0f} jours")
        elif age > 14 * 24:
            points -= 3
            add(-3, f"vue il y a {age / 24:.0f} jours")
    drop = item.get("price_drop") or {}
    since = _hours_since(drop.get("at"), now)
    if drop and since is not None and since < 7 * 24:
        points += 4
        add(6, f"prix baissé de {drop['from'] - drop['to']:.0f} €")
    return points
