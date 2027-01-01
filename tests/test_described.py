"""Modèle lu dans la description quand le titre est vague (described.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from dealsniper.analyzer import format_ad
from dealsniper.catalog import known_model, search_targets
from dealsniper.described import model_of, told_model
from dealsniper.filters import check, search_budget, wanted_search
from dealsniper.market import fingerprint
from dealsniper.models import Ad
from dealsniper.notifier import format_telegram
from dealsniper.parts import part_prices
from dealsniper.reference import reference_price

ADS = [tuple(part.strip() for part in line.split("||"))
       for line in (Path(__file__).parent / "titres" / "descriptions.txt").read_text(encoding="utf-8").splitlines()
       if "||" in line and not line.startswith("#")]


def test_model_of_every_sample_ad():
    """« titre || description || modèle attendu » (« - » : aucun)."""
    read = {(title, text): model_of(title, text) or "-" for title, text, _ in ADS}
    assert len(ADS) > 380
    assert {ad: read[ad] for ad in read} == {(title, text): wanted for title, text, wanted in ADS}


# (titre, version vendue ou seulement citée, sa clé)
VERSIONS = (("PS5", "PS5 Pro", "ps5 pro"), ("iPhone 13", "iPhone 13 Pro", "iphone 13 pro"),
            ("MacBook Air 2020", "MacBook Air M1", "macbook air m1"), ("Aspirateur Dyson", "Dyson V11", "dyson v11"),
            ("PC portable Lenovo", "ThinkPad T480", "thinkpad t480"), ("Console", "Steam Deck OLED", "steam deck oled"))


@pytest.mark.parametrize("phrase", [
    "Vends {} en bon état, facture.", "Bonjour, je vends mon {}, très peu servi", "Il s'agit d'un {} qui marche bien.",
    "{} en parfait état. Remise en main propre.", "Marque : X | Modèle : {} | État : Bon état", "Modèle {} complet",
    "En vente : {}, idéal pour les étudiants, avec son chargeur.", "J'ai changé de téléphone. Je vends donc mon {}.",
])
def test_the_item_sold_is_read(phrase):
    for title, version, model in VERSIONS:
        assert model_of(title, phrase.format(version)) == model, (title, version)


@pytest.mark.parametrize("phrase", [
    "Je le vends car j'ai acheté un {}", "Je passe sur {}", "Remplacé par un {}", "Je me suis offert un {} à Noël",
    "Cause nouveau {}", "Je possède déjà un {}", "Mon fils veut un {}", "Mon employeur m'a fourni un {}",
    "Plus rapide qu'un {}", "Aussi performant que le {}", "Digne d'un {}", "Moins cher qu'un {}", "Genre {}",
    "Ce n'est pas un {}", "Attention, pas le {}", "Rien à voir avec un {}", "Sorti après le {}", "Différent du {}",
    "Compatible : {}", "Housse pour {}", "Écran de {}", "Chargeur {} inclus", "Testé avec un {}", "Provient d'un {}",
    "Échange possible contre un {}", "{} en échange", "Je cherche : {}", "Reprise de votre {} possible",
    "Je vends aussi un {}", "Également en vente : {}", "Mes autres annonces : {}", "Lot possible avec {}",
    "Mots clés : {}", "Très bon état #{}", "Prix du {} neuf : 900 euros",
])
def test_another_device_is_not_the_item_sold(phrase):
    for title, version, _ in VERSIONS:
        assert model_of(title, phrase.format(version)) == known_model(title), (title, version)


# (titre, détail qui lui manque, clé complète)
DETAILS = (("MacBook Air", "le", "M3", "macbook air m3"), ("MacBook Air", "le", "modèle 2017", "macbook air 2017"),
           ("AirPods Pro", "la", "2e génération", "airpods pro 2"), ("PS5", "la", "version digitale", "ps5 digital"),
           ("iPhone SE", "la", "troisième génération", "iphone se 2022"),
           ("Steam Deck", "la", "version OLED", "steam deck oled"), ("Apple Watch", "la", "série 9", "apple watch 9"),
           ("ThinkPad T14", "la", "Gen 4", "thinkpad t14 gen 4"))


@pytest.mark.parametrize("phrase", [
    "C'est {le} {d}", "{title} {d} en très bon état", "En bon état, {d}, avec sa boîte", "Modèle : {d}",
    "{title} ({d})", "Idéal pour les étudiants, {d}, très rapide", "vends {title} tres bon etat achete 900 euros, {d}",
])
def test_the_missing_detail_is_read(phrase):
    for title, le, detail, model in DETAILS:
        assert model_of(title, phrase.format(title=title, le=le, d=detail)) == model, (title, detail)


@pytest.mark.parametrize("phrase", [
    "Je le vends car j'ai pris {le} {d}", "J'ai eu {le} {d} à Noël", "Remplacé par {le} {d}", "Mon fils a {le} {d}",
    "Ce n'est pas {le} {d}", "Échange possible contre {le} {d}", "En attendant {le} {d}", "Moins rapide que {le} {d}",
    "J'ai pris un modèle plus récent, {d}", "Vendu suite à l'achat d'un neuf, {d}", "Je passe à plus puissant, {d}",
    "Je l'ai remplacé par un plus récent, {d}", "Je vends aussi un autre modèle, {d}",
])
def test_the_detail_of_another_device_is_ignored(phrase):
    for title, le, detail, _ in DETAILS:
        for end in ("", ", 8 Go, très rapide"):
            assert model_of(title, phrase.format(le=le, d=detail) + end) == known_model(title), (title, detail)


def test_a_precise_title_has_the_last_word():
    assert model_of("ThinkPad T480", "ThinkPad T490 i5 16 Go") == "thinkpad t480"
    assert model_of("MacBook Air M1", "MacBook Pro M3") == "macbook air m1"
    assert model_of("iPhone 13 Pro", "iPhone 13 128 Go") == "iphone 13 pro"


def test_accessories_are_not_completed():
    """« Coque iPhone » reste une coque, même si sa description dit « iPhone 13 Pro »."""
    assert model_of("Coque iPhone", "Pour iPhone 13 Pro, neuve") == known_model("Coque iPhone")
    assert model_of("Chargeur PC portable Lenovo", "ThinkPad T480") is None


def test_only_the_beginning_of_the_description_is_read():
    assert model_of("PC portable Lenovo", "Très bon état. " * 50 + "ThinkPad T480") is None
    assert model_of("PC portable Lenovo") is None


# --- partout où le modèle compte ----------------------------------------------------
def _ad(title, description, price=150.0, **extra):
    return Ad(title=title, description=description, url="https://www.vinted.fr/items/1", source="vinted", price=price,
              **extra)


def test_told_model_is_written_for_people():
    assert told_model("PC portable Lenovo", "ThinkPad T480 i5") == "ThinkPad T480"
    assert told_model("Steam Deck", "version OLED, 1 To") == "Steam Deck OLED 1 To"
    assert told_model("Mini PC Lenovo", "ThinkCentre M920q, i5") == "ThinkCentre M920q"
    assert told_model("Téléphone Google", "Pixel 7a 128 Go") == "Google Pixel 7a"
    assert told_model("ThinkPad T480", "ThinkPad T480 i5") == "" == told_model("Canapé", "ThinkPad T480")


def test_reference_price_and_parts_follow_the_description():
    intel, m1 = reference_price("MacBook Air 2020"), reference_price("MacBook Air 2020", None, "Puce M1, 8 Go")
    assert intel and m1 == reference_price("MacBook Air M1") and m1[0] > intel[1]
    parts = part_prices("iPhone", "écran cassé", "Vends iPhone 13 128 Go")
    assert parts == part_prices("iPhone 13", "écran cassé") and "écran" in parts


def test_searches_target_the_described_model(config):
    config.update(sites={}, searches=[{"query": "thinkpad t480", "max_price": 130},
                                      {"query": "macbook air m1", "max_price": 380}])
    assert wanted_search("PC portable Lenovo", config) is None
    ad = _ad("PC portable Lenovo", "ThinkPad T480 i5 8 Go")
    assert wanted_search(ad.title, config, ad.model)["query"] == "thinkpad t480" and search_budget(ad, config) == 130
    # Sortie en 2020 avec deux puces : les deux recherches la visent.
    assert search_targets("macbook air 2020", "MacBook Air 2020", "macbook air m1")
    assert search_targets("macbook air m1", "MacBook Air 2020", "macbook air m1")


def test_one_off_search_uses_the_described_model(config):
    """Recherche « macbook air m1 » : « MacBook Air 2020 » à puce M1 était écartée, « autre modèle »."""
    config["filters"].update(query_models=["macbook air m1"], query_groups=[["macbook", "air", "m1"]],
                             ignore_category_budget=True, max_price=500)
    assert check(_ad("MacBook Air 2020", "Puce M1, 8 Go, 256 Go", 330), config) is None
    assert "autre modèle" in check(_ad("MacBook Air 2020", "Intel i3, 8 Go. Pas de puce M1", 330), config)
    config["filters"].update(query_models=["thinkpad t480"], query_groups=[["thinkpad", "t480"]])
    assert check(_ad("PC portable Lenovo", "ThinkPad T470, même batterie que le T480", 90), config) \
        == "hors sujet (autre modèle : thinkpad t470)"


def test_the_ai_and_the_alerts_are_told_the_model(config):
    ad = _ad("PC portable Lenovo", "Très bon état. " * 12 + "Il s'agit d'un ThinkPad T480, i5.", 90, category="PC")
    line = format_ad(1, ad, 60, config)
    assert "#1 [PC] PC portable Lenovo | " in line and "modèle : ThinkPad T480" in line and "repère" in line
    assert format_telegram(ad, config).startswith("<b>PC portable Lenovo (ThinkPad T480)</b>\n")
    assert "modèle :" not in format_ad(1, _ad("ThinkPad T480", "i5, 8 Go"), 60, config)


def test_duplicates_are_recognised_by_title_only():
    """Leboncoin donne la description dans sa liste, Vinted non : la même annonce doit garder la même empreinte."""
    told, bare = _ad("PC portable Lenovo", "ThinkPad T480"), _ad("PC portable Lenovo", "")
    assert fingerprint(told, ["lenovo"]) == fingerprint(bare, ["lenovo"])
