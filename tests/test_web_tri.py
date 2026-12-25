"""Classement servi à l'interface : verdict, copies regroupées, tri rapide, serveur à redémarrer."""

import asyncio
import gzip
import json

from dealsniper.config import data_dir
from dealsniper.db import Database
from dealsniper.models import Ad

T480 = "ThinkPad T480 sans SSD"


def ads(c, query=""):
    return c.get(f"/api/ads{query}").get_json()["ads"]


def by_title(c, title):
    return next(a for a in ads(c) if a["title"] == title)


def store(*rows, status="analyzed"):
    with Database(data_dir() / "dealsniper.db") as db:
        asyncio.run(db.remember_many([(ad, status, False, None, None) for ad in rows]))


def deal(i, title, price, source="vinted", resale=200, **extra):
    return Ad(title=title, url=f"https://www.vinted.fr/items/{i}-x", source=source, price=price, analysis={
        "score_rentabilite": 8, "marge_nette_estimee": 0, "valeur_revente_estimee": resale, "cout_piece_estime": 0,
        "facilite_vente": 8, "facilite_reparation": 10, "type_affaire": "revente_directe", "panne_probable": "aucune",
        }, **extra)


def test_every_ad_carries_its_verdict_and_the_price_to_offer(client):
    c, _ = client
    title = "Imprimante photo Canon Selphy"  # sans cote ni repère : l'estimation de l'IA est gardée telle quelle
    store(deal(1, title, 130, description="Très bon état, fonctionne parfaitement"))
    ad = by_title(c, title)
    rank = ad["rank"]
    assert ad["cost"]["total"] == 142.2 and rank["limit"] == 120  # 130 € + 7,20 € de frais + 5 € de port
    assert rank["verdict"] == "negocier" and rank["offer"] == 108
    assert rank["headline"] == "À négocier : proposez 108\u00a0€" and "142\u00a0€ tout compris" in rank["advice"]
    assert all({"index", "order", "plus", "minus"} <= set(a["rank"]) for a in ads(c))


def test_one_card_for_an_ad_posted_twice(client):
    c, _ = client
    twice = [deal(i, "Nintendo Switch OLED blanche", 120, location="Lyon") for i in (1, 2)]
    other = deal(3, "Nintendo Switch OLED blanche", 120, location="Paris")
    short = [deal(i, "PS5", 200) for i in (4, 5)]  # titre trop court pour dire que c'est la même
    store(*twice, other, *short)
    items = ads(c)
    kept = [a for a in items if a["title"].startswith("Nintendo") and not a.get("copy_of")]
    assert len(kept) == 2 and [len(a.get("copies") or []) for a in kept if a["location"] == "Lyon"] == [1]
    assert not any(a.get("copy_of") for a in items if a["title"] == "PS5")


def test_hidden_ad_does_not_come_back_through_its_copy(client):
    c, _ = client
    store(*[deal(i, "Nintendo Switch OLED blanche", 120, location="Lyon") for i in (1, 2)])
    shown = next(a for a in ads(c) if a.get("copies"))
    other = shown["copies"][0]["uid"]
    c.post(f"/api/ads/{other}/mark", json={"hidden": True})  # celle qui n'était pas affichée
    items = {a["uid"]: a for a in ads(c)}
    assert items[shown["uid"]]["copy_of"] == other and items[other]["hidden"]
    # Favorite disparue : c'est l'annonce encore en vente qui reste affichée.
    c.post(f"/api/ads/{other}/mark", json={"hidden": False, "favorite": True})
    with Database(data_dir() / "dealsniper.db") as db:
        db.note_listed({other: "gone"})
    items = {a["uid"]: a for a in ads(c)}
    assert items[other]["copy_of"] == shown["uid"] and not items[shown["uid"]].get("copy_of")


