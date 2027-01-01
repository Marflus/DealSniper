"""Classement unique et explicable : « quelle annonce regarder en premier ? »

Un indice de 0 à 100 et un verdict, les mêmes partout : liste, résultats de recherche, tri rapide, ordre des
notifications, choix des fiches à lire. Avant, chaque écran triait à sa façon et des dizaines d'annonces notées 7/10
arrivaient à égalité.

Verdict, d'après le coût réel (port et frais compris) comparé à l'achat max (costs.py : marge visée de 30 %, au moins
10 €) :
- à acheter  : au prix affiché, la marge visée est atteinte et rien d'inquiétant ;
- à vérifier : le prix est bon, mais un point est à contrôler d'abord (panne inconnue, prix trop beau, valeur estimée
  par l'IA seule et prix proche de l'achat max, photo qui dément l'annonce, enchère…) ;
- à négocier : jusqu'à 25 % trop cher, un prix à proposer est donné ;
- à passer   : trop cher même en négociant, ou risque d'arnaque élevé d'après l'onglet Analyse.

Indice : le bénéfice espéré, calculé prudemment (prospect.py), en euros et rapporté à l'argent mis, puis quelques
points en plus ou en moins (facilité de revente, risques, fraîcheur, distance, goûts). Chaque verdict a sa plage, pour
que le tri et l'étiquette ne se contredisent pas. Les raisons les plus lourdes sont données en clair.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from functools import lru_cache
from textwrap import shorten
from typing import Any

from .analyzer import typical_of
from .catalog import quantity
from .costs import NEGOTIABLE, cost_of, max_buy, net_margin, offer_for, price_ratio
from .filters import BRAND_SIGNAL, SHIP_UNKNOWN, catch_in_text
from .market import guess_repair, is_working, stated_flaw
from .models import SHIPPING_SITES, UNKNOWN_SHIPPING_SITES, Ad
from .parts import configured, salvage
from .photos import OTHER_OBJECT, photo_doubt
from .prospect import (
    COPY_ALERT,
    FRAGILE,
    SALVAGED,
    SOLID,
    UNKNOWN_FAULT_RE,
    copy_risk,
    curve,
    prospect,
    trip_cost,
    trust_of,
)
from .reference import reference_price
from .tastes import Tastes, taste_of
from .utils.text import normalize

BUY, CHECK, BARGAIN, PASS = "acheter", "verifier", "negocier", "passer"
LABELS = {BUY: "À acheter", CHECK: "À vérifier", BARGAIN: "À négocier", PASS: "À passer"}
BANDS = {BUY: (50, 100), CHECK: (40, 85), BARGAIN: (30, 75), PASS: (0, 39)}  # plage d'indice de chaque verdict

# Courbes : (valeur, points), reliées par des droites.
GAIN = ((-30, 0), (0, 10), (10, 20), (20, 27), (40, 39), (70, 50), (100, 57), (150, 65), (250, 72))  # espéré (€)
RETURN = ((0, 0), (0.25, 11), (0.5, 21), (1, 32), (2, 40), (4, 45))  # le même, rapporté à l'argent mis
UNKNOWN = 44  # prix ou valeur inconnus : après les bonnes affaires, avant ce qui est trop cher
AI_NOTE = {1: -12, 2: -12, 3: -8, 4: -5}  # une note basse signale un risque ; une bonne note ne dit rien de plus
# Prix si bas qu'il faut se méfier (part de la valeur) ; l'achat est protégé sur Vinted et eBay.
TOO_GOOD, TOO_GOOD_PROTECTED = 0.30, 0.22
WORN_RE = re.compile(r"(?i)\bétat\s*:\s*satisfaisant")  # état choisi par le vendeur dans la liste de Vinted
CONFIRM = "valeur à confirmer"

Reason = tuple[float, str]
# L'annonce avoue un défaut que l'IA n'a pas vu : le bénéfice espéré compte une panne inconnue, ou une pièce à racheter.
_UNSEEN_FAULT = {"type_affaire": "reparation", "panne_probable": ""}
_INCOMPLETE = {"type_affaire": "reparation", "panne_probable": "pièce manquante", "facilite_reparation": 8}


@lru_cache(maxsize=8192)  # relu à chaque affichage de la liste
def _in_the_text(title: str, description: str) -> tuple[str | None, str | None]:
    """(défaut avoué, obstacle à l'achat) d'après les mots de l'annonce : contrôle de l'IA, qui lit vite."""
    return stated_flaw(title, description), catch_in_text(title, description)


def _hours_since(stamp: Any, now: datetime) -> float | None:
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (now - (when if when.tzinfo else when.replace(tzinfo=UTC))).total_seconds() / 3600


def is_accessory(signals: Sequence[str] | None) -> bool:
    """Jeu, pièce ou accessoire vendu seul (signal posé par filters.check)."""
    return any(s.startswith(("jeu ou accessoire", "pièce ou accessoire")) for s in signals or ())


def value_before_ai(title: str, description: str, market: Mapping[str, Any],
                    reference: tuple[int, int] | None) -> float | None:
    """Revente typique attendue avant toute analyse : cote du modèle, sinon repère de prix ; adaptée à la configuration
    annoncée, et au nombre d'appareils pour un lot."""
    if market.get("median") and not (market.get("truncated") and reference):
        median = float(market["median"])
        return median if market.get("high") else configured(title, description, median, market.get("model"))
    if reference:
        return configured(title, description, sum(reference) / 2 * (quantity(title) or 1))
    return None


def promise(ad: Ad, config: dict[str, Any] | None = None) -> tuple[bool, bool, float, float]:
    """Ordre d'analyse (le plus petit d'abord), utile quand le budget IA ou le plafond d'annonces s'arrête en route :
    veilles, puis appareils au meilleur bénéfice espéré, puis pièces et accessoires. Avant, les moins chères passaient
    d'abord : un support à 6 € devant un ThinkPad T480 à 90 €."""
    cost, reference = cost_of(ad, config), reference_price(ad.title, config, ad.description)
    accessory = is_accessory(ad.signals)
    typical = value_before_ai(ad.title, ad.description, ad.market or {}, reference)
    points = float(UNKNOWN)  # valeur inconnue : après les bonnes affaires probables, avant ce qui est trop cher
    if cost and typical and not accessory:
        works = is_working(f"{ad.title} {ad.description[:300]}")
        piece, fault = (0.0, "aucune") if works else guess_repair(ad.title, ad.description, typical)
        guess = {"type_affaire": "revente_directe" if works else "reparation", "panne_probable": fault}
        hope = prospect(ad.title, float(ad.price or 0), cost.total, typical, piece,
                        trust_of(ad.market or {}, {}, None if ad.market else reference), guess,
                        limit=max_buy(typical, piece), auction=ad.price_mode == "enchere",
                        protected=_protected(ad.source), spare=sum(salvage(ad.title, ad.description, fault).values()))
        points = curve(GAIN, hope.gain) + curve(RETURN, hope.share)
    hints = [s for s in ad.signals if s != SHIP_UNKNOWN and not is_accessory([s])]
    return not ad.watched, accessory, -round(points + 3 * min(3, len(hints)), 2), cost.total if cost else 1e9


def rank_item(item: Mapping[str, Any], config: dict[str, Any] | None = None,
              tastes: Tastes | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Indice, verdict et raisons d'une annonce (dictionnaire de l'interface, marge et note déjà à jour)."""
    now = now or datetime.now(UTC)
    analysis: Mapping[str, Any] = item.get("analysis") or {}
    market: Mapping[str, Any] = item.get("market") or {}
    deep: Mapping[str, Any] = item.get("market_deep") or {}
    title, source = str(item.get("title") or ""), str(item.get("source") or "")
    description = str(item.get("description") or "")
    auction = item.get("price_mode") == "enchere"
    signals = item.get("signals") or []
    accessory = is_accessory(signals)
    quoted = market.get("median") and not market.get("truncated")
    reference = None if deep or quoted else reference_price(title, config, description)
    checked = (deep.get("arnaque") or {}).get("niveau")  # risque d'arnaque jugé par l'onglet Analyse

    cost = cost_of(dict(item), config)
    typical, piece = _worth(item, analysis, market, deep, reference)
    limit = max_buy(typical, piece) if typical else None
    ratio = price_ratio(cost.total, limit) if cost and typical else None
    margin = analysis.get("marge_nette_estimee")
    if margin is None and cost and typical:
        margin = net_margin(typical if deep else 0.9 * typical, cost.total, piece)

    good: list[Reason] = []
    bad: list[Reason] = []

    def add(points: float, text: str) -> None:
        (good if points > 0 else bad).append((points, text))

    checks: list[str] = []  # ce qui empêche de dire « à acheter » les yeux fermés
    flaw = catch = None
    if analysis and not deep and not accessory:  # l'analyse approfondie, elle, lit tout
        flaw, catch = _in_the_text(title, description)
        if analysis.get("type_affaire") == "reparation":
            flaw = None  # déjà compté par l'IA
    diagnosis = analysis if flaw is None else _INCOMPLETE if "incomplet" in flaw else _UNSEEN_FAULT
    hope, unsure = None, False
    if ratio is not None and typical and cost:
        price = float(item["price"])
        trust = trust_of(market, deep, reference)
        repair = max(piece, guess_repair(title, description, typical)[0]) if flaw else piece
        parts: dict[str, float] = {}
        if diagnosis.get("type_affaire") == "reparation" and not accessory:
            parts = salvage(title, description, str(analysis.get("panne_probable") or ""), market.get("model"))
        spare = sum(parts.values())
        hope = prospect(title, price, cost.total, typical, repair, trust, diagnosis, limit=limit, auction=auction,
                        protected=_protected(source), suspect=not accessory and checked != "faible",
                        trip=0.0 if _delivered(item, source) else trip_cost(item.get("distance_km")), spare=spare)
        if SALVAGED * spare >= 0.5 * cost.total:
            add(8, f"{', '.join(parts)} : environ {spare:.0f} € à revendre à part")
        points = curve(GAIN, hope.gain) + curve(RETURN, hope.share)
        # Valeur devinée (IA seule, annonces semblables) : si l'estimation prudente dépasse l'achat max, à confirmer.
        unsure = ratio <= 1 and trust < FRAGILE and cost.total > (max_buy(hope.value, piece) or 0)
        under = round(100 * (1 - cost.total / typical))
        if ratio <= 1:
            add(50 - 30 * ratio, f"{under} % sous sa valeur")
        elif limit and limit > 0:
            add(-20 * ratio, f"{cost.total - limit:.0f} € au-dessus de l'achat max")
        else:
            add(-30, "aucun prix ne laisse de marge")
        if hope.risk and copy_risk(title, price, hope.value) >= COPY_ALERT:
            add(-12, "souvent contrefait, et bien moins cher que l'original")
            checks.append("contrefaçon possible")
    else:
        points = float(UNKNOWN)
        add(-9, "prix à demander" if cost is None else "valeur inconnue")

    points += _risks(item, analysis, deep, source, auction, cost.total if cost else None, typical, add, checks)
    if flaw:
        add(-10, flaw)
        checks.append(flaw)
    else:
        _repair(analysis, add, checks)
    if catch:
        points -= 8
        add(-12, catch)
        checks.insert(0, catch)
    points += _trust(analysis, market, deep, reference, description, add, checks)
    points += _sale(analysis, add) + _delivery(item, source, add) + _moment(item, now, add)
    if unsure:
        checks.append(CONFIRM)
    if accessory:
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
    taste, why = taste_of(tastes, item)
    points += taste
    if why:
        add(taste, why)

    ai_note = _ai_note(analysis)
    scam = checked == "élevé"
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
        index = min(index, 55)  # sans prix ou sans valeur, jamais devant une bonne affaire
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
        "expected": round(hope.gain) if hope else None,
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
    if verdict == CHECK and check == CONFIRM:
        return f"À vérifier : {check}", (f"{paid} pour un achat max de {top}, si la revente estimée est juste : aucun "
                                         "vrai prix ne la confirme, l'analyse approfondie peut le faire.")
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
    return value_before_ai(str(item.get("title") or ""), str(item.get("description") or ""), market, reference), 0.0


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


def _protected(source: str) -> bool:
    """Le site rembourse un achat non conforme."""
    return source in SHIPPING_SITES or source == "ebay"


def _delivered(item: Mapping[str, Any], source: str) -> bool:
    return bool(item.get("shippable")) or source in SHIPPING_SITES or item.get("shipping") is not None


def _sale(analysis: Mapping[str, Any], add) -> float:
    ease = analysis.get("facilite_vente")
    if ease is None:
        return 0.0
    if ease >= 8:
        add(4 + ease / 5, "se revend vite")
    elif ease <= 4:
        add(ease - 9, "difficile à revendre")
    return 0.6 * (int(ease) - 5)


def _repair(analysis: Mapping[str, Any], add, checks: list[str]) -> None:
    """Raisons seulement : les chances de réussir sont déjà dans le bénéfice espéré."""
    if not analysis:
        return
    if analysis.get("type_affaire") != "reparation":
        add(3, "rien à réparer")
        return
    fault = str(analysis.get("panne_probable") or "").strip().lower()
    ease = analysis.get("facilite_reparation")
    if not fault or UNKNOWN_FAULT_RE.search(fault):
        add(-8, "panne inconnue")
        checks.append("panne inconnue")
    if ease is not None and ease <= 4:
        add(-9, "réparation difficile")
        checks.append("réparation difficile")
    elif ease is not None and ease >= 8:
        add(4, "réparation facile")


def _trust(analysis: Mapping[str, Any], market: Mapping[str, Any], deep: Mapping[str, Any],
           reference: tuple[int, int] | None, description: str, add, checks: list[str]) -> float:
    """D'où vient l'estimation (sa fiabilité est déjà dans le bénéfice espéré), et ce que l'IA y a vu d'inquiétant."""
    points = 0.0
    count = int(market.get("count") or 0)
    if deep:
        if deep.get("confiance") == "faible":
            add(-7, "analyse approfondie peu sûre")
            checks.append("peu de prix réels trouvés")
        else:
            add(7, "prix vérifiés sur le web")
    elif market.get("high"):  # modèle inconnu, comparé à son genre ou aux annonces de la même recherche
        add(2, f"prix courants d'occasion ({market['label']})" if market.get("label")
            else f"comparée à {count} annonces semblables")
        if analysis.get("sans_ia"):
            checks.append("valeur approximative")
    elif count >= SOLID and not market.get("truncated"):
        add(5, f"cote fiable ({count} annonces)")
    elif market.get("completed"):
        add(3, "cote et prix de référence")
    elif not market and not reference:
        add(-3, "valeur estimée par l'IA seule")
    note = _ai_note(analysis)
    if note is not None and not deep:
        points += AI_NOTE.get(note, 0)
        if note <= 4:
            add(-10, "l'IA y voit un risque")
            checks.append("l'IA y voit un risque")
    # Description utile : la liste Vinted donne seulement « État : … | Marque : … | Taille : … »
    told = re.sub(r"(?:^|\|)\s*(?:marque|taille|modèle|modele|couleur)\s*:[^|]*", "", description, flags=re.IGNORECASE)
    shown = (analysis.get("photo") or {}).get("etat") in ("bon", "moyen")
    if analysis and len(told.strip()) < 15 and not shown and not deep:
        points -= 3
        add(-4, "peu d'informations sur l'état")
    if WORN_RE.search(description) and analysis.get("type_affaire") != "reparation" and not deep:
        points -= 3
        add(-5, "état « satisfaisant », le plus bas de Vinted")
    return points


def _risks(item: Mapping[str, Any], analysis: Mapping[str, Any], deep: Mapping[str, Any], source: str, auction: bool,
           cost: float | None, typical: float | None, add, checks: list[str]) -> float:
    points = 0.0
    if auction:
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
    threshold = TOO_GOOD_PROTECTED if _protected(source) else TOO_GOOD
    works = analysis.get("type_affaire") != "reparation"
    if cost and typical and works and not auction and not is_accessory(item.get("signals")) \
            and cost < threshold * typical:  # le risque est déjà dans le bénéfice espéré
        add(-11, "prix anormalement bas")
        checks.append("prix anormalement bas")
    scam = (deep.get("arnaque") or {}).get("niveau")  # onglet Analyse
    if scam == "élevé":
        points -= 20
        add(-20, "risque d'arnaque élevé")
    elif scam == "moyen":
        points -= 4
        add(-5, "risque d'arnaque moyen")
    return points + _photo(deep.get("photo"), analysis.get("photo"), works, add, checks)


def _photo(checked: dict[str, Any] | None, glanced: dict[str, Any] | None, works: bool, add,
           checks: list[str]) -> float:
    """Ce que montre la photo : examinée par l'analyse approfondie, sinon regardée avant l'alerte (photos.py)."""
    photo = checked or glanced or {}
    points = 0.0
    if doubt := photo_doubt(photo, broken=not works):
        points -= 10 if doubt == OTHER_OBJECT else 6
        add(-12 if doubt == OTHER_OBJECT else -8, doubt)
        checks.insert(0, doubt)
    elif alerts := photo.get("alertes"):
        alert = shorten(str(alerts[0]), 50, placeholder="…")
        alert = (alert[0].lower() + alert[1:] if alert[1:2].islower() else alert) + " (photo)"
        add(-6, alert)
        if not checked:  # l'analyse approfondie en a déjà tenu compte dans la revente : à savoir, sans pénalité
            points -= 3
            checks.append(alert)
    if photo.get("objet") == "catalogue":
        add(-4, "photo de catalogue")
    elif photo.get("allume"):
        points += 2
        add(4, "allumé sur la photo")
    return points


def _delivery(item: Mapping[str, Any], source: str, add) -> float:
    distance = item.get("distance_km")
    if _delivered(item, source):
        return 1.0 if distance is not None and distance <= 15 else 0.0
    if distance is not None:  # le trajet est déjà compté dans le bénéfice espéré
        if distance <= 15:
            add(4, f"à {distance:.0f} km")
            return 3.0
        if distance > 30:
            add(-5 - distance / 50, f"à {distance:.0f} km, sans envoi")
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
