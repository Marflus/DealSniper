"""Ce que l'annonce vend vraiment, sur des listes de titres comme sur les sites (tests/titres/, un titre par ligne).
Un titre mal compris ? L'ajouter à la bonne liste suffit à en faire un test."""

from pathlib import Path

import pytest

from dealsniper.config import PROJECT_DIR, load_config
from dealsniper.filters import check, wanted_search
from dealsniper.models import Ad
from dealsniper.utils.products import accessory_kind

TITLES = Path(__file__).with_name("titres")
# Recherches qu'un acheteur d'électronique met dans l'onglet Recherches, sans créer de catégorie pour chacune.
SEARCHES = (("steam deck", 350), ("nintendo switch", 200), ("ps5", 350), ("rtx 3070", 220), ("sony wh-1000xm4", 130),
            ("ipad air", 220), ("gopro hero", 150), ("elitedesk 800 mini", 150), ("lenovo t480", 180),
            ("optiplex micro", 150), ("kindle paperwhite", 70), ("trottinette xiaomi", 200), ("airpods pro", 110),
            ("manette xbox elite", 70))


def titles(name):
    lines = (TITLES / name).read_text(encoding="utf-8").splitlines()
    return [line for line in lines if line and not line.startswith("#")]


def priced(name):
    return [(title, float(price)) for title, price in (line.rsplit("|", 1) for line in titles(name))]


def ad(title, price, **more):
    return Ad(title=title, url=f"https://www.vinted.fr/items/{abs(hash(title))}", source="vinted", price=price, **more)


@pytest.fixture
def shipped():
    """La configuration fournie, avec les recherches ci-dessus en plus."""
    config = load_config(PROJECT_DIR / "config.example.yaml")
    config["searches"] += [{"query": q, "condition": "any", "max_price": p} for q, p in SEARCHES]
    return config


def test_a_device_is_not_taken_for_one_of_its_parts():
    """« MacBook clavier HS », « Dyson batterie HS », « Switch sans joy-con » : l'IA ne les estimait pas comme
    l'appareil, et les meilleures réparations finissaient en bas de la liste."""
    assert [t for t in titles("appareils.txt") if accessory_kind(t)] == []


def test_a_part_or_a_game_is_not_taken_for_the_device():
    assert [t for t in titles("pieces.txt") if not accessory_kind(t)] == []


def test_ads_found_by_your_searches_are_kept(shipped):
    """Une annonce visée par une recherche était jetée « hors catégorie » si aucune catégorie ne la couvrait."""
    assert {t: why for t, price in priced("gardees.txt") if (why := check(ad(t, price), shipped))} == {}


def test_useless_ads_do_not_reach_the_ai(shipped):
    assert [t for t, price in priced("ecartees.txt") if check(ad(t, price), shipped) is None] == []


def test_a_search_gives_its_name_and_its_budget(shipped):
    paper = ad("Liseuse Kindle Paperwhite 2021", 60)
    assert check(paper, shipped) is None and paper.category == "Kindle paperwhite"
    assert check(ad("Kindle Paperwhite signature", 95), shipped) == "hors budget (95 € > 70 €)"
    assert check(ad("Vélo de route Btwin", 60), shipped) == "hors catégorie"
    shipped["searches"].append({"query": "iphone (13,14)", "condition": "any"})  # sans prix max
    phone = ad("iPhone 13 128 Go", 900)
    assert check(phone, shipped) is None and phone.category == "Iphone"
    # La plus précise des recherches donne le nom.
    shipped["searches"].append({"query": "kindle", "max_price": 40})
    assert wanted_search("Kindle Paperwhite 11", shipped)["query"] == "kindle paperwhite"


def test_the_model_is_enough_to_find_the_category(shipped):
    for title, category in (("Lenovo T480 i5 8 Go", "PC portables pros"), ("HP 840 G5 i5", "PC portables pros"),
                            ("Dell 7490 i5", "PC portables pros")):
        found = ad(title, 90)
        assert check(found, shipped) is None and found.category == category, title
    oled = ad("Nintendo Switch OLED blanche", 130)  # « oled » en faisait un téléviseur
    assert check(oled, shipped) is None and oled.category == "Nintendo switch"
    tv = ad("TV LG OLED 55 trait vertical", 120)
    assert check(tv, shipped) is None and "TV" in tv.category


def test_the_price_tells_the_console_from_the_game(shipped):
    game, console = ad("Nintendo Switch Animal Crossing", 35), ad("Nintendo Switch Animal Crossing", 160)
    assert check(game, shipped) == "jeu ou accessoire seul"
    assert check(console, shipped) is None and not any("accessoire" in s for s in console.signals)


def test_accessories_are_kept_when_you_look_for_them(shipped):
    pad, case = ad("Manette Xbox Elite Series 2", 60), ad("Coque iPhone 13", 5)
    assert check(pad, shipped) is None
    assert "jeu ou accessoire (pas la console elle-même)" in pad.signals  # l'IA n'estime pas une Xbox
    shipped["searches"] += [{"query": "logitech mx keys", "max_price": 60}, {"query": "ssd samsung 1 to"}]
    keyboard, disk = ad("Clavier Logitech MX Keys", 40), ad("SSD Samsung 990 Pro 1 To", 60)
    for product in (keyboard, disk):  # un produit complet, malgré son premier mot
        assert check(product, shipped) is None and not any("accessoire" in s for s in product.signals), product.title
    shipped["searches"].append({"query": "iphone 13", "max_price": 300})
    assert check(case, shipped) == "pièce ou accessoire seul"
    shipped["searches"].append({"query": "joycon switch", "max_price": 60})
    assert check(ad("Joy-Con Nintendo Switch neufs", 45), shipped) is None  # écrit avec ou sans tiret
    shipped["filters"]["drop_accessories"] = False  # réglage « Écarter les accessoires » désactivé
    assert check(case, shipped) is None and "pièce ou accessoire (pas l'appareil complet)" in case.signals
