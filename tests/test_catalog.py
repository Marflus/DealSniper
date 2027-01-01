"""Reconnaissance du modèle (catalog.py, utils/spelling.py), cote faite de prix cherchés sous un plafond (market.py)."""

import asyncio
import sqlite3
from pathlib import Path

import pytest

from dealsniper.catalog import known_model, quantity
from dealsniper.db import Database
from dealsniper.engine import Engine
from dealsniper.market import INDEX_VERSION, Market, SearchCaps, quote_from_rows
from dealsniper.models import Ad
from dealsniper.reference import MODELS, reference_price
from dealsniper.utils.products import matches_all, matches_query, query_words
from dealsniper.utils.spelling import respell
from dealsniper.utils.text import first_keyword, normalize, tidy
from dealsniper.watch import matches

TITLES = Path(__file__).with_name("titres")


def titles(name):
    return [line for line in (TITLES / name).read_text(encoding="utf-8").splitlines() if line and line[0] != "#"]


@pytest.mark.parametrize("title, key", [
    ("Lenovo T480 thinkpad i5 8250U", "thinkpad t480"), ("PC portable Lenovo T480", "thinkpad t480"),
    ("ThinkPad T14 G1", "thinkpad t14 gen 1"), ("Lenovo X1 Carbon 6th gen", "thinkpad x1 carbon gen 6"),
    ("Lenovo IdeaPad L340 Gaming", None), ("Dell Latitude E7470", "latitude 7470"),
    ("HP 840 G5 i5", "elitebook 840 g5"), ("HP EliteDesk 800 G4 mini", "elitedesk 800 g4 mini"),
    ("MacBook Air 13 2020 M1", "macbook air m1"), ("MacBook Pro 14 M1 Pro 16Go", "macbook pro m1 pro"),
    ("PlayStation 5 édition digitale", "ps5 digital"), ("PS5 Slim", "ps5"),
    ("Steam Deck OLED 1To", "steam deck oled 1to"), ("Switch 8 ports", None),
    ("PC Gamer RTX 3070 i7", None), ("RTX 3070 Ti Gigabyte", "rtx 3070 ti"),
    ("Makita DHP484 sans batterie", "makita dhp484"),
    ("Perceuse Makita DHP484RTJ 2 batteries", "makita dhp484 + batterie"),
    ("iPhone 11 Pro Max 64go", "iphone 11 pro max"), ("Chemise L 40", None), ("Canapé 3 places", None),
])
def test_known_models(title, key):
    assert known_model(title) == key


def test_titles_as_people_write_them():
    """« Mac boock Air13 », « IPhone13pro », « T14 i5-1135G7 », « PS5 slim, vendeur pro » : tests/titres/modeles.txt."""
    wanted = dict(line.rsplit("|", 1) for line in titles("modeles.txt"))
    assert {title: read for title, model in wanted.items() if (read := known_model(title) or "-") != model} == {}


def test_only_device_names_are_corrected():
    for title in ("Teinture Dylon noire", "Montre Swatch", "Peluche Stitch", "Pro cook poêle 28 cm", "Matita trucco",
                  "Altitude 4810 livre", "iPhone 12 128 Go Pro", "Go kart enfant", "Sonos Play:5", "Clavier PS/2",
                  "Lot de 3 switch HDMI", "Drone DJI Mini 2", "Table 120 x 80 cm", "Projecteur galaxie enfant"):
        assert tidy(title) == normalize(title)
    every = [line.split("|")[0] for name in ("modeles.txt", "appareils.txt", "pieces.txt", "gardees.txt")
             for line in titles(name)]
    assert [t for t in every if respell(tidy(t)) != tidy(t)] == []  # corriger deux fois ne change rien


