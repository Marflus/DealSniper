"""Télés, écrans et PC sans cote : genre, prix courant, pannes (kinds.py, market.py, parts.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from dealsniper import analyzer
from dealsniper.db import Database
from dealsniper.deep import _describe
from dealsniper.kinds import (
    GAMING,
    PROCESSORS,
    SCREENS,
    TECHS,
    TV_AGE,
    TVS,
    base_config,
    card_of,
    kind_of,
    label_of,
    tv_age_bonus,
    usual_price,
)
from dealsniper.market import Market, Quote, free_estimate, quote_key, unit_price, usual_quote
from dealsniper.models import Ad
from dealsniper.parts import part_prices, repair_cost, salvage, stated_fault
from dealsniper.prospect import curve
from dealsniper.ranking import rank_ad

ADS = [tuple(part.strip() for part in line.split("||"))
       for line in (Path(__file__).parent / "titres" / "genres.txt").read_text(encoding="utf-8").splitlines()
       if "||" in line and not line.startswith("#")]


def ad(title, price=60.0, description="", i=1, **extra):
    return Ad(title=title, url=f"https://www.leboncoin.fr/ad/x/{i}.htm", source="leboncoin", price=price,
              description=description, **extra)


def rated(title, price, description=""):
    """Annonce évaluée sans IA, puis classée."""
    item, quote = ad(title, price, description), usual_quote(title, description)
    item.market, item.analysis = quote.as_dict(), free_estimate(item, quote)
    return item.analysis, rank_ad(item)


# ---------- Reconnaissance ----------

def test_kind_of_every_sample_ad():
    assert len(ADS) > 320
    read = {(title, text): kind_of(title, text) or "-" for title, text, _ in ADS}
    assert {key: read[key] for key in read} == {(title, text): wanted for title, text, wanted in ADS}


def test_every_kind_has_a_price_and_a_name():
    keys = [f"tv {size}{tech and ' ' + tech}" for size, prices in TVS.items()
            for tech in ("", *(name for name, price in zip(TECHS, prices, strict=True) if price))]
    keys += [f"ecran {size}" for size in SCREENS]
    keys += [f"pc {'fixe' if i else 'portable'} {card}" for card, prices in GAMING.items() for i in (0, 1) if prices[i]]
    keys += [f"pc {place} {cpu}" for cpu, prices in PROCESSORS.items()
             for place, price in zip(("portable", "mini", "fixe"), prices, strict=True) if price]
    assert len(keys) > 120
    for key in keys:
        low, high = usual_price(key)
        assert 1.2 < high / low < 1.7, key
        assert usual_price("~" + key) == (low, high) and label_of("~" + key) == label_of(key) != "", key
        assert bool(base_config(key)) == key.startswith("pc"), key
    for table in (TVS, SCREENS):  # plus grand, plus cher ; et chaque technologie vaut plus que la précédente
        for column in range(len(table[32])):
            prices = [row[column] for row in table.values() if row[column]]
            assert prices == sorted(prices)
        for row in table.values():
            assert (found := [price for price in row if price]) == sorted(found)
    assert usual_price("kindle paperwhite") is usual_price("") is usual_price("tv 12") is usual_price("pc fixe") is None
    assert label_of("thinkpad t480") == label_of("") == ""


def test_names_are_readable():
    assert [label_of(key) for key in (
        "tv 55 4k", "tv 43", "ecran 27 qhd rapide", "pc portable rtx 3060", "pc fixe i5 8", "pc mini n100",
        "pc portable ryzen 5 5", "pc portable ultra 7")] == [
        "télé 4K de 55 pouces", "télé de 43 pouces", "écran QHD 120 Hz de 27 pouces", "PC portable RTX 3060",
        "PC fixe i5 de 8e génération", "mini PC Intel N100", "PC portable Ryzen 5 5000", "PC portable Core Ultra 7"]


@pytest.mark.parametrize("text, year", [
    ("Samsung UE55TU7025", 2020), ("Samsung UE55MU6105", 2017), ("Samsung QE55Q60R", 2019), ("Samsung QE65S90C", 2023),
    ("LG 55UK6200", 2018), ("LG OLED55C1", 2021), ("LG 55NANO816PA", 2021), ("Philips 55PUS7504", 2019),
    ("Philips 42PFL5405H", 2010), ("Sony KD-55XH9005", 2020), ("Sony KDL-40W605B", 2014), ("TCL 55C725", 2021),
    ("Hisense 55A6BG", 2022), ("Panasonic TX-55GX700", 2019), ("TV Samsung achetée en 2022", 2022),
    ("TV LG de 2018, garantie jusqu'en 2026", 2018), ("TV plasma Panasonic", 2010),
])
def test_the_year_of_a_tv_moves_its_price(text, year):
    assert tv_age_bonus(text, "tv 55 4k") == round(curve(TV_AGE, year) - 1, 2)


def test_no_year_no_change():
    assert tv_age_bonus("TV Samsung 55 pouces 4K", "tv 55 4k") == tv_age_bonus("Samsung 2016", "pc fixe i5 8") == 0
    assert tv_age_bonus("TV LG 43LK5900", "tv 43 hd") > 0  # une Full HD courante date de 2015


# ---------- Prix ----------

def price_of(title, description=""):
    quote = usual_quote(title, description)
    return quote and (quote.low, quote.median, quote.high)


def test_the_price_fits_the_ad():
    assert price_of("TV Samsung 55 pouces 4K") == (195, 232, 270)
    assert price_of("TV Samsung UE55JU6000 4K")[1] == 139   # 2015
    assert price_of("TV Samsung UE55CU7100 4K")[1] == 302   # 2023
    assert price_of("PC portable Asus i5-8250U") == price_of("PC portable Asus i5-8250U 8 Go SSD 256 Go")
    plain, big = (price_of(f"Mini PC i5-8500T {spec}")[1] for spec in ("8 Go SSD 256 Go", "32 Go SSD 1 To"))
    assert big == pytest.approx(plain + 90 + 45, abs=1)     # mémoire et disque, comme pour un modèle connu
    assert price_of("PC Gamer RTX 3060 16 Go SSD 512 Go") == (470, 545, 620)  # la configuration déjà comptée
    assert price_of("PC Gamer RTX 3060 32 Go SSD 1 To")[1] == pytest.approx(545 + 65 + 30, abs=3)
    assert price_of("Lot de 3 TV Samsung 32 pouces") == (135, 180, 225)
    assert price_of("Lot TV Samsung 32 pouces") is None     # combien ?
    assert price_of("ThinkPad T480 i5-8350U") is price_of("Télécommande TV Samsung") is price_of("Canapé") is None


def scenario(tmp_path, config, seen, *asked):
    async def run():
        db = Database(tmp_path / "k.db")
        market = Market(db, config)
        await market.observe(seen)
        found = [await market.quote(item) for item in asked]
        db.close()
        return found

    return asyncio.run(run())


def any_search(config, **search):
    config["searches"], config["sites"] = [], {"leboncoin": {"enabled": True, "searches": [{"query": "tv", **search}]}}
    return config


def test_seen_ads_take_over_the_usual_price(tmp_path, config):
    """Sans annonce vue, le prix courant ; puis les annonces du même genre, ramenées au même âge, comptent de plus en
    plus. Une recherche au prix max trop bas n'en dit rien."""
    asked = ad("TV LG 55 pouces 4K")
    (none,) = scenario(tmp_path, any_search(config), [], asked)
    assert (none.model, none.median, none.count, none.source) == ("~tv 55 4k", 232, 0, "repère")
    assert none.as_dict() == {"model": "~tv 55 4k", "median": 232, "count": 0, "source": "repère", "low": 195,
                              "high": 270, "label": "télé 4K de 55 pouces"}

    seen = [ad(f"TV Samsung 55 pouces 4K n°{i}", 300, i=i) for i in range(10)]
    (tmp_path / "2").mkdir()
    some, old = scenario(tmp_path / "2", any_search(config), seen, asked, ad("TV Samsung UE55JU6000"))
    assert (some.median, some.count, some.completed) == (266, 10, True)  # moitié annonces, moitié prix courant
    assert old.median == round(266 * 0.6) and old.label == some.label      # la même, de 2015

    (tmp_path / "3").mkdir()
    (many,) = scenario(tmp_path / "3", any_search(config), [*seen, *(ad("TV Sony 55 pouces 4K", 300, i=i)
                                                                    for i in range(20, 32))], asked)
    assert (many.median, many.completed) == (300, False)

    (tmp_path / "4").mkdir()
    cheap = [ad(f"TV Samsung 55 pouces 4K n°{i}", 90 + i, i=i) for i in range(15)]
    (capped,) = scenario(tmp_path / "4", any_search(config, max_price=120), cheap, asked)
    assert (capped.median, capped.count) == (232, 0)

    (tmp_path / "5").mkdir()
    (doubtful,) = scenario(tmp_path / "5", any_search(config), cheap[:6], asked)
    assert doubtful.median == 232  # six annonces bien moins chères : sans doute autre chose


