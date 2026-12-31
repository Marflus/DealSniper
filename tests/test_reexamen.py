"""Ne plus perdre de bonnes annonces en route : réexamen des écartées, suivi des prix, doublons, recherche ciblée."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from test_engine import client, fake_analyze

from dealsniper import engine, filters
from dealsniper.catalog import known_model
from dealsniper.config import data_dir
from dealsniper.db import Database
from dealsniper.filters import check, criteria_id
from dealsniper.models import Ad
from dealsniper.sites.base import Site
from dealsniper.utils.products import query_words, same_model, same_title


class ListSite(Site):
    """Site dont la liste est fixée par le test (aucune fiche ouverte)."""

    name = "liste"

    def __init__(self, config, ads):
        super().__init__({"fetch_details": False}, config)
        self.ads = ads

    async def list_recent(self, http):
        return [Ad(**ad) for ad in self.ads]


def listed(i, title, price, source="ebay", **extra):
    url = {"ebay": f"https://www.ebay.fr/itm/{400000000000 + i}", "vinted": f"https://www.vinted.fr/items/{i}-x",
           "leboncoin": f"https://www.leboncoin.fr/ad/x/{i}"}[source]
    return {"title": title, "url": url, "source": source, "price": price, **extra}


def run_passes(monkeypatch, passes):
    """Enchaîne des passages [(config, annonces)] sur une même base ; renvoie (statistiques, annonces en base)."""
    monkeypatch.setattr(engine.analyzer, "analyze", fake_analyze)
    monkeypatch.setattr(engine.notifier, "notify", lambda ads, cfg: [])
    monkeypatch.setattr(engine.notifier, "notify_price_drops", lambda drops: None)

    async def go():
        stats = []
        with Database(data_dir() / "again.db") as db:
            async with client() as http:
                for config, ads in passes:
                    stats.append(await engine.Engine(config, db, http).process(ListSite(config, ads)))
            return stats, {ad["title"]: ad for ad in db.search()}

    return asyncio.run(go())


def test_rejected_ads_are_rechecked_once_when_the_criteria_change(monkeypatch, config):
    """Budget relevé dans les réglages : l'annonce écartée hier « hors budget » doit revenir, sans boucle inutile."""
    ads = [listed(1, "Lenovo ThinkPad T490 i5", 230), listed(2, "Canapé cuir", 50)]
    richer = {**config, "categories": [{**c, "max_budget": 300} for c in config["categories"]]}
    stats, stored = run_passes(monkeypatch, [(config, ads), (config, ads), (richer, ads), (richer, ads)])
    assert [s["nouvelles"] for s in stats] == [2, 0, 2, 0]
    assert stored["Lenovo ThinkPad T490 i5"]["status"] == "analyzed"
    assert stored["Canapé cuir"]["status"] == "rejected"


def test_rejected_ad_comes_back_when_its_price_drops(monkeypatch, config):
    before, after = listed(1, "Lenovo ThinkPad T490 i5", 230), listed(1, "Lenovo ThinkPad T490 i5", 140)
    stats, stored = run_passes(monkeypatch, [(config, [before]), (config, [after])])
    assert [s["retenues"] for s in stats] == [0, 1]
    ad = stored["Lenovo ThinkPad T490 i5"]
    assert ad["status"] == "analyzed" and (ad["price_drop"]["from"], ad["price_drop"]["to"]) == (230, 140)


def test_cancelled_reservation_comes_back_once(monkeypatch, config):
    """« RÉSERVÉ » enlevé du titre : l'annonce est de nouveau en vente, elle repasse au filtre (une seule fois)."""
    booked, free = listed(1, "RÉSERVÉ Lenovo ThinkPad T490", 140), listed(1, "Lenovo ThinkPad T490", 140)
    stats, stored = run_passes(monkeypatch, [(config, [ads]) for ads in (booked, booked, free, free)])
    assert [s["nouvelles"] for s in stats] == [1, 0, 1, 0]
    assert stored["Lenovo ThinkPad T490"]["status"] == "analyzed"


def test_recheck_reuses_the_description_already_read(monkeypatch, config):
    """Écartée pour une panne lue sur sa fiche : au réexamen, on ne rouvre pas la page et on ne l'oublie pas."""
    ad = listed(1, "Dell Latitude 7490", 80)
    other = {**config, "filters": {**config["filters"], "min_price": 6}}
    stats, stored = run_passes(monkeypatch, [
        (config, [{**ad, "description": "Carte mère oxydée"}]), (other, [ad])])
    assert stats[1]["nouvelles"] == 1 and stored["Dell Latitude 7490"]["reason"] == "mot-clé exclu : oxyde"