def test_price_drop_brings_a_reviewed_ad_back(client):
    c, _ = client
    uid = by_title(c, T480)["uid"]
    c.post(f"/api/ads/{uid}/mark", json={"reviewed": True})
    with Database(data_dir() / "dealsniper.db") as db:
        db.record_price_drops({uid: 89}, 15)  # baisse insignifiante
        assert by_title(c, T480)["reviewed"] is True
        db.record_price_drops({uid: 70}, 15)
    assert by_title(c, T480)["reviewed"] is False and by_title(c, T480)["price_drop"]["to"] == 70


def test_reviewed_mark_is_kept(client):
    c, _ = client
    uid = by_title(c, T480)["uid"]
    assert by_title(c, T480)["reviewed"] is False
    assert c.post(f"/api/ads/{uid}/mark", json={"reviewed": True, "favorite": True}).status_code == 200
    ad = by_title(c, T480)
    assert ad["reviewed"] is True and ad["favorite"] is True and ad["hidden"] is False


def test_deep_analysis_returns_the_new_place_in_the_ranking(client, monkeypatch):
    """La fiche, la carte et le classement donnent le même achat max après une analyse approfondie."""
    from dealsniper.deep import sanitize

    c, _ = client
    monkeypatch.setattr("dealsniper.deep.analyze_market", lambda ad, config: sanitize(
        {"revente_basse": 90, "revente_typique": 100, "revente_haute": 110, "confiance": "élevée"}, ad, config))
    uid = by_title(c, T480)["uid"]
    fresh = c.post(f"/api/ads/{uid}/market-analysis").get_json()["ad"]
    assert fresh["rank"]["limit"] == fresh["market_deep"]["prix_achat_max"] == 40  # 100 − 10 − 20 (SSD) − 30
    assert fresh["rank"]["verdict"] == "passer" and fresh == by_title(c, T480)


def test_link_reports_use_the_same_verdict(client):
    from dealsniper.web.app import _write_json

    c, _ = client
    record = {"id": "1", "at": "2026-12-25T10:00:00+00:00",
              "ad": {"title": "ThinkCentre M920q", "url": "https://www.vinted.fr/items/1", "source": "vinted",
                     "price": 95},
              "result": {"revente_typique": 160, "prix_achat_max": 96, "confiance": "moyenne",
                         "arnaque": {"niveau": "élevé", "raisons": []}}}
    safe = {**record, "id": "2", "result": {**record["result"], "arnaque": {"niveau": "faible"}}}
    _write_json(data_dir() / "link_analyses.json", {"items": [record, safe]})
    risky, sound = c.get("/api/link-analyses").get_json()["items"]
    assert risky["ad"]["cost"]["total"] == 105.45  # analyse enregistrée avant les frais : coût recalculé
    assert sound["rank"]["verdict"] == "negocier" and sound["rank"]["limit"] == 96
    # Même un bon prix ne rattrape pas une arnaque probable.
    assert risky["rank"]["index"] < sound["rank"]["index"] and risky["rank"]["verdict"] == "passer"
    assert risky["rank"]["headline"] == "À éviter : risque d'arnaque élevé"


def test_updated_code_asks_for_a_restart(client, monkeypatch):
    """Mise à jour installée sans relancer start_ui.bat : l'interface est neuve, le serveur ancien."""
    c, _ = client
    assert c.get("/api/status").get_json()["restart_needed"] is False
    monkeypatch.setattr("dealsniper.web.app._code_date", lambda: 9e9)
    assert c.get("/api/status").get_json()["restart_needed"] is True


def test_long_lists_are_compressed(client):
    c, _ = client
    store(*[deal(i, f"Lenovo ThinkPad T490 numéro {i}", 100 + i, description="Très bon état " * 20)
            for i in range(60)])
    plain, zipped = c.get("/api/ads"), c.get("/api/ads", headers={"Accept-Encoding": "gzip, br"})
    assert "Content-Encoding" not in plain.headers and zipped.headers["Content-Encoding"] == "gzip"
    assert len(json.loads(gzip.decompress(zipped.data))["ads"]) == len(plain.get_json()["ads"]) == 62
    assert len(zipped.data) < len(plain.data) / 5