def test_prices_are_compared_at_the_same_age_and_configuration():
    assert unit_price("TV Samsung UE55JU6000", "", "~tv 55 4k", 150) == 250                  # 2015, ramenée à 2020
    assert unit_price("PC portable Asus i5-8250U 16 Go", "", "~pc portable i5 8", 190) < 190  # sans ses 8 Go de plus
    assert unit_price("ThinkPad T480 32 Go", "", "thinkpad t480", 300) == 300                # un modèle : inchangé


def test_the_kind_comes_after_the_model_and_before_the_range(config):
    assert quote_key("ThinkPad T480 i5", config) == "thinkpad t480"
    assert quote_key("HP Pavilion 15", config, description="i5-1035G1, 8 Go") == "~pc portable i5 10"
    assert quote_key("HP Victus 16 RTX 3050", config) == "~pc portable rtx 3050"  # et non la carte graphique seule
    assert quote_key("Télécommande TV Samsung 55", config) is None


# ---------- Pannes ----------

@pytest.mark.parametrize("title, description, fault", [
    ("TV Samsung 55 pouces pas d'image mais son ok", "", "rétroéclairage (probable)"),
    ("TV LG", "55 pouces 4K. Plus d'image mais le son fonctionne.", "rétroéclairage (probable)"),
    ("TV Samsung 55 écran noir avec son", "", "rétroéclairage (probable)"),
    ("TV Samsung 55 plus d'image ni de son", "", ""), ("TV Samsung 55 ne s'allume plus", "", ""),
    ("TV Samsung 55 pas d'image", "", ""), ("TV Samsung 55 pas d'image, vendue avec son pied", "", ""),
    ("TV Samsung 55 rétroéclairage HS", "", "rétroéclairage"),
    ("Télé LG 43 barres led à changer", "", "rétroéclairage"),
    ("TV Samsung 55 dalle fissurée", "", "dalle"), ("TV Samsung 55 écran cassé", "", "dalle"),
    ("TV Samsung 55 lignes verticales", "", "dalle"), ("TV Samsung 55 impact sur l'écran", "", "dalle"),
    ("TV Samsung 55 T-con HS", "", "carte T-con"), ("TV Samsung 55 carte mère HS", "", "carte mère"),
    ("TV Samsung 55 alimentation HS", "", "alimentation"), ("TV Samsung 55 sans rayure, dalle impeccable", "", ""),
    ("Écran PC Dell 24 dalle cassée", "", "dalle"), ("Écran HS Dell 24 pouces", "", ""),
    ("PC portable HP i5-8250U écran cassé", "", "écran"),
    ("PC portable Asus i5-8250U charnière cassée", "", "charnière"),
    ("PC gamer RTX 3070 carte graphique HS", "", "carte graphique"),
    ("PC portable gamer RTX 3060 carte graphique HS", "", ""),  # soudée : ce n'est pas une pièce
])
def test_the_ad_says_what_is_broken(title, description, fault):
    assert stated_fault(title, description) == fault


