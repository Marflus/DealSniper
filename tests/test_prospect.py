"""Bénéfice espéré (prospect.py) : l'estimation prudente qui fait le classement."""

import random

import pytest

from dealsniper.prospect import AI_TRUST, QUOTE_TRUST, prospect, repair_odds, trip_cost, trust_of
from dealsniper.ranking import rank_item

WORKS = {"type_affaire": "revente_directe", "facilite_reparation": 10, "panne_probable": "aucune"}
BROKEN = {"type_affaire": "reparation", "facilite_reparation": 8, "panne_probable": "batterie à changer"}


def hope(title="Lenovo ThinkPad T480", price=90.0, typical=200.0, piece=0.0, trust=QUOTE_TRUST, analysis=None, **kw):
    return prospect(title, price, kw.pop("cost", price), typical, piece, trust, analysis or WORKS, **kw)


def test_a_fragile_estimate_counts_less():
    """Même prix, même valeur annoncée : devinée par l'IA seule, elle est ramenée vers le prix demandé."""
    sure, guessed = hope(), hope(trust=AI_TRUST)
    assert 170 < sure.value < 200 and guessed.value < 150
    assert guessed.gain < 0.6 * sure.gain


@pytest.mark.parametrize("market, deep, reference, better_than", [
    ({}, {"revente_typique": 200, "confiance": "élevée"}, None, ({"median": 200, "count": 40}, {}, None)),
    ({"median": 200, "count": 40}, {}, None, ({}, {}, (180, 220))),
    ({}, {}, (180, 220), ({"median": 200, "count": 5}, {}, None)),
    ({"median": 200, "count": 5}, {}, None, ({"median": 200, "low": 150, "high": 260, "count": 30}, {}, None)),
    ({"median": 200, "low": 150, "high": 260, "count": 30}, {}, None, ({}, {}, None)),
])
def test_real_prices_are_trusted_in_order(market, deep, reference, better_than):
    assert trust_of(market, deep, reference) > trust_of(*better_than)


def test_a_repair_can_fail():
    unknown = {**BROKEN, "panne_probable": "inconnue", "facilite_reparation": 4}
    assert repair_odds(WORKS) == 1 and repair_odds(BROKEN) == pytest.approx(0.85)
    assert repair_odds(unknown) == pytest.approx(0.45)
    easy, hard = hope(analysis=BROKEN, piece=20), hope(analysis=unknown, piece=20)
    assert hope(piece=20).gain > easy.gain > hard.gain


def test_too_good_to_be_true_is_not_the_best_deal():
    fair, absurd = hope(price=80), hope(price=20)
    assert absurd.risk > 0.6 and fair.risk < 0.1
    assert absurd.gain < fair.gain  # sans ce risque, 20 € passerait loin devant
    assert hope(price=20, protected=True).gain > absurd.gain  # Vinted, eBay : achat remboursé


def test_masses_of_copies_make_cheap_airpods_suspicious():
    real, copy = (hope("AirPods Pro 2", price=p, typical=120) for p in (85, 25))
    assert real.risk == 0 and copy.risk > 0.9 and copy.gain < 0
    broken = {**BROKEN, "panne_probable": "un écouteur muet"}
    assert hope("AirPods Pro 2 un seul écouteur", price=25, typical=120, analysis=broken).risk == 0


def test_far_away_costs_the_trip():
    assert trip_cost(None) == trip_cost(8) == 0 and trip_cost(60) == pytest.approx(27.5)
    assert hope(trip=trip_cost(60)).gain == pytest.approx(hope().gain - 27.5)


def test_auction_is_judged_on_the_price_it_will_reach():
    auction = hope(price=10, auction=True, limit=120)
    assert 0 < auction.gain < hope(price=65).gain


def test_ranking_never_crashes_on_incomplete_ads():
    """Vieilles analyses, champs absents ou vides : un indice et un verdict quand même."""
    rng = random.Random(3)
    values = {
        "title": ["", None, "ThinkPad T480", "AirPods Pro"], "source": ["vinted", "facebook", "ebay", None],
        "price": [None, 0, 0.5, 45, 90.0, 5000], "shipping": [None, 0, 4.5], "shippable": [None, True, False],
        "price_mode": [None, "fixe", "enchere"], "distance_km": [None, 0, 12, 300], "description": [None, "", "HS"],
        "signals": [None, [], ["marque recherchée : Lenovo"], ["pièce ou accessoire (pas l'appareil complet)"]],
        "status": ["analyzed", "rejected"], "seller": [None, {}, {"positive_pct": 80, "reviews": 2}],
        "analysis": [None, {}, WORKS, BROKEN, {**BROKEN, "valeur_revente_estimee": 180, "cout_piece_estime": None},
                     {**WORKS, "valeur_revente_estimee": 150, "facilite_vente": 9, "score_rentabilite": 8},
                     {"valeur_revente_estimee": 0, "type_affaire": None, "facilite_vente": None}],
        "market": [None, {}, {"median": 200, "count": 3}, {"median": 200, "count": 30, "truncated": True},
                   {"median": 200, "low": 120, "high": 300, "count": 9, "model": "~x"}],
        "market_deep": [None, {}, {"confiance": "faible"}, {"revente_typique": 150, "arnaque": {"niveau": "élevé"}}],
        "first_seen": [None, "", "2026-12-20T10:00:00+00:00", "n'importe quoi"], "price_drop": [None, {}],
    }
    for _ in range(3000):
        item = {key: rng.choice(options) for key, options in values.items()}
        rank = rank_item(item)
        assert 0 <= rank["index"] <= 100 and rank["verdict"] and rank["headline"], item
