"""Goûts appris des favoris, achats et masquées (tastes.py)."""

import asyncio

from dealsniper.db import Database
from dealsniper.models import Ad
from dealsniper.tastes import LIMIT, Tastes, family

DIRECT, REPAIR = "revente_directe", "reparation"


def learn(*choices):
    return Tastes.learn([(title, category, kind, 1.0, kept) for title, category, kind, kept in choices])


def test_family_of_a_device():
    assert family("Lenovo ThinkPad T480 i5") == "thinkpad" and family("Steam Deck 256 Go") == "steam deck"
    assert family("Vase en verre") == ""


def test_choices_are_compared_to_the_usual_rate():
    """Vous masquez presque tout : une masquée de plus n'apprend rien, une gardée dit beaucoup."""
    tastes = learn(*[("iPhone 12", "Téléphones", DIRECT, False)] * 30, *[("TV LG", "TV", DIRECT, False)] * 30,
                   *[("ThinkPad T480", "PC", DIRECT, True)] * 4, *[("ThinkPad T490", "PC", DIRECT, False)] * 4)
    pc, why = tastes.points("ThinkPad X390", "PC", DIRECT)
    tv, _ = tastes.points("TV Samsung", "TV", DIRECT)
    new, silent = tastes.points("Vélo", "Sport", DIRECT)
    assert pc > 4 and why == "vous gardez souvent : thinkpad"
    assert tv < 0 and abs(new) < 1 and silent == ""


def test_a_few_choices_have_little_effect_and_the_effect_is_limited():
    one = learn(("ThinkPad T480", "PC", DIRECT, True)).points("ThinkPad T490", "PC", DIRECT)
    assert 0 < one[0] < 2.5 and one[1] == ""
    many = learn(*[("ThinkPad T480", "PC", DIRECT, True)] * 80, *[("TV LG", "TV", DIRECT, False)] * 80)
    assert many.points("ThinkPad T490", "PC", DIRECT)[0] == LIMIT and many.points("TV", "TV", DIRECT)[0] == -LIMIT
    assert Tastes().points("ThinkPad T490", "PC", DIRECT) == (0.0, "")


def test_repair_or_ready_to_sell_is_learned_too():
    tastes = learn(*[("Objet", "Divers", REPAIR, True)] * 12, *[("Objet", "Divers", DIRECT, False)] * 12)
    broken, why = tastes.points("Autre", "Divers", REPAIR)
    assert broken > 0 > tastes.points("Autre", "Divers", DIRECT)[0]
    assert why == "vous gardez souvent : les appareils à réparer"


def test_expensive_ads_you_hide_teach_nothing(tmp_path):
    def ad(n, score):
        return Ad(title="iPhone 12", url=f"https://www.vinted.fr/items/{n}-x", source="vinted", price=100,
                  category="Téléphones", analysis={"score_rentabilite": score, "type_affaire": DIRECT})

    with Database(tmp_path / "t.db") as db:
        dear, fair = ad(1, 3), ad(2, 8)
        asyncio.run(db.remember_many([(a, "analyzed", False, None, None) for a in (dear, fair)]))
        db.mark(dear.uid, hidden=True)
        assert db.tastes().counts == {}
        db.mark(fair.uid, hidden=True)
        assert db.tastes().counts[("gamme", "iphone")] == [0, 1]
        db.add_purchase({"title": "ThinkPad T480", "category": "PC", "buy_price": 80})
        assert db.tastes().counts[("gamme", "thinkpad")] == [2, 0]
