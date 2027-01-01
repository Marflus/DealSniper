"""Coup d'œil de l'IA à la photo des meilleures annonces, avant les alertes (photos.py, analyzer.look_at_photos)."""

import asyncio
import html
import json
from types import SimpleNamespace as NS

import anthropic
import httpx
import pytest

from dealsniper import analyzer, engine
from dealsniper.analyzer import AnalysisResult, look_at_photos, make_realistic, reprice, revalue
from dealsniper.config import data_dir
from dealsniper.db import Database
from dealsniper.http import AccessDenied
from dealsniper.models import Ad
from dealsniper.notifier import _digest_line, format_telegram
from dealsniper.photos import BAD_STATE, OTHER_OBJECT, photo_block
from dealsniper.ranking import rank_ad
from dealsniper.sites.base import Site

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100
FINE = {"objet": "conforme", "etat": "bon", "allume": True, "constat": "PC ouvert et allumé", "alertes": []}


def rated(price=90, title="Lenovo ThinkPad T480 i5 16 Go", n=1, image="https://img/1.jpg", **changes):
    """Annonce déjà notée 9/10 par l'IA d'après son texte : T480 à 90 €, revendu 200 €."""
    ad = Ad(title=title, url=f"https://www.leboncoin.fr/ad/ordinateurs/{n}", source="leboncoin", price=price,
            image=image, description="En très bon état, fonctionne parfaitement, vendu avec son chargeur.")
    answer = {"type_affaire": "revente_directe", "score_rentabilite": 9, "facilite_reparation": 10,
              "facilite_vente": 8, "panne_probable": "aucune", "cout_piece_estime": 0, "valeur_revente_estimee": 200,
              "marge_nette_estimee": 90, **changes}
    ad.analysis = make_realistic(answer, ad)
    return ad


