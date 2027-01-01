"""Données de démonstration pour voir l'interface sans rien lancer (python -m dealsniper ui --demo).

Aucun appel réseau : des annonces et des achats fictifs sont écrits dans une base séparée
(data/demo/) pour ne pas toucher à vos vraies données. Les photos sont volontairement absentes
(aucune requête d'aperçu de lien) ; seuls les logos des sites peuvent charger un favicon public.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from itertools import count
from typing import Any

from .config import DEFAULT_SAVED_SEARCHES, DESIRABLE_BRANDS
from .db import Database
from .models import Ad


def _ad(title, source, price, score, rep, vente, *, type_="reparation", panne="", location="Lyon 69003",
        resale=None, piece=0, category="PC portables pros", market=None, status="analyzed", reason=None, description="",
        seller=None, shipping=None, price_mode="fixe", hours=5, before=None):
    """Annonce fictive. `hours` : repérée il y a tant d'heures ; `before` : prix avant une baisse."""
    analysis = None
    if status == "analyzed":
        analysis = {
            "realiste": True, "type_affaire": type_, "score_rentabilite": score,
            "facilite_reparation": rep, "facilite_vente": vente, "panne_probable": panne or "aucune",
            "cout_piece_estime": piece, "valeur_revente_estimee": resale,
            "valeur_revente_ia": round(resale / 0.9) if resale else None,
            "source_revente": "cote" if market else "ia",
            "marge_nette_estimee": None if resale is None else round(resale - price - piece - 0.1 * resale),
        }
    number = next(_numbers)
    ad = Ad(title=title, url=f"https://www.{source}.fr/annonce-demo/{number}", source=source, price=price,
            shipping=shipping, description=description, location=location, category=category, image="",
            price_mode=price_mode, seller=seller, market=market, analysis=analysis)
    return ad, status, reason, hours, before


def _cote(model, median, count, source="annonces"):
    return {"model": model, "median": median, "count": count, "source": source}


_numbers = count(1)
_DIRECT = {"type_": "revente_directe"}

