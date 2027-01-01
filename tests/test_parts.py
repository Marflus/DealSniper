"""Mémoire, disque et pièces de rechange (parts.py) : lecture de l'annonce et vrais prix."""

import pytest

from dealsniper import analyzer
from dealsniper.market import Quote, free_estimate
from dealsniper.models import Ad
from dealsniper.parts import configured, part_prices, repair_cost, salvage, spec_bonus, specs, stated_fault
from dealsniper.ranking import promise, rank_ad


def ad(title, price=60.0, description="", **extra):
    return Ad(title=title, url=f"https://www.leboncoin.fr/ad/informatique/{abs(hash(title))}.htm", source="leboncoin",
              price=price, description=description, **extra)


@pytest.mark.parametrize("text, ram, disk, kind", [
    ("ThinkPad T480 i5-8350U 16Go RAM 512Go SSD", 16, 512, "ssd"), ("Lenovo T480 i5 8250U 8/256", 8, 256, "ssd"),
    ("EliteBook 840 G5 256 Go SSD 8 Go RAM", 8, 256, "ssd"), ("T14s 16 Go Ram, 512 SSD", 16, 512, "ssd"),
    ("EliteBook 840 G6 16Go SSD512 Go", 16, 512, "ssd"), ("ThinkCentre M720q 2x8Go DDR4 NVMe 256Go", 16, 256, "ssd"),
    ("P330 tiny 32Go (2x16) 512 nvme", 32, 512, "ssd"), ("Surface Go 4Go 64Go", 4, 64, "ssd"),
    ("T480 32 Go SSD 512 Go", 32, 512, "ssd"), ("Chromebook 64 Go SSD 4 Go", 4, 64, "ssd"),
    ("M73 SSD 120 Go + HDD 1 To 8 Go", 8, 120, "ssd"), ("M73 i3 8 Go disque dur 500 Go", 8, 500, "hdd"),
    ("OptiPlex 3020 4 Go 500 Go", 4, 500, ""),                      # SSD ou disque dur ? pas dit
    ("OptiPlex 7060 16 Go extensible 64 Go", 16, None, ""),         # la limite de la carte mère n'est pas la mémoire
    ("EliteDesk 800 G4 mini 8Go (max 64Go) ssd256", 8, 256, "ssd"),
    ("T480 8 Go DDR4 + carte SD 32 Go", 8, None, ""), ("Precision 5530 Quadro P1000 4 Go, 16 Go RAM", 16, None, ""),
    ("Precision T5810 Xeon 128 Go RAM SSD 512", 128, 512, "ssd"), ("Latitude 5490 16 Go 512", 16, 512, "ssd"),
    ("ThinkPad X1 Carbon Gen 4 256 Go", None, 256, "ssd"), ("Surface Pro 4 - 128 Go", None, 128, "ssd"),
    ("T480 4G LTE 8 Go", 8, None, ""), ("MacBook Pro 16 512 Go", None, 512, "ssd"),  # 16 pouces
    ("PC gamer GTX 1060 16 Go RAM", 16, None, ""), ("PC Gamer RTX 3060 32 Go SSD 1 To", 32, 1000, "ssd"),
    ("PC gamer RTX 3060 12 Go", None, None, ""), ("Asus TUF RTX 3050 4 Go 16 Go 512 Go", 16, 512, "ssd"),
    ("PC gamer RTX 4060 Ti 16 Go, 32 Go RAM", 32, None, ""), ("PC RX 6800 XT 16 Go 32 Go", 32, None, ""),
    ("Acer Nitro 5 GTX 1650 8 Go 512 Go SSD", 8, 512, "ssd"),  # la mémoire de la carte graphique n'est pas celle du PC
    ("T470 sans RAM ni SSD", None, None, ""),
])
def test_configuration_is_read_in_the_ad(text, ram, disk, kind):
    found = specs(text)
    assert (found.ram, found.disk, found.kind) == (ram, disk, kind)


