import asyncio

import pytest

from dealsniper.db import Database
from dealsniper.market import Market, central_median, is_the_device, is_working, model_key
from dealsniper.models import Ad

BRANDS = ["thinkpad", "latitude", "elitebook", "macbook pro", "macbook air", "dyson", "sonos", "bose", "surface pro",
          "thinkcentre", "m720q", "makita", "pc portable", "tv"]


@pytest.mark.parametrize("title, key", [
    ("Lenovo ThinkPad T480 i5 8Go sans SSD", "thinkpad t480"),
    ('Dell Latitude 7490 14" i5', "latitude 7490"),
    ('MacBook Pro 13" 2017 - i5 - 8Go - 256Go', "macbook pro 2017"),
    ("MacBook Air M1 2020 8Go", "macbook air m1"),
    ("HP EliteBook 840 G5", "elitebook 840 g5"),
    ("Microsoft Surface Pro 7", "surface pro 7"),
    ("Bose QuietComfort 35 II", "bose quietcomfort 35"),
    ("Sonos One SL", "sonos one"),
    ("Lenovo ThinkCentre M720q Tiny", "thinkcentre m720q"),
    ("PC portable Asus 15 pouces", None),
    ("TV Samsung 55 pouces", None),
])
def test_model_key(title, key):
    assert model_key(title, BRANDS) == key


def test_working_and_device_detection():
    assert is_working("ThinkPad T480 très bon état") and not is_working("ThinkPad T480 HS ne s'allume plus")
    assert not is_working("Dyson V10 batterie HS") and not is_working("ThinkPad T480 sans SSD")
    assert not is_the_device("Chargeur ThinkPad T480 65W") and not is_the_device("Lot de 3 ThinkPad T480")
    assert is_the_device("ThinkPad T480 avec chargeur")


def test_central_median_ignores_outliers():
    assert central_median([150, 160, 170]) is None  # pas assez d'annonces
    assert central_median([10, 150, 160, 170, 180, 190, 2000]) == 175  # 10 € écarté (moins du tiers)


def make_ad(i, title, price):
    return Ad(title=title, url=f"https://e.x/{i}", source="t", price=price)


def test_quote_from_seen_ads_then_from_ebay_sample(tmp_path):
    config = {"categories": [{"keywords": ["thinkpad", "dyson"]}], "filters": {"min_price": 5}}

    async def scenario():
        db = Database(tmp_path / "m.db")
        calls = []

        async def sampler(query):
            calls.append(query)
            return [(f"Dyson V10 Absolute {i}", p) for i, p in enumerate([150, 160, 170, 180, 190])] + [
                ("Dyson V10 batterie HS", 40), ("Batterie Dyson V10", 30)]  # ignorés : en panne, accessoire

        market = Market(db, config, sampler)
        seen = [make_ad(i, "ThinkPad T480 bon état", p) for i, p in enumerate([200, 210, 220, 230, 240])]
        seen.append(make_ad(9, "ThinkPad T480 HS", 50))  # en panne : pas dans la cote
        await market.observe(seen)
        await market.observe(seen)  # une même annonce n'est comptée qu'une fois
        t480 = await market.quote(make_ad(20, "ThinkPad T480 sans SSD", 90))
        v10 = await market.quote(make_ad(21, "Dyson V10 HS", 40))
        again = await market.quote(make_ad(22, "Dyson V10 moteur HS", 30))
        db.close()
        return t480, v10, again, calls

    t480, v10, again, calls = asyncio.run(scenario())
    # 5 annonces seulement : un quart de leur médiane (220 €), trois quarts du prix de référence (165-225 €).
    assert (t480.median, t480.count, t480.source, t480.completed) == (201, 5, "annonces", True)
    assert (v10.median, v10.count, v10.source) == (159, 5, "ebay")  # 170 € vus, 130-180 € de référence
    assert again.median == 159 and calls == ["dyson v10"]  # échantillon demandé une seule fois


def test_price_history_monthly_median(tmp_path):
    import asyncio

    from dealsniper.db import Database
    from dealsniper.market import monthly_quotes

    with Database(tmp_path / "h.db") as db:
        asyncio.run(db.record_prices([(f"u{i}", "thinkpad t480", p, 1, "ebay", 0)
                                      for i, p in enumerate([180, 190, 200, 210, 220])]))
        asyncio.run(db.record_prices([("hs", "thinkpad t480", 40, 0, "ebay", 0)]))  # en panne : pas dans la cote
        history, floor = monthly_quotes(db.price_history("thinkpad t480"))
    assert [(h["prix"], h["count"]) for h in history] == [(200, 5)] and not floor