DEMO_ADS = [
    _ad("Lenovo ThinkPad T480 i5 8 Go — sans SSD", "ebay", 65, 8, 9, 8, panne="SSD absent", resale=176, piece=25,
        market=_cote("thinkpad t480", 195, 18), shipping=0, seller={"name": "reconditech", "positive_pct": 99.4,
                                                                    "reviews": 1534, "type": "pro"},
        description="Écran Full HD sans rayure, clavier AZERTY, batterie à 81 %. Vendu sans SSD ni chargeur."),
    _ad("MacBook Air M1 2020 — comme neuf, vente rapide", "leboncoin", 290, 6, None, 9, **_DIRECT, resale=369,
        location="Villeurbanne 69100", category="PC portables grand public", hours=20,
        market=_cote("macbook air m1", 410, 11, "ebay"), seller={"name": "Karim", "type": "particulier"},
        description="MacBook Air M1 256 Go, 87 cycles, boîte et chargeur. Je déménage, à prendre rapidement."),
    _ad("Dyson V10 Absolute — batterie HS", "vinted", 60, 7, 8, 9, panne="batterie à changer", resale=140, piece=35,
        location="France", category="Aspirateurs Dyson & robots", hours=30,
        description="État : Satisfaisant | Marque : Dyson. S'arrête au bout de 10 secondes, batterie à remplacer."),
    _ad("Sonos One (Gen 2) — ne s'allume plus", "leboncoin", 55, 5, 4, 7, panne="alimentation", resale=110, piece=20,
        location="Laon 02000", category="Enceintes & audio", hours=60,
        description="Enceinte Sonos One noire. Ne s'allume plus depuis un orage. Vendue en l'état."),
    _ad("HP EliteBook 840 G5 — écran à changer", "ebay", 70, 6, 6, 6, panne="dalle fissurée", resale=175, piece=45,
        location="Nantes 44000", shipping=9.9, hours=80,
        description="i5-8350U, 8 Go, SSD 256 Go. Dalle fissurée en bas à gauche, fonctionne sur écran externe."),
    _ad("Nintendo Switch OLED — occasion, sous la cote", "vinted", 90, 8, None, 9, **_DIRECT, resale=189,
        location="France", category="Consoles", market=_cote("switch oled", 210, 23), hours=1,
        description="État : Très bon état | Marque : Nintendo. Console, dock et manettes, très peu servie."),
    _ad("Lenovo ThinkCentre M720q — sans disque", "ebay", 45, 9, 9, 7, panne="disque absent", resale=135, piece=15,
        location="Bron 69500", category="Mini-PC", shipping=6.9, hours=3,
        description="i5-8400T, 8 Go de RAM, alimentation fournie. Sans disque dur. Lot de fin de parc testé."),
    _ad("Canapé d'angle convertible", "leboncoin", 120, None, None, None, status="rejected",
        reason="hors catégorie", category=None),
    _ad("Lenovo ThinkPad X1 Carbon Gen 6 i7 16 Go", "leboncoin", 130, 7, None, 8, **_DIRECT, resale=238, before=170,
        location="Grenoble 38000", market=_cote("thinkpad x1 carbon gen 6", 265, 14), hours=100,
        seller={"name": "Julie", "type": "particulier"},
        description="X1 Carbon 6e génération, i7-8650U, 16 Go, SSD 512 Go. Bon état, coque un peu marquée."),
    _ad("PC portable Lenovo bon état", "vinted", 85, 8, None, 8, **_DIRECT, resale=198, location="France", hours=4,
        market=_cote("thinkpad t480s", 220, 15),
        description="État : Bon état | Marque : Lenovo | C'est un ThinkPad T480s, i5 8e génération, 8 Go, SSD 256 Go."),
    _ad("Casque Sony WH-1000XM4 noir", "vinted", 65, 7, None, 9, **_DIRECT, resale=126, location="France",
        category="Enceintes & audio", hours=10, description="État : Très bon état | Marque : Sony. Avec son étui."),
    _ad("Casque Sony WH-1000XM4 noir", "vinted", 65, 7, None, 9, **_DIRECT, resale=126, location="France",
        category="Enceintes & audio", hours=11, description="État : Très bon état | Marque : Sony. Avec son étui."),
    _ad("Dyson V11 — ne charge plus, cause inconnue", "leboncoin", 40, 6, 6, 9, panne="panne inconnue", resale=225,
        piece=45, location="Lyon 69008", category="Aspirateurs Dyson & robots", hours=7,
        description="Dyson V11 avec 4 accessoires, il ne charge plus. Je ne sais pas d'où vient le problème."),
    _ad("Steam Deck 256 Go", "ebay", 140, 7, None, 9, **_DIRECT, resale=270, price_mode="enchere", shipping=8.5,
        category="Consoles", location="Lille 59000", hours=9, market=_cote("steam deck", 300, 16),
        description="Steam Deck 256 Go, chargeur et housse d'origine. Fin de l'enchère demain soir."),
    _ad("PC portable gamer MSI GF63 GTX 1650", "facebook", 230, 6, None, 7, **_DIRECT, resale=340,
        location="Vénissieux", category="PC portables grand public", hours=14),
    _ad("TV Samsung UE55TU7025 — plus d'image, le son marche", "leboncoin", 40, 7, 6, 7, resale=209, piece=35,
        panne="rétroéclairage (probable)", location="Oullins 69600", category="Écrans & TV", hours=6,
        description="TV 4K de 138 cm, achetée en 2020, avec son pied et sa télécommande. L'écran reste noir."),
    _ad("AirPods Pro 2 — neufs sous blister", "vinted", 25, 7, None, 10, **_DIRECT, resale=86, location="France",
        category="Enceintes & audio", hours=2,
        description="État : Neuf avec étiquette | Marque : Apple. Jamais ouverts."),
    _ad("Sony A6000 boîtier seul, 9 000 déclenchements", "leboncoin", 145, 8, None, 7, **_DIRECT, resale=252,
        location="Lyon 69006", category="Appareils photo", market=_cote("sony a6000", 280, 12), hours=26,
        seller={"name": "Photo Rhône", "type": "pro"},
        description="Boîtier A6000 noir, capteur propre, 2 batteries et chargeur. Garantie 3 mois."),
    _ad("Apple Watch SE 2 44 mm GPS", "leboncoin", 170, 3, None, 8, **_DIRECT, resale=126, location="Dijon 21000",
        category="Montres connectées", hours=50, description="Achetée il y a un an, facture disponible, prix ferme."),
    _ad("Coque iPhone 13 transparente", "vinted", 4, None, None, None, status="rejected", reason="accessoire seul",
        location="France", category="Téléphones"),
    _ad("MacBook Pro 13 2017 verrouillé iCloud", "leboncoin", 80, None, None, None, status="rejected",
        reason="mot exclu : icloud", location="Paris 75015", category="PC portables grand public"),
]

