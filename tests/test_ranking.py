"""Classement unique (ranking.py) : verdict, indice, raisons, et ordre des notifications."""

from datetime import UTC, datetime, timedelta

import pytest

from dealsniper import analyzer
from dealsniper.filters import check
from dealsniper.models import Ad
from dealsniper.ranking import BANDS, order_key, promise, rank_ad, rank_item
from dealsniper.tastes import Tastes

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
QUOTE = {"model": "thinkpad t480", "median": 200, "count": 12, "source": "annonces"}


def item(price=100.0, resale=200.0, score=8, title="Lenovo ThinkPad T480 i5", source="ebay", hours=48.0, **extra):
    """Annonce analysée telle que l'interface la reçoit. Achat max : 120 € pour une revente de 200 €."""
    analysis = {"type_affaire": "revente_directe", "score_rentabilite": score, "facilite_reparation": 10,
                "facilite_vente": 8, "panne_probable": "aucune", "cout_piece_estime": 0,
                "valeur_revente_estimee": resale, "marge_nette_estimee": 0, **extra.pop("analysis", {})}
    ad = Ad(title=title, url="https://www.ebay.fr/itm/1", source=source, price=price,
            description=extra.pop("description", "Très bon état, fonctionne parfaitement, vendu avec chargeur."),
            market=extra.pop("market", QUOTE), price_mode=extra.pop("price_mode", "fixe"),
            shipping=extra.pop("shipping", 0))
    ad.analysis = analyzer.make_realistic(analysis, ad)
    return {**ad.to_dict(), "status": "analyzed", "first_seen": (NOW - timedelta(hours=hours)).isoformat(), **extra}


def rank(**kwargs):
    return rank_item(item(**kwargs), now=NOW)


@pytest.mark.parametrize("price, verdict", [(60, "acheter"), (120, "acheter"), (121, "negocier"), (150, "negocier"),
                                            (151, "passer"), (400, "passer")])
def test_verdict_follows_the_max_price(price, verdict):
    result = rank(price=price)
    assert result["verdict"] == verdict and result["limit"] == 120
    low, high = BANDS[verdict]
    assert low <= result["index"] <= high


def test_a_fault_the_ai_missed_is_to_check():
    """L'IA lit vite : notée « rien à réparer » alors que le titre dit HS, l'annonce n'est plus « à acheter »."""
    fine, broken = rank(price=80), rank(price=80, title="ThinkPad T480 HS")
    bare = rank(price=80, title="ThinkPad T480 sans SSD")
    assert broken["verdict"] == "verifier" and broken["check"] == "panne citée dans l'annonce"
    assert "rien à réparer" in fine["plus"] and "rien à réparer" not in broken["plus"]
    assert bare["check"] == "annoncé incomplet" and fine["expected"] > bare["expected"] > broken["expected"]
    seen = {"type_affaire": "reparation", "panne_probable": "batterie", "facilite_reparation": 9}
    assert rank(price=80, title="ThinkPad T480 batterie HS", analysis=seen)["verdict"] == "acheter"  # déjà comptée
    deep = {"confiance": "élevée", "revente_typique": 200}
    assert rank(price=80, title="ThinkPad T480 HS", market_deep=deep)["verdict"] == "acheter"  # annonce lue en entier


def test_a_locked_device_or_a_swap_is_never_a_blind_buy():
    locked = rank(price=80, description="Très bon état mais je n'ai plus le mot de passe.")
    swap = rank(price=80, title="Échange ThinkPad T480 contre PS4")
    assert (locked["verdict"], locked["check"]) == ("verifier", "appareil peut-être verrouillé")
    assert (swap["verdict"], swap["check"]) == ("verifier", "échange demandé")


def test_better_price_always_ranks_higher():
    orders = [rank(price=p)["order"] for p in range(60, 200, 5)]  # en dessous, le prix devient trop beau
    assert orders == sorted(orders, reverse=True) and len(set(orders)) == len(orders)  # aucune égalité


def test_absolute_profit_matters_at_equal_discount():
    """Même décote : 100 € de bénéfice passent avant 10 €."""
    big = rank(price=100, resale=200)
    small = rank(price=10, resale=20, title="Souris Logitech", market=None)
    assert big["index"] > small["index"]


def test_offer_gives_the_price_to_propose_to_the_seller():
    vinted = rank(price=130, source="vinted", shipping=None)  # 142,20 € frais et port compris
    assert vinted["verdict"] == "negocier" and vinted["limit"] == 120 and vinted["offer"] == 108
    assert "22 € au-dessus de l'achat max" in vinted["minus"]


@pytest.mark.parametrize("change, reason", [
    ({"analysis": {"type_affaire": "reparation", "panne_probable": "inconnue"}}, "panne inconnue"),
    ({"analysis": {"type_affaire": "reparation", "panne_probable": "port de charge", "facilite_reparation": 3}},
     "réparation difficile"),
    ({"score": 4}, "l'IA y voit un risque"),
    ({"price": 20}, "prix anormalement bas"),
    ({"price_mode": "enchere", "analysis": {"marge_nette_estimee": 60}}, "enchère en cours"),
    ({"seller": {"positive_pct": 88, "reviews": 40}}, "vendeur mal noté"),
    ({"signals": ["pièce ou accessoire (pas l'appareil complet)"]}, "pièce ou accessoire"),
    ({"market_deep": {"confiance": "faible", "revente_typique": 200}}, "peu de prix réels trouvés"),
])
def test_good_price_with_a_doubt_is_to_check_and_says_why(change, reason):
    sure, doubtful = rank(price=80), rank(**{"price": 80, **change})
    assert sure["verdict"] == "acheter" and sure["check"] is None
    assert doubtful["verdict"] == "verifier" and doubtful["check"] == reason
    assert doubtful["index"] < sure["index"]