@pytest.fixture
def looks(monkeypatch, config):
    """`looks(réponses)` prépare l'IA ; `look(annonces)` lui montre les photos. Renvoie (look, demandes envoyées)."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    config["analyzer"]["model"] = "claude-haiku-5-5"

    def prepare(*answers):
        sent, left = [], list(answers)

        def create(**params):
            sent.append(params)
            answer = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(answer, Exception):
                raise answer
            text = answer if isinstance(answer, str) else json.dumps(answer)
            return NS(content=[NS(type="text", text=text)], stop_reason="end_turn",
                      usage=NS(input_tokens=2_000, output_tokens=100))

        monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: NS(messages=NS(create=create)))

        def look(*ads, **options):
            return look_at_photos(list(ads), config, **{"fetch": lambda url: JPEG, **options})

        return look, sent

    return prepare


def refused(cls, status, message):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message, response=httpx.Response(status, request=request), body=None)


def test_photo_goes_with_the_text_and_a_sound_one_changes_nothing(looks):
    look, sent = looks(FINE)
    ad = rated()
    before = dict(ad.analysis)
    assert look(ad) == pytest.approx((2_000 * 0.10 + 100 * 0.50) / 1e6)  # un quart de millième de dollar
    image, text = sent[0]["messages"][0]["content"]
    assert image["type"] == "image" and "ThinkPad T480" in text["text"] and "vendu avec son chargeur" in text["text"]
    assert sent[0]["output_config"]["format"]["schema"]["required"][0] == "objet"
    assert sent[0]["thinking"] == {"type": "disabled"}
    assert ad.analysis == {**before, "photo": FINE}
    rank = rank_ad(ad)
    assert rank["verdict"] == "acheter" and "allumé sur la photo" in rank["plus"]


@pytest.mark.parametrize("seen, reason", [
    ({"objet": "autre", "etat": "inconnu", "constat": "Boîte vide"}, OTHER_OBJECT),
    ({"etat": "mauvais", "constat": "Écran fissuré"}, BAD_STATE),
])
def test_photo_that_contradicts_the_ad_makes_it_to_check(looks, seen, reason):
    """Ni alerte « à acheter », ni disparition : au mieux « à vérifier », avec la raison, et le prix estimé inchangé."""
    look, _ = looks({**FINE, "allume": False, **seen})
    ad, sure = rated(), rated()
    look(ad)
    assert rank_ad(sure)["verdict"] == "acheter" and sure.score == 9
    rank = rank_ad(ad)
    assert (rank["verdict"], rank["check"], ad.score) == ("verifier", reason, 6)
    assert rank["limit"] == rank_ad(sure)["limit"] and rank["margin"] == rank_ad(sure)["margin"]
    alert, line = html.unescape(format_telegram(ad)), html.unescape(_digest_line(ad, True))
    assert f"⚠️ À contrôler : {reason}" in alert and line.endswith(f"⚠️ {reason}")
    # La note reste plafonnée quand le prix ou les repères changent ensuite.
    item = ad.to_dict()
    cheaper = reprice(revalue(item["analysis"], item), 60)
    assert cheaper["score_rentabilite"] == 6 and cheaper["photo"] == ad.analysis["photo"]


def test_damage_already_told_is_not_a_surprise(looks):
    """Objet vendu en panne : un mauvais état sur la photo est normal. Un autre défaut visible, lui, est signalé."""
    broken = {"type_affaire": "reparation", "panne_probable": "écran fissuré", "cout_piece_estime": 45,
              "facilite_reparation": 6}
    look, sent = looks({**FINE, "etat": "mauvais"}, {**FINE, "etat": "mauvais", "alertes": ["Touches manquantes"]})
    expected, other = rated(70, **broken), rated(70, n=2, **broken)
    look(expected)
    look(other)
    assert "Panne annoncée : écran fissuré" in sent[0]["messages"][0]["content"][1]["text"]
    assert rank_ad(expected)["verdict"] == "acheter" and expected.score == 9
    assert (rank_ad(other)["verdict"], rank_ad(other)["check"]) == ("verifier", "touches manquantes (photo)")
    assert other.score == 9  # le défaut est dit dans l'alerte, qui part quand même


def test_catalogue_picture_is_only_a_reason(looks):
    look, _ = looks({**FINE, "objet": "catalogue", "allume": True})
    ad = rated()
    look(ad)
    rank = rank_ad(ad)
    assert rank["verdict"] == "acheter" and "photo de catalogue" in rank["minus"]
    assert "allumé sur la photo" not in rank["plus"]  # l'image du fabricant ne prouve rien


def test_visible_state_makes_up_for_a_bare_description(looks):
    look, _ = looks(FINE)
    ad = rated()
    ad.description = "Marque : Lenovo"
    assert "peu d'informations sur l'état" in rank_ad(ad)["minus"]
    look(ad)
    assert "peu d'informations sur l'état" not in rank_ad(ad)["minus"]


def test_no_photo_no_answer_no_harm(looks, monkeypatch):
    """Photo absente ou illisible, réponse illisible, API en panne : la note d'après le texte reste telle quelle."""
    look, sent = looks(FINE)
    for options in ({"fetch": lambda url: b"<html>"}, {"fetch": lambda url: 1 / 0}, {"should_stop": lambda: True},
                    {"budget_left_usd": 0.0}):
        ad = rated()
        before = dict(ad.analysis)
        assert look(ad, **options) == 0 and ad.analysis == before
    assert look(rated(image=None)) == 0 and not sent
    timeout = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    look, sent = looks("pas du json", refused(anthropic.BadRequestError, 400, "Could not process image"), timeout, FINE)
    ads = [rated(n=n) for n in range(4)]
    assert look(*ads) > 0  # une seule des quatre a pu être regardée
    assert sum("photo" in ad.analysis for ad in ads) == 1 and all(ad.score == 9 for ad in ads)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert look(rated()) == 0 and len(sent) == 4


def test_refused_key_or_spent_budget_stops_the_photos(looks):
    look, sent = looks(refused(anthropic.AuthenticationError, 401, "invalid x-api-key"))
    assert look(*[rated(n=n) for n in range(9)]) == 0 and len(sent) <= 4  # le premier groupe, pas les suivants
    look, sent = looks(FINE)
    look(*[rated(n=n) for n in range(9)], budget_left_usd=0.0001)
    assert len(sent) == 4


# --- dans un passage -------------------------------------------------------------
class Shop(Site):
    name = "fake"

    def __init__(self, config, ads, problem):
        super().__init__({}, config)
        self.ads, self.trouble = ads, problem

    async def list_recent(self, http):
        self.problem = self.trouble
        return self.ads


