"""Messages Telegram / Discord : aucun ne se perd quand le service ou la connexion est en panne."""

import json
import logging
from datetime import timedelta

import pytest
import requests

from dealsniper import notifier
from dealsniper.config import data_dir
from dealsniper.db import Database, _stamp
from dealsniper.models import Ad
from dealsniper.notifier import Notifier, notify, resend, worth_an_alert

TOKEN = "123456:un-jeton-secret"


class Telegram:
    """Faux service : `state` = « ok », « down » (connexion coupée) ou un code HTTP."""

    def __init__(self):
        self.state, self.calls, self.received = "ok", 0, []

    def post(self, url, json=None, timeout=None):
        self.calls += 1
        if self.state == "down":  # comme `requests` : l'erreur cite l'adresse, donc le jeton
            raise requests.ConnectionError(f"HTTPSConnectionPool: Max retries exceeded with url: {url}")
        resp = requests.Response()
        resp.status_code = 200 if self.state == "ok" else int(self.state)
        resp._content = b'{"ok": false, "description": "Bad Request: chat not found"}'
        if resp.ok:
            self.received.append(json["text"])
        return resp


@pytest.fixture
def telegram(monkeypatch):
    service = Telegram()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(notifier.requests, "post", service.post)
    return service


def database():
    return Database(data_dir() / "dealsniper.db")


def waiting():
    with database() as db:
        return [payload["text"] for _, _, payload, _ in db.waiting_messages(notifier.OUTBOX_HOURS)]


def deal(i, score=9):
    return Ad(title=f"ThinkPad T480 n°{i}", url=f"https://www.vinted.fr/items/{i}", source="vinted", price=90,
              analysis={"type_affaire": "reparation", "score_rentabilite": score, "facilite_reparation": 9,
                        "facilite_vente": 8, "panne_probable": "SSD", "cout_piece_estime": 20,
                        "valeur_revente_estimee": 220, "marge_nette_estimee": 80})


def test_messages_wait_for_the_connection_then_leave_in_order(telegram, config):
    telegram.state = "down"
    sent = notify([deal(1), deal(2)], config)
    assert len(sent) == 2  # gardées : ni perdues, ni annoncées une seconde fois au passage suivant
    assert telegram.calls == notifier.MAX_ATTEMPTS  # un seul essai complet, puis les suivantes attendent sans insister
    kept = waiting()
    assert len(kept) == 4 and "T480 n°1" in kept[0] and "T480 n°2" in kept[2]  # alerte + lien complet, dans l'ordre

    assert resend() == 0 and len(waiting()) == 4  # toujours coupé : rien n'est perdu
    telegram.state = "ok"
    assert resend() == 4 and telegram.received == kept and waiting() == []
    assert resend() == 0


def test_late_messages_say_so_and_old_ones_are_dropped(telegram):
    with database() as db:
        for hours, text in ((30, "trop vieux"), (3, "en retard"), (0, "récent")):
            db.keep_message("telegram", {"text": text})
            db._sql("UPDATE outbox SET added_at = ? WHERE id = (SELECT MAX(id) FROM outbox)",
                    (_stamp(-timedelta(hours=hours)),))
    assert resend() == 2
    assert telegram.received[0].startswith("⏳ Messages en retard") and telegram.received[1:] == ["en retard", "récent"]


def test_token_is_never_logged(telegram, config, caplog):
    telegram.state = "down"
    with caplog.at_level(logging.DEBUG):
        notify([deal(1)], config)
        telegram.state = "400"
        notify([deal(2)], config)
    assert "connexion impossible" in caplog.text and TOKEN not in caplog.text


def test_refused_message_is_not_kept_and_the_reason_is_clear(telegram, config):
    telegram.state = "400"
    assert notify([deal(1)], config) == [] and waiting() == []  # identifiant faux : le renvoyer ne servirait à rien
    with database() as db:
        assert "écrivez un premier message au bot" in db.meta("notif:telegram")
    telegram.state = "ok"
    notify([deal(2)], config)
    with database() as db:
        assert db.meta("notif:telegram") == ""  # message arrivé : plus de problème affiché


@pytest.mark.parametrize("channel, code, text, expected", [
    ("Telegram", 401, "Unauthorized", "TELEGRAM_BOT_TOKEN"), ("Telegram", 404, "Not Found", "TELEGRAM_BOT_TOKEN"),
    ("Telegram", 403, "Forbidden: bot was blocked by the user", "bloqué"), ("Discord", 404, "", "DISCORD_WEBHOOK_URL"),
    ("Telegram", 400, "message is too long", "code 400")])
def test_refusals_are_explained(channel, code, text, expected):
    assert expected in notifier._refusal(channel, code, text)


def test_a_failed_trial_message_is_not_sent_later(telegram):
    telegram.state = "down"
    trial = Notifier(keep=False)
    assert not trial.send_ad(notifier.demo_ad()) and trial.problems == {"telegram": "connexion impossible"}
    assert waiting() == []


def test_removed_channel_empties_its_messages(telegram, monkeypatch):
    with database() as db:
        db.keep_message("discord", {"content": "webhook retiré depuis"})
    assert resend() == 0 and telegram.received == []
    with database() as db:
        assert db.waiting_messages(notifier.OUTBOX_HOURS) == []


def test_price_drop_alerts_only_for_ads_worth_it(config):
    drop = {"uid": "x", "title": "T480", "status": "analyzed", "score": 7, "hidden": False, "favorite": False}
    config["notifier"].update(watch_score=6, min_score=8)
    assert worth_an_alert(drop, config)
    assert not worth_an_alert({**drop, "score": 4}, config)            # toujours mauvaise, même moins chère
    assert worth_an_alert({**drop, "score": 4, "favorite": True}, config)
    assert not worth_an_alert({**drop, "hidden": True}, config)        # masquée : plus aucun message
    assert not worth_an_alert({**drop, "status": "rejected"}, config)
    config["notifier"]["watch_score"] = None                           # récap « à vérifier » coupé
    assert not worth_an_alert(drop, config) and worth_an_alert({**drop, "score": 8}, config)


def test_interface_shows_waiting_messages_and_the_reason(client, telegram, config):
    c, _ = client
    telegram.state = "down"
    notify([deal(1)], config)
    status = c.get("/api/status").get_json()
    assert status["waiting_messages"] == 2 and status["channel_problems"] == {"telegram": "connexion impossible"}
    trial = c.post("/api/test-notif").get_json()
    assert not trial["ok"] and trial["error"] == "Telegram : connexion impossible"
    assert TOKEN not in json.dumps([status, trial])

    telegram.state = "ok"
    assert c.post("/api/test-notif").get_json()["ok"]
    assert c.get("/api/status").get_json()["channel_problems"] == {}


def test_new_key_forgets_the_old_refusal(client, telegram, config, monkeypatch, tmp_path):
    c, _ = client
    monkeypatch.setattr("dealsniper.config.PROJECT_DIR", tmp_path)  # .env de test
    telegram.state = "401"
    notify([deal(1)], config)
    assert "TELEGRAM_BOT_TOKEN" in c.get("/api/status").get_json()["channel_problems"]["telegram"]
    assert c.post("/api/secrets", json={"TELEGRAM_BOT_TOKEN": "nouveau"}).get_json()["ok"]
    assert c.get("/api/status").get_json()["channel_problems"] == {}