def test_the_configuration_moves_the_price_both_ways():
    t480, m720q = ("thinkpad t480", 200), ("thinkcentre m720q", 150)
    assert spec_bonus("ThinkPad T480 i5 8 Go 256 Go SSD", *t480) == 0  # la configuration courante
    assert spec_bonus("ThinkPad T480 i5 8 Go 128 Go SSD", *t480) == -0.05
    assert configured("ThinkPad T480 i5 32 Go 512 Go SSD", "", 200) == pytest.approx(305, abs=2)  # + 90 €, + 15 €
    assert configured("ThinkPad T480 i7 32 Go 1 To SSD", "", 200) == pytest.approx(356, abs=2)
    assert configured("Lot de 2 ThinkPad T480 32 Go", "", 400) == pytest.approx(580, abs=2)  # + 90 € chacun
    assert spec_bonus("M720q Celeron 4 Go", *m720q) == pytest.approx(-0.48)
    assert spec_bonus("M720q i5, bien plus rapide qu'un i3", *m720q) == 0  # le processeur cité en premier
    ddr3, ddr4 = (spec_bonus(f"OptiPlex {number} 16 Go", f"optiplex {number}", 100) for number in (9020, 7060))
    assert (ddr3, ddr4) == (0.12, 0.25)  # la mémoire DDR3 vaut deux fois moins
    # Mac, téléphones : la mémoire ne se démonte pas, l'écart suit le prix de l'appareil
    assert spec_bonus("MacBook Air M1 2020 8/256", "macbook air m1", 400) == 0
    assert spec_bonus("MacBook Air M1 16/512", "macbook air m1", 400) == 0.25
    assert spec_bonus("MacBook Air M4 16 Go", "macbook air m4", 900) == 0  # à partir du M4, 16 Go de base
    assert spec_bonus("MacBook Pro 14 M1 Pro 16 Go 512 Go", "macbook pro m1 pro", 900) == 0
    assert spec_bonus("MacBook Pro 14 M1 Pro 32 Go 1 To", "macbook pro m1 pro", 900) == 0.25
    assert spec_bonus("MacBook Pro 15 2018 i7 16 Go 256 Go", "macbook pro 2018 15", 350) == 0  # i7 et 16 Go d'office
    assert spec_bonus("MacBook Pro 13 2018 i7 16 Go 256 Go", "macbook pro 2018", 260) == 0.25
    assert spec_bonus("iPhone 13 256 Go", "iphone 13", 200) == 0.08
    assert spec_bonus("PS5 neuve sous blister", "ps5", 430) == 0.15
    assert spec_bonus("MacBook Air M1, n'est plus sous garantie", "macbook air m1", 400) == 0


@pytest.mark.parametrize("text, fault", [
    ("ThinkPad T480 écran cassé", "écran"), ("T480 sans SSD ni RAM", "disque, mémoire"),
    ("Dyson V8 batterie ne tient plus", "batterie"), ("Latitude 5490, manque le disque dur", "disque"),
    ("PS5 port HDMI cassé", "port HDMI"), ("PS5 lecteur disque HS", "lecteur"), ("Écran OK, batterie HS", "batterie"),
    ("Dyson V8 aucun problème de batterie", ""), ("Écran cassé remplacé, tout fonctionne", ""),
    ("Écran sans rayure, clavier français", ""), ("PC portable écran noir", ""), ("iPhone vitre arrière cassée", ""),
])
def test_the_ad_says_which_part_is_broken(text, fault):
    assert stated_fault(text) == fault


def test_repair_cost_stays_within_real_prices():
    assert repair_cost(20, "ThinkPad T480", "écran cassé") == 50      # l'IA sous-estimait la dalle
    assert repair_cost(60, "ThinkPad T480", "écran cassé") == 60      # plausible : inchangé
    assert repair_cost(150, "iPhone 13", "écran fissuré") == 100
    assert repair_cost(35, "ThinkPad T480", "SSD et chargeur manquants") == 40  # 25 + 15 € au moins
    assert repair_cost(90, "PS5", "carte mère ou port HDMI") == 90    # panne plus lourde que la pièce citée
    assert repair_cost(0, "Vélo Btwin", "pneu crevé") == 5            # jamais gratuit
    assert repair_cost(40, "Enceinte inconnue", "batterie") == 40     # prix inconnu : celui de l'IA
    assert repair_cost(200, "Lot de 3 ThinkPad T480", "batteries HS") == 200  # trois batteries
    assert part_prices("OptiPlex 9020", "RAM")["mémoire"] < part_prices("OptiPlex 7060", "RAM")["mémoire"]  # DDR3