# Recherches enregistrées et de config.example.yaml, pour montrer ce que chacune rapporte.
# Valeur : l'état demandé à eBay.
DEMO_SEARCHES = {**dict.fromkeys((*DEFAULT_SAVED_SEARCHES[0]["queries"], "thinkcentre")),
                 **dict.fromkeys(("bose", "dell latitude", "dyson", "hp elitebook", "macbook", "sonos", "thinkpad"),
                                 "parts")}

DEMO_PURCHASES: list[dict[str, Any]] = [
    {"title": "Lenovo ThinkPad T470 — sans SSD", "source": "leboncoin", "model": "thinkpad t470",
     "buy_price": 70, "repair_cost": 25, "estimated_resale": 190, "sold_price": 185, "hours_spent": 3,
     "bought_days_ago": 30, "sold_days_ago": 18},
    {"title": "Dyson V8 — batterie HS", "source": "vinted", "model": "dyson v8",
     "buy_price": 45, "repair_cost": 35, "estimated_resale": 150, "sold_price": 160, "hours_spent": 1.5,
     "bought_days_ago": 14, "sold_days_ago": 5},
    {"title": "MacBook Pro 2015 — clavier à changer", "source": "ebay", "model": "macbook pro 2015",
     "buy_price": 180, "repair_cost": 60, "bought_days_ago": 3},  # encore en stock
]


def _ago(hours: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat(timespec="seconds")


def seed(db: Database) -> None:
    """Remplit une base vide avec les annonces et achats de démonstration."""
    import asyncio

    if db.search(limit=1):
        return
    from .catalog import search_targets
    from .filters import BRAND_SIGNAL
    from .utils.products import search_name
    from .utils.text import first_keyword, normalize

    def name(query: str, site: str) -> str:
        return search_name(query, DEMO_SEARCHES[query] if site == "ebay" else None)

    for i, (ad, status, reason, hours, before) in enumerate(DEMO_ADS):
        brand = first_keyword(normalize(ad.title), DESIRABLE_BRANDS)
        if brand and status == "analyzed":  # comme le vrai filtre : signal « marque recherchée »
            ad.signals = [f"{BRAND_SIGNAL} {brand}"]
        ad.query = next((name(query, ad.source) for query in DEMO_SEARCHES
                         if search_targets(query, ad.title, ad.model)), "")
        price, ad.price = ad.price, before or ad.price
        asyncio.run(db.remember(ad, status, reason=reason))
        found = _ago(hours)
        db._sql("UPDATE seen SET first_seen = ?, seen_at = ? WHERE uid = ?", (found, found, ad.uid))
        if before:
            db.record_price_drops({ad.uid: price}, 15)
        ad.price = price
        if i in (0, 2):  # un favori, pour montrer la vue « Favoris »
            db.mark(ad.uid, favorite=True)
    for site in ("ebay", "leboncoin", "vinted"):
        asyncio.run(db.note_searches(site, [name(query, site) for query in DEMO_SEARCHES]))
    db._sql("UPDATE searches SET since = ?", (_ago(20 * 24),))
    today = date.today()
    for demo in DEMO_PURCHASES:  # dates relatives à aujourd'hui : achat toujours avant la revente
        purchase = {k: v for k, v in demo.items() if not k.endswith("_days_ago")}
        purchase["bought_at"] = (today - timedelta(days=demo["bought_days_ago"])).isoformat()
        if "sold_days_ago" in demo:
            purchase["sold_at"] = (today - timedelta(days=demo["sold_days_ago"])).isoformat()
        pid = db.add_purchase(purchase)
        db.record_sale(pid, purchase.get("model"), purchase.get("sold_price"))