def test_searches_find_misspelt_ads():
    assert matches_all("Trotinette Xiaomi M365", query_words("trottinette xiaomi"))
    assert matches_query("Raspbery Pi 4", query_words("raspberry pi 4")) and matches_all("I-Phone 13", ["iphone", "13"])
    assert not matches_all("Trompette Xiaomi", query_words("trottinette xiaomi"))
    assert not matches_all("Montre Swatch", query_words("switch"))
    # vos mots-clés, écrits comme vous voulez, face à un titre remis au propre
    assert first_keyword(tidy("Mac boock Pro 2015"), ["mac book"]) and first_keyword(tidy("Macbook Pro"), ["mac book"])


def test_a_watch_follows_the_model_whatever_the_title():
    watch = [{"query": "thinkpad t480", "max_price": 120}]
    ad = Ad(title="Lenovo T480 i5 8 Go", url="https://www.vinted.fr/items/1-x", source="vinted", price=90)
    assert matches(ad, watch)
    ad.title = "Thinpad T480"
    assert matches(ad, watch)
    ad.title = "Lenovo T470 i5"
    assert not matches(ad, watch)


def test_lots():
    for title, number in {
            "Lot de 3 ThinkPad T480": 3, "Lot de deux ThinkPad T480": 2, "ThinkPad T480 x2": 2, "2x ThinkPad T480": 2,
            "2 écrans Dell 24 pouces": 2, "Deux PC portables HP i5": 2, "3 iPhone 11": 3, "Écran Dell 24 (lot de 2)": 2,
            "ThinkPad T480": 1, "PS5 + lot de 5 jeux": 1, "2 manettes PS5": 1, "5 Galaxy": 1, "iPhone 11": 1,
            "Lot ThinkPad HS": None, "Lot de PC portables": None}.items():  # None : nombre inconnu, cote impossible
        assert quantity(title) == number, title


def test_reference_uses_the_recognised_model():
    assert reference_price("Lenovo T480 i5 8 Go") == MODELS["thinkpad t480"]  # sans le mot « thinkpad »
    assert reference_price("Dell Latitude E7470") == reference_price("Dell Latitude 7470") == MODELS["latitude 7470"]
    assert reference_price("MacBook Pro 14 M1 Pro 16 Go") == MODELS["macbook pro m1 pro"]  # pas le prix d'un M1 simple
    assert reference_price("PC gamer RTX 3070") is None  # un PC complet, pas la carte graphique


def test_every_reference_is_a_model_of_the_catalog():
    """Une clé mal écrite ne servirait jamais : chaque nom de la table est celui que le catalogue reconnaît."""
    assert [name for name in MODELS if known_model(name) != name] == []
    assert [name for name, (low, high) in MODELS.items() if not 0 < low < high <= 1.6 * low] == []


def test_names_written_another_way():
    assert known_model("Apple iPad 10.2 2021 64 Go") == "ipad 9"
    assert known_model("iPad Pro 11 2021") == known_model("iPad Pro 11 3ème génération") == "ipad pro 11 m1"
    assert known_model("Samsung S23 128 Go") == "galaxy s23"
    assert known_model("Samsung Tab S6 Lite") == "galaxy tab s6 lite"
    assert known_model("SSD Samsung M2 1 To") is None
    assert known_model("Microsoft Surface Pro 2017") == "surface pro 5"
    for same in ("ThinkPad T14 Gen 1", "ThinkPad T14 i5-10310U"):  # première génération, dite ou devinée
        assert reference_price(same) == MODELS["thinkpad t14"]
    assert reference_price("HP EliteBook 845 G7") == MODELS["elitebook 840 g7"]  # la version AMD


def test_quote_built_under_a_price_cap_is_flagged():
    under_130 = [(p, 130) for p in (95, 100, 105, 110, 115, 120, 125, 130)]
    assert quote_from_rows(under_130) == (112, 8, True)
    free = [(p, 0) for p in (210, 220, 230, 240, 250)]
    assert quote_from_rows(under_130 + free) == (230, 5, False)  # les recherches sans plafond disent le vrai prix
    assert quote_from_rows([(p, 400) for p in (95, 100, 105, 110, 115)]) == (105, 5, False)  # plafond loin : fiable
    assert quote_from_rows([(100, 0)] * 3) is None