@pytest.fixture
def run_pass(monkeypatch, config):
    """Un passage avec l'IA : (titres dont la photo est regardée, titre alerté → alerte partie après ce regard ?)."""
    looked, alerts = [], {}

    def look(best, cfg, budget, should_stop):
        looked.extend(ad.title for ad in best)
        for ad in best:
            ad.analysis["photo"] = FINE
        return 0.002

    monkeypatch.setattr(engine.analyzer, "analyze", lambda ads, *a: AnalysisResult(analyzed=ads))
    monkeypatch.setattr(engine.analyzer, "look_at_photos", look)
    monkeypatch.setattr(engine.notifier, "notify",
                        lambda ads, cfg: alerts.update({ad.title: "photo" in ad.analysis for ad in ads}) or ads)

    async def go(max_photos, ads, problem):
        cfg = {**config, "analyzer": {**config["analyzer"], "max_photos": max_photos}}
        with Database(data_dir() / "photos.db") as db:
            await engine.Engine(cfg, db, http=None).process(Shop(cfg, ads, problem))
            return looked, alerts, await db.cost_today()

    return lambda max_photos, ads, problem=None: asyncio.run(go(max_photos, ads, problem))


def test_best_ads_are_looked_at_before_the_alerts(run_pass):
    """Les mieux classées d'abord, dans la limite de `max_photos` ; rien pour celles « à passer » ou sans photo."""
    prices = {"ThinkPad T480 correct": 115, "ThinkPad T480 donné": 60, "ThinkPad T480 bon prix": 90,
              "ThinkPad trop cher": 170}
    ads = [rated(price, title, n=n) for n, (title, price) in enumerate(prices.items())]
    ads.append(rated(50, "ThinkPad T480 sans photo", n=9, image=None))
    looked, alerts, cost = run_pass(2, ads)
    assert looked == ["ThinkPad T480 donné", "ThinkPad T480 bon prix"] and cost == 0.002
    assert alerts == {title: title in looked for title in [*prices, "ThinkPad T480 sans photo"]}
    looked.clear()
    assert sorted(run_pass(10, [rated(price, title, n=20 + price) for title, price in prices.items()])[0]) == sorted(
        title for title in prices if "trop cher" not in title)


def test_photos_are_optional_and_never_asked_from_a_site_that_refuses(run_pass):
    looked, alerts, cost = run_pass(0, [rated(n=1)])
    assert not looked and len(alerts) == 1 and not cost
    looked, alerts, _ = run_pass(10, [rated(title="ThinkPad T480 listé avant le refus", n=2)], AccessDenied("HTTP 403"))
    assert not looked and len(alerts) == 2


def test_photo_block_only_sends_real_pictures():
    assert photo_block("https://img/1.jpg", fetch=lambda url: JPEG)["source"]["media_type"] == "image/jpeg"
    webp = b"RIFF0000WEBP" + b"0" * 50
    assert photo_block("https://img/1.webp", fetch=lambda url: webp)["source"]["media_type"] == "image/webp"
    assert photo_block("data:image/png;base64,AAAA", fetch=lambda url: JPEG) is None


def test_cut_answer_splits_the_batch_instead_of_losing_it(monkeypatch, config):
    """Réponse coupée par `max_tokens` : son JSON est incomplet. Le lot est coupé en deux, pas compté en échec."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    line = {"type_affaire": "revente_directe", "score_rentabilite": 8, "valeur_revente_estimee": 200}

    def create(**params):
        count = params["messages"][0]["content"].count("ThinkPad")
        text, cut = json.dumps({"annonces": [{"id": i, **line} for i in range(1, count + 1)]}), count > 2
        return NS(content=[NS(type="text", text=text[:150] if cut else text)],
                  usage=NS(input_tokens=1, output_tokens=1), stop_reason="max_tokens" if cut else "end_turn")

    an = analyzer.Analyzer(config)
    an.client = NS(messages=NS(create=create))
    ads = [Ad(title=f"ThinkPad {i}", url=f"https://e.x/{i}", source="t", price=50) for i in range(4)]
    result = an.analyze(ads)
    assert len(result.analyzed) == 4 and not result.failed