def test_price_history_ignores_months_cut_by_the_max_price():
    """« thinkpad ≤ 130 € » : la médiane de ce mois-là (112 €) n'est pas la cote, la courbe ne doit pas plonger."""
    from dealsniper.market import monthly_quotes

    cut = [("2026-10", price, 130.0) for price in (95, 100, 110, 112, 115, 120, 125)]
    free = [("2026-11", price, 0.0) for price in (200, 210, 220, 230, 240)]
    few = [("2026-12", 150, 0.0)]  # une seule annonce : pas une cote
    assert monthly_quotes(cut + free + few) == ([{"date": "2026-11", "prix": 220, "count": 5}], False)
    history, floor = monthly_quotes(cut)
    assert floor and history[0]["prix"] == 112  # rien d'autre : donné comme un plancher
    assert monthly_quotes([]) == ([], False)


def test_game_or_accessory_is_not_the_console(config):
    """« Zelda … NINTENDO Switch » vend un jeu : ni cote de console, ni prix de console pour l'IA."""
    from dealsniper.filters import check
    from dealsniper.market import Market, is_the_device
    from dealsniper.models import Ad
    from dealsniper.utils.products import game_or_accessory

    games = ["The legend of Zelda Echoes of Wisdom NINTENDO Switch", "Manette PS5 DualSense", "FIFA 24 PS4",
             "Super Mario Odyssey Switch", "Jeu Switch Pokemon Violet", "Coque Switch OLED", "Pokémon Jaune Game Boy"]
    consoles = ["Nintendo Switch OLED + 3 jeux", "PS5 digital + manette", "Console PS4 slim 500 Go",
                "Lot Nintendo Switch + Mario Kart", "Sony PlayStation 5 slim", "Steam Deck OLED 512",
                "Switch Lite turquoise", "Game Boy Color jaune", "Xbox Series X 1To",
                "Bonjour je vend ma ps4 marche très bien"]
    others = ["Carte graphique RTX 3080", "Casque Sony WH-1000XM4", "Mario Kart 8 Deluxe"]
    assert all(game_or_accessory(t) for t in games)
    assert not any(game_or_accessory(t) for t in consoles + others)

    zelda = Ad(title=games[0], url="https://www.leboncoin.fr/ad/x/1", source="leboncoin", price=35)
    assert not is_the_device(zelda.title)  # son prix ne fausse pas la cote des consoles
    config["categories"].append({"name": "Consoles", "keywords": ["switch", "ps5"], "max_budget": 300})
    config["filters"]["drop_uncategorized"] = False
    assert Market(db=None, config=config).key(zelda) is None  # pas de cote de console
    check(zelda, config)
    assert any("jeu ou accessoire" in s for s in zelda.signals)  # transmis à l'IA


def test_spare_part_is_flagged_for_the_ai(config):
    """« Ventilateur ThinkPad T480 » (6 €) était estimé au prix d'un ThinkPad réparé (135 €)."""
    from dealsniper.filters import check
    from dealsniper.models import Ad
    from dealsniper.utils.products import part_or_accessory

    parts = ["Ventilateur / Dissipateur Lenovo ThinkPad T480", "Carte Mère Thinkpad T480",
             "Clavier Lenovo ThinkPad T470 T480 Azerty", "Chargeur seul Dyson", "Palmrest Lenovo ThinkPad L14"]
    devices = ["Lenovo ThinkPad T480 i5 8Go", "Dyson V10 batterie HS", "Lot de 3 ThinkPad X280",
               "Écran Samsung 27 pouces", "console Nintendo NES seule sans câbles"]
    assert all(part_or_accessory(t) for t in parts)
    assert not any(part_or_accessory(t) for t in devices)

    ad = Ad(title=parts[0], url="https://www.vinted.fr/items/1-x", source="vinted", price=6)
    config["filters"]["drop_uncategorized"] = False
    config["filters"]["min_price"] = 0
    check(ad, config)
    assert any("pièce ou accessoire" in s for s in ad.signals)


def test_one_off_search_drops_off_topic_results(config):
    """Recherche ponctuelle : Vinted renvoie aussi des articles voisins (t-shirts pour « thinkpad t480 »)."""
    from dealsniper.filters import check
    from dealsniper.models import Ad
    from dealsniper.utils.products import query_words

    config["filters"].update(drop_uncategorized=False, min_price=0, ignore_category_budget=True,
                             query_words=query_words("thinkpad t480"))
    shirt = Ad(title="YFG Pave T-Shirt Rapper", url="https://www.vinted.fr/items/2-x", source="vinted", price=9)
    laptop = Ad(title="Lenovo T480s i5", url="https://www.vinted.fr/items/3-x", source="vinted", price=150)
    assert check(shirt, config) == "hors sujet (trop peu de mots de la recherche)"
    assert check(laptop, config) is None

    config["filters"]["query_words"] = query_words("chaussures blanches taille 43")
    shoes = Ad(title="Baskets blanches", url="https://www.vinted.fr/items/4-x", source="vinted", price=15,
               description="Taille : 43")
    polo = Ad(title="Polo homme", url="https://www.vinted.fr/items/5-x", source="vinted", price=5,
              description="Taille : XL")
    assert check(shoes, config) is None  # la taille de la carte Vinted compte comme un mot
    assert check(polo, config) == "hors sujet (trop peu de mots de la recherche)"  # « Taille » seul ne compte pas