def test_price_of_the_parts():
    tv = "TV Samsung 55 pouces 4K"
    assert part_prices(tv, "dalle") == {"dalle": usual_price("tv 55 4k")}          # une dalle neuve vaut la télé
    assert repair_cost(20, tv, "dalle fissurée") == 195 and repair_cost(90, tv, "rétroéclairage") == 60
    assert repair_cost(0, tv, "rétroéclairage ou dalle") == 12                     # l'une ou l'autre : la moins chère
    assert repair_cost(0, tv, "rétroéclairage et carte T-con") == 12 + 20          # les deux
    assert part_prices("PC Gamer RTX 3060", "carte graphique") == {"carte graphique": (255, 300)}
    assert card_of("~pc fixe rtx 3060") == "rtx 3060" and card_of("~pc portable rtx 3060") is None


def test_a_dead_gaming_pc_is_worth_its_parts():
    title = "PC Gamer RTX 3060 32 Go SSD 1 To ne s'allume plus"
    assert salvage(title, "") == {"carte graphique": 255, "mémoire": 135, "disque": 85}
    assert salvage(title, "", "carte graphique HS") == {"mémoire": 135, "disque": 85}
    assert salvage("PC portable gamer RTX 3060 32 Go SSD 1 To HS", "") == {"mémoire": 135, "disque": 85}
    assert salvage("TV Samsung 55 pouces HS", "") == {}


