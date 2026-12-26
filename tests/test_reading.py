"""Ce que l'annonce dit d'elle-même : verrouillée, service, échange, panne avouée (filters.py, market.stated_flaw)."""

import pytest

from dealsniper.filters import catch_in_text, check, locked, service_ad
from dealsniper.market import stated_flaw
from dealsniper.models import Ad
from dealsniper.utils.text import normalize

LOCKED = """MacBook Air bloqué iCloud
iPhone 12 bloqué par compte iCloud
iPad verrouillé (iCloud)
iPhone 11 compte iCloud bloqué
ThinkPad T480 bloqué bios
ThinkPad T480 BIOS toujours verrouillé
Dell Latitude 7490 verrouillé par mot de passe BIOS
Samsung S21 compte Google bloqué
Pixel 6 verrouillé FRP
Il est bloqué avec le compte google de l'ancien propriétaire"""
FREE = """iPhone 12 débloqué tout opérateur
iPhone 12 pas bloqué iCloud ni opérateur
iCloud débloqué
Compte Google déverrouillé
Il n'est plus bloqué par le compte Google
ThinkPad T480 BIOS déverrouillé
ThinkPad T480 qui reste bloqué sur le BIOS car plus de disque
Dell 7490 mot de passe BIOS supprimé
Google Pixel 6 en très bon état, débloqué
Clé d'activation Windows fournie
Touche verrouillage majuscule HS"""


@pytest.mark.parametrize("text", LOCKED.splitlines())
def test_locked_devices_are_recognized_whatever_the_wording(text):
    assert locked(normalize(text))


@pytest.mark.parametrize("text", FREE.splitlines())
def test_unlocked_devices_are_kept(text):
    assert not locked(normalize(text)) and catch_in_text("Vends", text) is None


def test_locked_devices_are_rejected_only_if_your_excluded_words_say_so(config):
    ad = Ad(title="ThinkPad T480 bloqué bios", url="https://www.ebay.fr/itm/1", source="ebay", price=60)
    config["filters"]["global_exclude_keywords"] = ["bloque icloud"]
    assert check(ad, config) == "appareil verrouillé (compte ou BIOS)"
    config["filters"]["global_exclude_keywords"] = ["oxydation"]  # vous savez les déverrouiller : gardé, mais signalé
    assert check(ad, config) is None
    assert catch_in_text(ad.title, "") == "appareil peut-être verrouillé"


@pytest.mark.parametrize("text, lost", [
    ("Je n'ai plus le mot de passe", True), ("vendu sans le code", True), ("mot de passe iCloud oublié", True),
    ("J'ai oublié le mot de passe", True), ("Mot de passe Windows oublié, à réinitialiser", False),
    ("Aucun mot de passe", False), ("Livré sans mot de passe, prêt à l'emploi", False), ("Code postal 69003", False)])
def test_a_lost_code_is_worth_a_question(text, lost):
    assert (catch_in_text("iPad Air 4", text) == "appareil peut-être verrouillé") is lost


def test_swaps_are_flagged_but_open_sales_are_not():
    assert catch_in_text("Échange ThinkPad T480 contre PS4", "") == "échange demandé"
    assert catch_in_text("ThinkPad T480 échange uniquement", "") == "échange demandé"
    assert catch_in_text("ThinkPad T480 vente ou échange possible", "") is None
    assert catch_in_text("Échange possible ThinkPad T480", "") is None


@pytest.mark.parametrize("title, service", [
    ("Réparation iPhone toutes marques", True), ("Réparation PS5 port HDMI", True), ("Dépannage informatique", True),
    ("Location PS5 week-end", True), ("PS5 à louer", True), ("Je répare vos consoles", True),
    ("Réparation à prévoir ThinkPad T480", False), ("Réparation ou pièces MacBook Air M1", False),
    ("Réparation batterie à prévoir Dyson V10", False), ("ThinkPad T480 retour de location", False),
    ("PS5 pour réparation", False), ("Station de réparation", False)])
def test_services_are_not_objects_for_sale(title, service):
    assert service_ad(title) is service


@pytest.mark.parametrize("text, flaw", [
    ("Ne s'allume plus", "panne citée dans l'annonce"), ("Écran cassé mais tactile ok", "panne citée dans l'annonce"),
    ("Vendu sans SSD ni RAM", "annoncé incomplet"), ("Non testé", "non testé, vendu en l'état"),
    ("Vends car problème de place", None), ("Très bon état, aucune panne, rien de cassé", None),
    ("Magasin de réparation, pièces détachées disponibles", None), ("Je l'ai changé pour un Mac", None)])
def test_flaws_admitted_in_the_description(text, flaw):
    assert stated_flaw("ThinkPad T480", text) == flaw


def test_flaws_admitted_in_the_title():
    assert stated_flaw("PS5 problème HDMI") == "panne citée dans l'annonce"
    assert stated_flaw("Dyson V10 sans batterie") == "annoncé incomplet"
    assert stated_flaw("Visseuse Makita sans batterie") is None  # l'état normal d'un outil vendu nu