def test_vinted_card_details_are_kept():
    from dealsniper.sites.vinted import _clean_vinted_title, _vinted_details

    raw = ("Lenovo ThinkPad T480 | i7, 16GB, Marque: Lenovo, Modèle: ThinkPad T480, État: Très bon état, "
           "Taille: 14, 279.00 €, 293.65 €")
    assert _clean_vinted_title(raw) == "Lenovo ThinkPad T480 | i7, 16GB"
    assert _vinted_details(raw) == "Marque : Lenovo | Modèle : ThinkPad T480 | État : Très bon état | Taille : 14"
    assert _vinted_details("Des baskets") == ""


def test_accessories_do_not_pollute_the_quote():
    """MacBook Air M1 : 6 housses, boîtes et hubs à 5-15 € donnaient une cote de 139 € (vraies M1 écartées)."""
    from dealsniper.market import central_median, is_the_device, is_working

    junk = ["Boite Macbook Air 13\" M1", "Hub USB-C multipuerto Compatible MacBook Air M1",
            "Finite Case for MacBook Air 13.3", "BlueSwan Custodia Macbook Air 13",
            "Top Case et carte mère MacBook Air"]
    assert not any(is_the_device(t) for t in junk)
    assert is_the_device("MacBook Air M1 2020") and is_the_device("Top état MacBook Air M1")
    assert not is_working("MacBook Air M1 écran noir quand on l'incline")
    prices = [5, 8, 8.9, 12, 15, 15, 139, 150, 200, 290, 300, 340, 350, 350]
    assert central_median(prices) > 250  # les prix sans rapport ne tirent plus la cote vers le bas
    assert central_median([200, 210, 220, 230, 240]) == 220


def test_longer_searches_need_half_of_their_words():
    from dealsniper.utils.products import matches_query, query_words

    words = query_words("macbook air m1")
    assert matches_query("MacBook Air M1 2020", words) and matches_query("Ordinateur Mac Book Air 2020", words)
    assert not matches_query("iPad Air 5 64 gb", words)
    shoes = query_words("chaussures blanches taille 43")
    assert matches_query("Nike Air Force 1 blanc Taille : 43", shoes)
    assert not matches_query("Polo homme Taille : 43", shoes)


def test_controllers_and_games_named_after_the_platform():
    """Passage réel : « Sony PlayStation 5 DualSense » (manette, 75 €) notifiée au prix d'une PS5."""
    from dealsniper.utils.products import game_or_accessory, part_or_accessory

    accessories = ["Sony PlayStation 5 DualSense White Dragon Custom", "PS5 controller DualSense 30th anniversary",
                   "Minecraft Nintendo Switch", "Nintendo Switch Sports", "Original Nintendo Switch Netzteil USB-C",
                   "Nintendo Switch Joy-Con", "Nintendo Switch /OLED/2 Zubehör"]
    consoles = ["PS5 digital + manette", "Nintendo Switch + 2 jeux + manette Pro", "PS4 Pro avec 2 manettes",
                "Nintendo Switch OLED et manette pro", "Console PS4 slim 500 Go", "Nintendo Switch mit Zubehör"]
    assert all(game_or_accessory(t) for t in accessories)
    assert not any(game_or_accessory(t) for t in consoles)
    assert part_or_accessory("Placa Mae Latitude E6430")


def quotes(tmp_path, config, seen, *asked):
    """Cotes des titres demandés, après avoir vu ces (titre, prix)."""
    async def scenario():
        db = Database(tmp_path / "q.db")
        market = Market(db, config)
        await market.observe([make_ad(i, title, price) for i, (title, price) in enumerate(seen)])
        found = [await market.quote(make_ad(900 + i, title, 50)) for i, title in enumerate(asked)]
        db.close()
        return found

    return asyncio.run(scenario())


def search_config(config, query, **search):
    config["searches"] = [{"query": query, **search}]
    config["sites"] = {"t": {"enabled": True, "searches": []}}
    return config