# ---------- Notation et classement ----------

def test_a_broken_tv_is_judged_on_what_is_broken():
    """« TV pas d'image » : 12 à 60 € de pièces si le son marche, rien à faire si la dalle est cassée."""
    light, good = rated("TV Samsung UE55TU7025 pas d'image mais son ok", 40)
    panel, bad = rated("TV LG 55 pouces 4K écran cassé", 40)
    assert (light["panne_probable"], light["source_revente"]) == ("rétroéclairage (probable)", "courants")
    assert 12 <= light["cout_piece_estime"] <= 60 and light["achat_max"] > 80 and good["index"] > 50
    assert panel["achat_max"] <= 0 and bad["verdict"] == "passer"
    assert good["verdict"] == "verifier"  # prix courant d'un genre : à confirmer avant d'acheter


def test_the_ai_is_given_the_usual_price_and_kept_close_to_it():
    item = ad("TV Samsung 55 pouces 4K écran cassé", 40)
    item.market = usual_quote(item.title).as_dict()
    line = analyzer.format_ad(1, item, 100)
    assert "prix courants 195-270 € (télé 4K de 55 pouces)" in line and "pièces : dalle 195-270 €" in line
    assert "prix courants X-Y €" in analyzer.SYSTEM_PROMPT
    assert "Prix courants, télé 4K de 55 pouces (indicatif) : 195-270 €" in _describe(item)

    def typical(estimate):
        raw = {"type_affaire": "revente_directe", "score_rentabilite": 8, "valeur_revente_estimee": estimate}
        clean = analyzer.make_realistic(analyzer.sanitize_analysis(raw), item)
        return clean["valeur_typique"], clean["source_revente"]

    assert typical(600) == (270 * 1.2, "courants") and typical(100) == (195 * 0.7, "courants")
    assert typical(250) == (250, "ia")  # plausible : l'estimation de l'IA est gardée
    assert typical(40) == (40, "ia")    # si basse qu'elle dit autre chose : une pièce, une télé de 24 pouces…


def test_the_reason_is_told():
    _, rank = rated("TV Samsung 55 pouces 4K", 60)
    assert "prix courants d'occasion (télé 4K de 55 pouces)" in rank["plus"]
    _, rank = rated("PC Gamer RTX 3060 16 Go SSD 512 Go ne s'allume plus", 250)
    assert "carte graphique, mémoire, disque : environ 375 € à revendre à part" in rank["plus"]


def test_ads_seen_before_get_the_right_price(client, config):
    """« HP Victus 16 RTX 3050 », vue avant, avait la cote de la carte graphique seule (100 €)."""
    test_client, _ = client

    async def seed():
        from dealsniper.config import data_dir

        db = Database(data_dir() / "dealsniper.db")
        item = ad("HP Victus 16 RTX 3050", 250, category="PC portables pros",
                  market={"model": "rtx 3050", "median": 100, "count": 12, "source": "annonces"},
                  analysis={"type_affaire": "revente_directe", "score_rentabilite": 3, "facilite_vente": 7,
                            "realiste": True, "valeur_typique": 100, "source_revente": "cote",
                            "valeur_revente_ia": 450, "valeur_revente_estimee": 90, "marge_nette_estimee": -180})
        await db.remember(item, "analyzed")
        free = ad("HP Victus 15 RTX 3050", 250, i=2, category="PC portables pros", market=item.market)
        free.analysis = free_estimate(free, Quote("rtx 3050", 100, 12, "annonces"))
        await db.remember(free, "analyzed")
        db.close()
        return item.uid, free.uid

    uids = asyncio.run(seed())
    found = {a["uid"]: a for a in test_client.get("/api/ads?view=all").get_json()["ads"]}
    for uid in uids:  # notée par l'IA, et sans elle
        assert found[uid]["market"]["label"] == "PC portable RTX 3050"
        assert found[uid]["analysis"]["valeur_revente_estimee"] > 380
        assert found[uid]["analysis"]["marge_nette_estimee"] > 100
        assert test_client.get(f"/api/ads/{uid}/history").get_json()["label"] == "PC portable RTX 3050"
