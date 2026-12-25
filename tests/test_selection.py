"""Sélection : de bonnes annonces ne doivent plus être écartées à cause d'un mot sorti de son contexte."""

import pytest

from dealsniper.filters import buyer_ad, check, search_budget, sold_problem
from dealsniper.models import Ad
from dealsniper.utils.prices import has_foreign_currency
from dealsniper.utils.products import matches_all, query_alternatives
from dealsniper.utils.text import affirmed_keyword, normalize


def ad(title, price=90.0, desc="", source="leboncoin", **more):
    return Ad(title=title, url=f"https://www.{source}.fr/items/{abs(hash(title + desc))}", source=source,
              price=price, description=desc, **more)


DEFECTS = ["oxyde", "oxydation", "vole", "mot de passe bios", "bloque icloud", "tombe dans l'eau", "computrace",
           "ecran casse", "fissure", "impact", "carte mere hs", "sans carte mere"]


@pytest.mark.parametrize("text", [
    "Aucune trace d'oxydation, facture fournie", "PC non volé, facture à l'appui", "Pas de mot de passe BIOS",
    "iPhone non bloqué iCloud", "Jamais tombé dans l'eau", "Mot de passe BIOS supprimé", "Computrace désactivé",
    "pas de fissure ni d'impact", "l'écran n'est pas cassé", "aucune trace visible de choc ni d'oxydation",
    "Volé : non", "n'a jamais été volé", "iPhone n'est plus bloqué icloud", "aucun impact sur la dalle"])
def test_denied_defect_is_not_a_defect(text):
    assert affirmed_keyword(normalize(text), DEFECTS) is None


@pytest.mark.parametrize("text", [
    "Ne s'allume pas, oxydé", "ne s'allume pas oxydé", "bloqué iCloud", "Mot de passe BIOS inconnu",
    "Je n'ai pas le mot de passe BIOS", "vendu sans le mot de passe BIOS", "carte mère HS", "traces d'oxydation",
    "Sans chargeur, écran cassé", "pas de chargeur mais écran cassé", "plus de batterie écran cassé",
    "vendu sans carte mère", "ne marche plus, tombé dans l'eau", "aucun retour possible, fissure en haut"])
def test_real_defect_is_still_found(text):
    assert affirmed_keyword(normalize(text), DEFECTS)


def test_good_ads_are_kept(config):
    """Vraies tournures de vendeurs : toutes ces annonces étaient écartées."""
    for title, desc in [
        ("ThinkPad X230 très recherché", ""), ("Lenovo ThinkPad T480 acheté neuf en 2021", ""),
        ("MacBook Air achetée 1200 euros", ""), ("Vendu avec chargeur : ThinkPad T480", ""),
        ("ThinkPad T480", "Modèle plus disponible en magasin"), ("Dell Precision 5530", "Idéal CAD et 3D"),
        ("ThinkPad T480", "Aucune trace d'oxydation"), ("Écran PC Dell 24 pouces", "aucun impact ni fissure"),
        ("Écran PC Dell 24 pouces", "le verre trempé fissuré est offert, écran intact"),
    ]:
        assert check(ad(title, desc=desc), config) is None, (title, desc)


def test_bad_ads_are_still_rejected(config):
    for title, desc, start in [
        ("Recherche ThinkPad T480", "", "annonce d'acheteur"), ("Achète MacBook Air HS", "", "annonce d'acheteur"),
        ("ThinkPad T480 VENDU", "", "déjà vendue"), ("ThinkPad T480", "Ne s'allume pas, oxydé", "mot-clé exclu"),
        ("ThinkPad T480", "Mot de passe BIOS inconnu", "mot-clé exclu"), ("Meuble TV scandinave", "", "hors catégorie"),
        ("Support mural TV", "", "pièce ou accessoire seul"), ("Écran solaire SPF50", "", "hors catégorie"),
        ("Chaussures Adidas Predator", "", "hors catégorie"), ("Puma Nitro running", "", "hors catégorie"),
        ("Switch réseau 8 ports TP-Link", "", "hors catégorie"),
    ]:
        assert (check(ad(title, desc=desc), config) or "").startswith(start), (title, desc)
    assert check(ad("Acer Nitro 5 RTX 3060"), config) is None  # le même mot, avec son contexte
    assert check(ad("TV Samsung 43 pouces avec support mural"), config) is None


def test_buyers_are_recognised_by_their_verb():
    words = ["recherche", "recherché", "achete", "j'achete", "je cherche", "rachat", "cherche"]
    buyers = ["Recherché : ThinkPad T480", "Achète PS5 HS", "J’achète MacBook", "URGENT recherche ThinkPad",
              "Achete 2 MacBook HS"]
    sellers = ["MacBook acheté 1200€", "ThinkPad tres recherche", "Modèle recherché ThinkPad",
               "PC acheté il y a 2 ans", "T480 rare et recherché"]
    assert all(buyer_ad(t, words) for t in buyers) and not any(buyer_ad(t, words) for t in sellers)


def test_sold_words_need_to_be_about_this_ad(config):
    rules = config["filters"]
    sold = [("VENDU ThinkPad T480", ""), ("PS5 réservée", ""), ("ThinkPad", "n'est plus disponible"),
            ("ThinkPad", "L'article est réservé pour Paul")]
    on_sale = [("Vendu en l'état ThinkPad", ""), ("ThinkPad", "ce PC est réservé aux bricoleurs"),
               ("ThinkPad", "plus disponible en neuf"), ("PS5 vendue avec 2 jeux", "")]
    assert all(sold_problem(ad(t, desc=d), rules) for t, d in sold)
    assert not any(sold_problem(ad(t, desc=d), rules) for t, d in on_sale)


def test_currency_code_needs_an_amount():
    assert has_foreign_currency("Price 45 CAD") and has_foreign_currency("CHF 120") and has_foreign_currency("£45")
    assert not has_foreign_currency("station CAD 3D") and not has_foreign_currency("logiciel de CAD")


def test_price_of_a_dedicated_search_beats_the_category_budget(config):
    """La recherche « macbook air m1 ≤ 380 € » était inutile : la catégorie coupait à 180 €."""
    config["sites"]["ebay"]["searches"] += [{"query": "macbook air m1", "condition": "used", "max_price": 380},
                                            {"query": "thinkpad (t490,x390)", "max_price": 210}]
    assert check(ad("Apple MacBook Air M1 2020 256 Go", 320), config) is None
    assert check(ad("MacBook Air M1", 395), config) == "hors budget (395 € > 380 €)"
    assert check(ad("ThinkPad X390 i5", 200), config) is None
    assert check(ad("ThinkPad T470 i5", 200), config) == "hors budget (200 € > 180 €)"  # pas de recherche dédiée
    assert search_budget(ad("Canapé"), config) is None
    assert query_alternatives("thinkpad (t480,t490)") == [["thinkpad", "t480"], ["thinkpad", "t490"]]
    assert matches_all("Mac Book Air M1", ["macbook", "air", "m1"]) and not matches_all("MacBook Air M2", ["m1"])
