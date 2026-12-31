"""Règle d'argent unique (costs.py) : coût réel, achat max, offre au vendeur, et son usage dans la notation."""

import pytest

from dealsniper import analyzer
from dealsniper.costs import cap_score, cost_of, max_buy, offer_for, price_ratio, purchase_cost
from dealsniper.market import Quote, free_estimate
from dealsniper.models import Ad


def ad(title="ThinkPad T480 i5", price=100.0, source="vinted", **extra):
    return Ad(title=title, url=f"https://www.{source}.fr/items/1-x", source=source, price=price, **extra)


def raw(resale, score=8, piece=0, **extra):
    return {"type_affaire": "revente_directe", "score_rentabilite": score, "facilite_reparation": 10,
            "facilite_vente": 8, "panne_probable": "aucune", "cout_piece_estime": piece,
            "valeur_revente_estimee": resale, "marge_nette_estimee": 0, **extra}


def test_vinted_buyer_fees_match_the_price_shown_on_the_card():
    """La carte Vinted affiche « 279.00 €, 293.65 € » : 5 % + 0,70 € ajoutés d'office au paiement."""
    cost = purchase_cost(279, 0, "vinted", {"fees": {"vinted": {"percent": 5, "fixed": 0.70}}})
    assert cost.total == 293.65 and cost.fees == 14.65 and not cost.estimated


def test_cost_depends_on_the_site_and_the_delivery():
    vinted = purchase_cost(100, None, "vinted")  # port non donné par la liste : estimé
    assert (vinted.total, vinted.shipping, vinted.estimated) == (110.7, 5, True)
    assert purchase_cost(100, None, "leboncoin").total == 100  # remise en main propre : aucun frais
    assert purchase_cost(100, 6, "leboncoin").total == 111.7   # livré : port affiché + paiement sécurisé
    assert purchase_cost(100, 8, "ebay").total == 108 and purchase_cost(None, 5, "vinted") is None
    assert purchase_cost(100, None, "vinted", {"fees": {}}).total == 100  # frais désactivés dans config.yaml
    assert cost_of({"price": 100, "shipping": None, "source": "vinted"}).total == 110.7


@pytest.mark.parametrize("source, shipping", [("vinted", None), ("leboncoin", 6), ("leboncoin", None), ("ebay", 8)])
def test_offer_leads_exactly_to_the_max_cost(source, shipping):
    """Le prix proposé au vendeur, une fois port et frais ajoutés, ne dépasse jamais l'achat max (à 1-2 € près)."""
    limit = 133
    offer = offer_for(limit, shipping, source)
    assert limit - 2 < purchase_cost(offer, shipping, source).total <= limit
    assert offer_for(None, shipping, source) is None


def test_score_cap_follows_the_target_margin_not_a_fixed_amount():
    """Avant : moins de 20 € de marge = 4/10 max, donc un jeu à 5 € revendu 30 € ne pouvait pas être bien noté."""
    small = analyzer.make_realistic(raw(30), ad("Zelda Switch", 5, "ebay"))
    assert small["marge_nette_estimee"] < 20 and small["score_rentabilite"] == 8
    big = analyzer.make_realistic(raw(600), ad("Vélo", 420, "ebay"))  # +66 € mais 11 % seulement de la revente
    assert big["marge_nette_estimee"] > 40 and big["score_rentabilite"] == 6
    assert [cap_score(9, r) for r in (0.5, 1, 1.1, 1.25, 1.3)] == [9, 9, 6, 6, 4]
    assert price_ratio(10, 0) == 9 and price_ratio(10, None) == 9


def test_vinted_fees_can_turn_a_deal_into_a_negotiation():
    """110 € affichés sur Vinted coûtent 121,20 € : au-dessus de l'achat max (120 €), donc à négocier."""
    on_ebay = analyzer.make_realistic(raw(200), ad(price=110, source="ebay", title="Objet"))
    on_vinted = analyzer.make_realistic(raw(200), ad(price=110, title="Objet"))
    assert on_ebay["achat_max"] == on_vinted["achat_max"] == max_buy(200) == 120
    assert on_ebay["score_rentabilite"] == 8 and on_vinted["score_rentabilite"] == 6
    assert "110 € (≈ 121 € tout compris)" in analyzer.format_ad(1, ad(price=110, title="Objet"), 100)
    assert "tout compris" not in analyzer.format_ad(1, ad(price=110, source="ebay", title="Objet"), 100)