def test_search_caps_come_from_the_searches():
    caps = SearchCaps({"searches": [{"query": "thinkpad", "max_price": 130}, {"query": "ps5"}],
                       "sites": {"vinted": {"searches": [{"query": "thinkpad t480", "max_price": 150}]},
                                 "ebay": {"common_searches": False, "searches": []}}})
    assert caps.cap("vinted", "ThinkPad T480 i5") == 150 and caps.cap("vinted", "PS5 slim") == 0
    assert caps.cap("ebay", "ThinkPad T480") is None and caps.cap("inconnu", "PS5") is None


CONFIG = {"categories": [{"keywords": ["thinkpad"]}], "filters": {"min_price": 5},
          "searches": [{"query": "thinkpad", "max_price": 130}], "sites": {"vinted": {}},
          "analyzer": {"resale_haircut": 0.9, "market_min_margin": 15}}


def vinted(i, title, price, **extra):
    return Ad(title=title, url=f"https://www.vinted.fr/items/{i}-x", source="vinted", price=price, **extra)


def test_capped_searches_do_not_reject_a_real_deal(tmp_path):
    """T480 à 90 € (valeur 220-280 €) : écarté « marge impossible » quand la cote ne venait que d'annonces ≤ 130 €."""
    async def go():
        with Database(tmp_path / "c.db") as db:
            market = Market(db, CONFIG)
            await market.observe([vinted(i, "Lenovo ThinkPad T480 i5", p) for i, p in
                                  enumerate((95, 100, 105, 110, 115, 120, 125, 130))])
            deal = vinted(50, "ThinkPad T480 i5 16 Go", 90)
            reason = await Engine({**CONFIG, "network": {}}, db, None, market=market).market_problem(deal)
            lot = await market.quote(vinted(51, "Lot de 3 ThinkPad T480", 300))
            part = await market.quote(vinted(52, "Ventilateur ThinkPad T480", 6))
            return reason, deal.market, lot, part

    reason, quote, lot, part = asyncio.run(go())
    assert reason is None and quote["truncated"] and quote["median"] == 112
    assert (lot.median, lot.quantity) == (336, 3) and part is None


def test_old_prices_are_reindexed_once(tmp_path):
    """Base d'avant : modèles mal reconnus et plafonds absents ; tout est refait une fois, sans rien redemander."""
    path = tmp_path / "old.db"

    async def go():
        with Database(path) as db:
            ads = [vinted(i, "Lenovo T480 thinkpad i5", 100 + i) for i in range(6)]
            await db.remember_many([(a, "rejected", False, "hors catégorie", None) for a in ads])
            await db.record_prices([(a.uid, "thinkpad", a.price, 1, "vinted") for a in ads])  # ancienne clé
            db.record_sale(7, "thinkpad t480", 240)  # une vraie vente est gardée
            db._sql("INSERT INTO seen (uid, site, status, seen_at, data) VALUES ('x', 'x', 'rejected', '2026', '{}')")
            market = Market(db, CONFIG)
            first, second = await market.refresh_index(), await market.refresh_index()
            return first, second, db.index_version(), await db.price_rows("thinkpad t480", 60)

    first, second, version, rows = asyncio.run(go())
    assert (first, second, version) == (6, 0, INDEX_VERSION)
    assert sorted(rows, key=str) == sorted([(100.0 + i, 130.0) for i in range(6)] + [(240.0, 0.0)], key=str)


def test_database_from_a_previous_version_gets_the_cap_column(tmp_path):
    path = tmp_path / "v1.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE prices (uid TEXT PRIMARY KEY, model TEXT NOT NULL, price REAL NOT NULL, "
                     "working INTEGER NOT NULL, site TEXT, seen_at TEXT NOT NULL)")
        conn.execute("INSERT INTO prices VALUES ('a', 'ps5', 300, 1, 'ebay', '2099-01-01T00:00:00+00:00')")
    conn.close()
    with Database(path) as db:
        assert asyncio.run(db.price_rows("ps5", 60)) == [(300.0, None)]  # plafond inconnu, prix gardé