def test_criteria_id_changes_with_what_matters(config):
    same = criteria_id({**config, "notifier": {"min_score": 3}})
    assert criteria_id(config) == same != criteria_id({**config, "filters": {**config["filters"], "min_price": 1}})


def test_sold_ads_seen_in_the_list_are_marked_gone(monkeypatch, config):
    ad = listed(1, "Lenovo ThinkPad T480", 90)
    _, sold = run_passes(monkeypatch, [(config, [ad]), (config, [{**ad, "available": False}])])
    assert sold["Lenovo ThinkPad T480"]["gone"] is True
    _, back = run_passes(monkeypatch, [(config, [ad])])  # réservation annulée : de nouveau en vente
    assert back["Lenovo ThinkPad T480"]["gone"] is False


# ---------- Suivi des prix ----------

def track(tmp_path, *prices, start=120):
    ad = Ad(title="ThinkPad T480", url="https://www.ebay.fr/itm/1", source="ebay", price=start, shipping=5,
            analysis={"score_rentabilite": 8})
    with Database(tmp_path / f"p{start}.db") as db:
        asyncio.run(db.remember(ad, "analyzed"))
        alerts = [db.record_price_drops({ad.uid: p}, 10) for p in prices]
        return [len(a) for a in alerts], db.ad_data(ad.uid)


def test_small_drops_add_up(tmp_path):
    """−4 € à chaque passage : avant, jamais signalé et prix affiché faux."""
    alerts, ad = track(tmp_path, 116, 112, 108)
    assert alerts == [0, 0, 1] and ad["price"] == 108 and ad["total_price"] == 113
    assert (ad["price_drop"]["from"], ad["price_drop"]["to"]) == (120, 108)


def test_ten_percent_is_enough_for_a_cheap_item(tmp_path):
    assert track(tmp_path, 25, start=30)[0] == [1]    # −5 € sur 30 €
    assert track(tmp_path, 10, start=11.5)[0] == [0]  # −1,50 € : rien à signaler


def test_price_rise_is_recorded_and_clears_the_drop(tmp_path):
    alerts, ad = track(tmp_path, 90, 125, 120)
    assert alerts == [1, 0, 0] and ad["price"] == 120 and "price_drop" not in ad


def test_first_seen_survives_a_new_examination(tmp_path):
    ad = Ad(title="ThinkPad T480", url="https://www.ebay.fr/itm/1", source="ebay", price=90)
    with Database(tmp_path / "f.db") as db:
        asyncio.run(db.remember(ad, "rejected", reason="hors budget"))
        db._sql("UPDATE seen SET seen_at = '2099-01-01T00:00:00+00:00', first_seen = NULL")  # base d'avant
        asyncio.run(db.remember(ad, "analyzed"))
        assert db.search()[0]["first_seen"].startswith("2099-01-01")


def test_rejected_ads_never_push_out_the_analyzed_ones(tmp_path):
    with Database(tmp_path / "s.db") as db:
        asyncio.run(db.remember(Ad(title="Notée", url="https://e.x/0", source="t", price=1), "analyzed"))
        asyncio.run(db.remember_many([(Ad(title=f"n{i}", url=f"https://e.x/{i}", source="t", price=1), "rejected",
                                       False, "hors budget", None) for i in range(1, 9)]))
        assert "Notée" in {ad["title"] for ad in db.search(limit=5)} and len(db.search(limit=5)) == 6