def test_unknown_model_is_compared_with_the_ads_of_the_same_search(tmp_path, config):
    """« Skis Rossignol » : aucun modèle connu, l'IA estimait seule. Les annonces de la recherche donnent un ordre."""
    from dealsniper.analyzer import format_ad, make_realistic, sanitize_analysis

    prices = [70, 80, 85, 90, 95, 100, 110, 120, 130, 140]
    seen = [(f"Skis Rossignol Experience {150 + i}", p) for i, p in enumerate(prices)]
    seen += [("Skis Rossignol fissurés", 15), ("Housse skis Rossignol", 12)]  # abîmés, accessoire : pas comparés
    quote, other = quotes(tmp_path, search_config(config, "skis rossignol"), seen, "Skis Rossignol 160", "Skis Salomon")
    assert (quote.model, quote.count, quote.median) == ("~ski rossignol", 10, 98)
    assert (quote.low, quote.high) == (84, 122) and other is None

    ad = make_ad(1, "Skis Rossignol 160", 50)
    ad.market = quote.as_dict()
    assert "annonces semblables 84-122 € (10 annonces)" in format_ad(1, ad, 200)
    crazy = make_realistic(sanitize_analysis({"valeur_revente_estimee": 400, "score_rentabilite": 9,
                                              "type_affaire": "revente_directe"}), ad)
    assert crazy["valeur_typique"] == 152.5 and crazy["source_revente"] == "semblables"  # 1,25 × 122 €
    fair = make_realistic(sanitize_analysis({"valeur_revente_estimee": 130, "score_rentabilite": 8}), ad)
    assert fair["valeur_typique"] == 130 and fair["source_revente"] == "ia"


def test_similar_ads_need_similar_prices_and_no_price_limit(tmp_path, config):
    wide = [(f"Ski numéro {i}", p) for i, p in enumerate([20, 30, 45, 60, 90, 150, 220, 300, 400, 500])]
    assert quotes(tmp_path, search_config(config, "ski"), wide, "Ski Rossignol") == [None]
    capped = [(f"Kindle Paperwhite {i}", p) for i, p in enumerate([40, 45, 50, 52, 55, 58, 60, 62, 65])]
    limited = search_config(config, "kindle paperwhite", max_price=70)
    (tmp_path / "2").mkdir()
    assert quotes(tmp_path / "2", limited, capped, "Kindle Paperwhite 11") == [None]  # les plus chères manquent


def test_a_product_range_is_not_a_model(tmp_path, config):
    """« Lenovo IdeaPad » va de 80 à 400 € : la médiane de la gamme écartait un IdeaPad Gaming à 200 €."""
    from dealsniper.market import quote_key

    config["searches"], config["sites"] = [], {"t": {"enabled": True, "searches": [{"query": "pc portable"}]}}
    config["categories"].append({"name": "PC", "keywords": ["ideapad"], "max_budget": 300})
    assert quote_key("Lenovo IdeaPad Gaming RTX", config) == "~ideapad gaming"
    assert quote_key("Lenovo IdeaPad 3", config) == "ideapad 3"
    assert quote_key("ThinkPad T480", config) == "thinkpad t480"
    assert quote_key("Coque IdeaPad", config) is None


def test_few_ads_are_completed_by_the_reference_price(tmp_path, config):
    """Cinq annonces à 300 € ne font pas une cote de 300 € : le repère du T480 (165-225 €) pèse encore trois quarts."""
    search_config(config, "thinkpad t480")
    few = [("ThinkPad T480", p) for p in (290, 295, 300, 305, 310)]
    many = [("ThinkPad T480", p) for p in range(290, 311)]
    (quote,) = quotes(tmp_path, config, few, "ThinkPad T480 i5")
    assert quote.median == 221 and quote.completed and quote.as_dict()["completed"]
    (tmp_path / "2").mkdir()
    (quote,) = quotes(tmp_path / "2", config, many, "ThinkPad T480 i5")
    assert quote.median == 300 and not quote.completed and "completed" not in quote.as_dict()


@pytest.mark.parametrize("text", [
    "iPhone 11 vitre arrière fissurée", "TV Samsung plus d'image", "PS5 ne lit plus les disques",
    "Trottinette ne charge pas", "Dyson V8 batterie à changer", "PC portable s'allume pas",
    "Switch joy-con qui drift", "Console non testée",
    "MacBook sans batterie", "Téléviseur LG trait vertical", "Nintendo Switch sans joy-con", "Moniteur plus de son",
    "Enceinte partiellement fonctionnelle", "Écran avec pixels morts", "PC vendu en l'état"])
def test_a_faulty_device_does_not_make_the_quote(text):
    assert not is_working(text)


@pytest.mark.parametrize("text", [
    "ThinkPad T480 fonctionne sans problème", "Aucune panne, rien à changer", "iPhone 12 débloqué tout opérateur",
    "Écran sans fissure ni rayure", "Perceuse Makita DHP484 sans batterie", "Dyson V10 réparé, batterie changée",
    "PS5 parfait état de marche", "Aucun pixel mort, jamais tombé en panne", "T480 non fumeur, très bon état"])
def test_a_working_device_makes_the_quote(text):
    assert is_working(text)