def quoted(median, count=8, **extra):
    return {"model": "thinkpad t480", "median": median, "count": count, "source": "annonces", **extra}


def test_solid_quote_bounds_the_estimate_both_ways():
    low = analyzer.make_realistic(raw(140), ad(source="ebay", market=quoted(200)))
    assert low["valeur_typique"] == 160 and low["source_revente"] == "cote"  # pas moins de 80 % d'une cote solide
    few = analyzer.make_realistic(raw(140), ad(source="ebay", market=quoted(200, count=5)))
    assert few["valeur_typique"] == 140 and few["source_revente"] == "ia"  # peu d'annonces : simple plafond
    part = analyzer.make_realistic(raw(25), ad("Truc T480", source="ebay", market=quoted(200)))
    assert part["valeur_typique"] == 25  # très en dessous : une pièce non reconnue ne vaut pas l'appareil


def test_truncated_quote_is_only_a_floor():
    """Cote de 112 € faite d'annonces cherchées sous 130 € : la vraie valeur est au-dessus."""
    item = ad(source="ebay", market=quoted(112, truncated=True))
    text = analyzer.format_ad(1, item, 100)
    assert "cote d'au moins 112 €" in text and "repère 165-225 €" in text
    clean = analyzer.make_realistic(raw(210), item)
    assert clean["valeur_typique"] == 210 and clean["source_revente"] == "ia"
    assert analyzer.make_realistic(raw(120), item)["valeur_typique"] == 165  # ramenée au bas du repère
    unknown = ad("Objet rare", source="ebay", market=quoted(112, truncated=True))
    assert analyzer.make_realistic(raw(90), unknown)["valeur_typique"] == 112


def test_better_configuration_may_exceed_the_median():
    item = ad("ThinkPad T480 i7 32 Go", source="ebay", market=quoted(200))  # i7 : + 10 %, 32 Go : + 90 €
    assert analyzer.make_realistic(raw(400), item)["valeur_typique"] == 310
    assert "cote 200 € en état de marche (8 annonces), jusqu'à 310 € pour cette configuration" in \
        analyzer.format_ad(1, item, 100)


def test_smaller_configuration_is_worth_less_than_the_median():
    """Un Celeron avec 4 Go n'a pas la cote d'un i5 avec 8 Go : plafond et plancher descendent."""
    item = ad("ThinkPad T480 Celeron 4 Go", source="ebay", market=quoted(200))  # - 35 %, - 20 €
    assert analyzer.make_realistic(raw(200), item)["valeur_typique"] == 110
    assert analyzer.make_realistic(raw(75), item)["valeur_typique"] == 88  # 80 % de 110 €
    assert "plutôt 110 € pour cette configuration" in analyzer.format_ad(1, item, 100)
    unseen = ad("ThinkPad T480 Celeron 4 Go", source="ebay")  # sans cote : le repère (165-225 €) descend aussi
    assert analyzer.make_realistic(raw(200), unseen)["valeur_typique"] == pytest.approx(126, abs=1)
    assert "repère 165-225 € en état de marche, plutôt 126 € pour cette configuration" in \
        analyzer.format_ad(1, unseen, 100)


def test_auction_and_unknown_price_are_never_rated_as_sure_deals():
    auction = ad(price=20, source="ebay", price_mode="enchere", title="Objet")
    good = analyzer.make_realistic(raw(200, marge_nette_estimee=80), auction)  # l'IA mise sur un prix final de 100 €
    late = analyzer.make_realistic(raw(200, marge_nette_estimee=-20), auction)  # … ou de 200 € : trop cher
    assert good["score_rentabilite"] == 8 and late["score_rentabilite"] == 4
    assert analyzer.make_realistic(raw(200, marge_nette_estimee=100), ad(price=None))["score_rentabilite"] == 6


def test_free_estimate_uses_the_same_rule():
    quote = Quote("thinkpad t480", 200, 8, "annonces")
    deal, nego, no = (free_estimate(ad(price=p, source="ebay"), quote) for p in (90, 140, 210))
    assert [x["score_rentabilite"] for x in (deal, nego, no)] == [8, 5, 2] and deal["achat_max"] == 120
    assert analyzer.reprice(no, 90)["score_rentabilite"] == 8  # le prix baisse : même note que si vu à 90 €