def test_photo_alert_is_shown_without_changing_the_verdict():
    """La revente vérifiée tient déjà compte de la photo : le défaut est signalé, l'annonce reste à acheter."""
    deep = {"confiance": "élevée", "photo": {"etat": "moyen", "alertes": ["rayure visible sur le capot"]}}
    result = rank(price=80, market_deep=deep)
    assert result["verdict"] == "acheter" and result["minus"] == ["photo : rayure visible sur le capot"]


def test_probable_scam_is_to_avoid_even_at_a_great_price():
    risky = rank(price=60, market_deep={"confiance": "élevée", "arnaque": {"niveau": "élevé"}})
    assert risky["verdict"] == "passer" and risky["headline"] == "À éviter : risque d'arnaque élevé"
    assert risky["index"] < rank(price=140)["index"]  # derrière une annonce saine à négocier


def test_heavy_fault_or_lost_auction_is_not_worth_it():
    assert rank(price=80, score=2)["verdict"] == "passer"  # panne lourde selon l'IA
    assert rank(price=140, price_mode="enchere")["verdict"] == "passer"  # l'enchère ne redescendra pas


def test_unknown_price_or_value_goes_to_the_middle():
    no_price = rank(price=None)
    no_value = rank_item({"title": "Objet", "source": "ebay", "price": 50, "status": "analyzed"}, now=NOW)
    for result, reason in ((no_price, "prix à demander"), (no_value, "valeur inconnue")):
        assert result["verdict"] == "verifier" and 40 <= result["index"] <= 55 and reason in result["minus"]


def test_freshness_price_drop_and_distance():
    base = rank(price=110)["order"]
    drop = {"from": 160, "to": 110, "at": (NOW - timedelta(hours=3)).isoformat()}
    assert rank(price=110, hours=1)["order"] > base > rank(price=110, hours=24 * 40)["order"]
    dropped = rank(price=110, price_drop=drop)
    assert dropped["order"] > base and "prix baissé de 50 €" in dropped["plus"]
    pickup = {"price": 110, "source": "leboncoin", "shipping": None}
    near, far = rank(**pickup, distance_km=8, shippable=False), rank(**pickup, distance_km=240, shippable=False)
    assert near["order"] > far["order"] and "à 240 km, sans envoi" in far["minus"]


def test_tastes_move_the_ranking_and_say_why():
    tastes = Tastes.learn([("Lenovo ThinkPad T480", "PC", "revente_directe", 1, True)] * 6
                          + [("TV Samsung 50 pouces", "TV", "revente_directe", 1, False)] * 12)
    liked, neutral = rank_item(item(price=110), None, tastes, NOW), rank(price=110)
    assert liked["order"] > neutral["order"] and "vous gardez souvent : thinkpad" in liked["plus"]
    tv = item(price=110, title="TV LG 43 pouces", category="TV")
    assert "vous masquez souvent : TV" in rank_item(tv, None, tastes, NOW)["minus"]


def test_gone_ads_are_last_whatever_their_index():
    items = [{**i, "rank": rank_item(i, now=NOW)} for i in (item(price=60, gone=True), item(price=200))]
    assert [i["price"] for i in sorted(items, key=order_key)] == [200, 60]


def test_parts_never_go_before_the_devices(config):
    """Budget IA limité : le ventilateur à 6 € ne prend plus la place d'un vrai ThinkPad."""
    config["filters"].update(drop_uncategorized=False, min_price=0)
    ads = [Ad(title=t, url=f"https://www.vinted.fr/items/{i}-x", source="vinted", price=p) for i, (t, p) in enumerate(
        [("Ventilateur ThinkPad T480", 6), ("Lenovo ThinkPad T480 i5", 150), ("Lenovo ThinkPad T480 i5", 90)])]
    for ad in ads:
        check(ad, config)
    assert [ad.price for ad in sorted(ads, key=promise)] == [90, 150, 6]


def test_the_biggest_expected_profit_is_analyzed_first():
    """Sans budget pour tout noter : 100 € espérés avant 20 €, et une valeur inconnue avant une annonce trop chère."""
    def ad(title, price):
        return Ad(title=title, url=f"https://www.ebay.fr/itm/{price}", source="ebay", price=price, shipping=0)

    small, big = ad("Sonos One", 45), ad("MacBook Air M1", 200)
    unknown, dear = ad("Vase ancien", 30), ad("Lenovo ThinkPad T480", 260)
    assert sorted([dear, unknown, small, big], key=promise) == [big, small, unknown, dear]


def test_notifications_use_the_same_order():
    from dealsniper.notifier import _rank

    ads = [Ad.from_dict(item(price=p)) for p in (115, 70, 90)]
    assert [ad.price for ad in _rank(ads)] == [70, 90, 115]
    assert rank_ad(ads[1])["index"] >= rank_ad(ads[0])["index"]