def test_a_great_older_deal_stays_in_a_crowded_list(tmp_path):
    """Boucles jour et nuit : des annonces fraîches sans intérêt ne cachent pas la belle affaire d'il y a dix jours."""
    with Database(tmp_path / "foule.db") as db:
        def add(uid, score, days, **analysis):
            ad = Ad(title=f"a{uid}", url=f"https://e.x/{uid}", source="t", price=50,
                    analysis={"score_rentabilite": score, **analysis})
            asyncio.run(db.remember(ad, "analyzed"))
            db._sql("UPDATE seen SET seen_at = ? WHERE uid = ?",
                    ((datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds"), ad.uid))

        for i in range(8):
            add(i, 2, days=1)       # fraîches, sans intérêt
        for i in range(8, 12):
            add(i, 3, days=9)       # anciennes, sans intérêt
        add(20, 9, days=10)
        add(21, 6, days=12)
        add(22, 4, days=12, cout_reel=50, achat_max=90)   # l'IA se méfie, mais le prix est bon
        add(23, 4, days=12, cout_reel=50, achat_max=40)
        titles = {ad["title"] for ad in db.search(status="analyzed", limit=8)}
        assert titles == {*(f"a{i}" for i in range(8)), "a20", "a21", "a22"}
        assert db.count_ads("analyzed") == db.count_ads() == 16 and db.count_ads("analyzed", days=5) == 8
        assert {ad["title"] for ad in db.search(status="analyzed", limit=8, days=11)} == titles - {"a21", "a22"}


# ---------- Doublons ----------

@pytest.mark.parametrize("a, b, same", [
    ("Lenovo ThinkPad T480 i5 8Go 256 SSD", "ThinkPad T480 i5 8 Go 256Go SSD", True),
    ("ThinkPad T480 i5 8 Go batterie neuve Lyon", "Lenovo T480 thinkpad i7 32Go 1To tactile", False),
    ("Console PS5 Slim très bon état", "PS5 Slim console", True), ("", "PS5", False),
])
def test_same_title(a, b, same):
    assert same_title(a, b) is same


def test_only_true_copies_of_kept_ads_are_duplicates(tmp_path):
    copy, other = "Lenovo ThinkPad T480 i5 8 Go", "ThinkPad T480 i7 32 Go tactile 1 To"

    async def go(status):
        with Database(tmp_path / f"{status}.db") as db:
            ad = Ad(title="Lenovo ThinkPad T480 i5 8Go", url="https://www.leboncoin.fr/ad/1", source="leboncoin",
                    price=150)
            await db.remember(ad, status, fingerprint="thinkpad t480|150")
            return [await db.duplicate_of("thinkpad t480|150", "vinted", title=t) for t in (copy, other)]

    assert asyncio.run(go("analyzed")) == ["leboncoin", None]  # même modèle, même prix, mais une autre machine
    assert asyncio.run(go("rejected")) == [None, None]  # l'original était trop loin : la copie peut convenir


# ---------- Recherche d'un modèle précis ----------

@pytest.mark.parametrize("wanted, found, ok", [
    ("ps5", "ps5 digital", True), ("thinkpad t480", "thinkpad t480s", True), ("thinkpad t480", "thinkpad l480", False),
    ("steam deck oled", "steam deck", True), ("dyson v1", "dyson v10", False), ("iphone 12", "iphone 13", False),
])
def test_same_model(wanted, found, ok):
    assert same_model(wanted, found) is ok


@pytest.mark.parametrize("query, titles", [
    ("macbook pro 2019", ["MacBook Pro 16 pouces 2019 i7", "Apple MacBook Pro 13 2019 Touch Bar"]),
    ("macbook air", ["MacBook Air 13 2017", "MacBook Air M2"]),
    ("nintendo switch", ["Nintendo Switch OLED blanche", "Console Nintendo Switch V2"]),
    ("galaxy s21", ["Samsung Galaxy S21 Ultra", "Samsung S21 128 Go"]),
    ("elitebook 840", ["HP EliteBook 840 G5", "HP 840 G6 i5"]), ("m720q", ["Mini PC Lenovo M720q Tiny"]),
    ("sony wh-1000xm4", ["Sony WH1000XM4 noir", "sony xm4"]), ("imac", ["iMac 27 2017", "iMac M1 24"]),
])
def test_legitimate_variants_are_never_another_model(query, titles):
    """Un faux rejet ferait disparaître une bonne annonce sans que personne le voie."""
    wanted = known_model(query)
    for title in titles:
        found = known_model(title)
        assert not (wanted and found) or same_model(wanted, found), f"{title} → {found}"


def test_search_for_a_model_drops_the_other_models_of_the_brand(config):
    config["filters"].update(drop_uncategorized=False, ignore_category_budget=True,
                             query_groups=[query_words("thinkpad t480")], query_models=["thinkpad t480"])

    def verdict(title):
        return check(Ad(title=title, url="https://www.vinted.fr/items/1-x", source="vinted", price=100), config)

    assert verdict("Lenovo ThinkPad L14 Gen 1") == "hors sujet (autre modèle : thinkpad l14 gen 1)"
    assert verdict("Lenovo T480s i5") is None and verdict("PC portable Lenovo ThinkPad 14 pouces") is None


def test_search_models_are_only_used_when_every_query_is_a_precise_model(client, monkeypatch):
    from dealsniper import engine as engine_module

    c, _ = client
    used = []
    monkeypatch.setattr(engine_module, "run_once", used.append)

    def search(*queries):
        import time
        assert c.post("/api/search-now", json={"queries": list(queries)}).get_json()["ok"]
        for _ in range(100):
            if not c.get("/api/progress").get_json()["running"]:
                break
            time.sleep(0.02)
        return used[-1]["filters"]["query_models"]

    assert search("thinkpad t480", "ps5") == ["thinkpad t480", "ps5"]
    assert search("thinkpad t480", "mini pc") is None  # « mini pc » accepte tous les modèles


def test_rules_version_is_part_of_the_criteria(monkeypatch, config):
    before = criteria_id(config)
    monkeypatch.setattr(filters, "RULES_VERSION", 999)
    assert criteria_id(config) != before