def test_ai_estimate_is_corrected_when_rated_and_later():
    raw = {"type_affaire": "reparation", "score_rentabilite": 8, "facilite_reparation": 8, "facilite_vente": 8,
           "panne_probable": "SSD absent", "cout_piece_estime": 0, "valeur_revente_estimee": 200,
           "marge_nette_estimee": 90}
    item = ad("ThinkPad T480 sans SSD", market={"model": "thinkpad t480", "median": 200, "count": 30})
    clean = analyzer.make_realistic(raw, item)
    assert clean["cout_piece_estime"] == 25 and clean["achat_max"] == 95
    assert clean["marge_nette_estimee"] == pytest.approx(180 - 60 - 25 - 18)
    # Notée avant que les prix montent : même correction à l'affichage, sans nouvel appel à l'IA
    item.analysis = {**clean, "cout_piece_estime": 10, "marge_nette_estimee": clean["marge_nette_estimee"] + 15}
    again = analyzer.revalue(item.analysis, item.to_dict())
    assert (again["cout_piece_estime"], again["marge_nette_estimee"]) == (25, clean["marge_nette_estimee"])
    assert analyzer.revalue(again, item.to_dict()) is again


def test_the_ai_is_told_todays_prices():
    line = analyzer.format_ad(1, ad("ThinkPad T480 écran cassé"), 100)
    assert "pièces : écran 50-120 €" in line
    assert "pièces" not in analyzer.format_ad(1, ad("ThinkPad T480 parfait état"), 100)
    assert "barrette DDR4 8 Go 35 €" in analyzer.SYSTEM_PROMPT and "{" not in analyzer.SYSTEM_PROMPT


def test_free_mode_counts_the_part_and_the_configuration():
    quote = Quote("thinkpad t480", 200, 30, "annonces")
    works, big = (free_estimate(ad(f"ThinkPad T480 {spec}"), quote) for spec in ("8 Go 256 Go", "32 Go SSD 512 Go"))
    assert works["achat_max"] == 120 and big["valeur_typique"] == pytest.approx(305, abs=2)
    broken = free_estimate(ad("ThinkPad T480 écran cassé"), quote)
    assert (broken["panne_probable"], broken["cout_piece_estime"], broken["achat_max"]) == ("écran", 50, 70)
    unknown = free_estimate(ad("ThinkPad T480 HS"), quote)
    assert (unknown["panne_probable"], unknown["cout_piece_estime"]) == ("", 30)  # 15 % de la valeur, en moyenne


def test_memory_of_a_dead_pc_is_worth_something():
    assert salvage("ThinkPad T480 HS 32 Go 1 To SSD", "") == {"mémoire": 135, "disque": 85}
    assert salvage("ThinkPad T480 32 Go, SSD 1 To mort", "", "SSD mort") == {"mémoire": 135}  # sans la pièce en panne
    assert salvage("ThinkPad X1 Carbon Gen 6 16 Go", "") == salvage("MacBook Air M1 16/512", "") == {}  # soudée
    assert salvage("OptiPlex 3020 HS 500 Go", "") == {}  # sans doute un disque dur
    market = {"model": "thinkpad t480", "median": 200, "count": 30}
    raw = {"type_affaire": "reparation", "score_rentabilite": 7, "facilite_reparation": 3, "facilite_vente": 7,
           "panne_probable": "inconnue", "cout_piece_estime": 40, "valeur_revente_estimee": 180,
           "marge_nette_estimee": 40}
    plain, rich = (ad(f"ThinkPad T480 ne s'allume plus {spec}", market=market) for spec in ("8 Go", "32 Go SSD 1 To"))
    for item in (plain, rich):
        item.analysis = analyzer.make_realistic(raw, item)
    ranks = [rank_ad(item) for item in (plain, rich)]
    assert ranks[1]["expected"] > ranks[0]["expected"] + 30
    assert "mémoire, disque : environ 220 € à revendre à part" in ranks[1]["plus"]
    assert promise(rich) < promise(plain)  # … et lue en premier par l'IA
