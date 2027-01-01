"""Notifications Telegram et Discord (console si aucun canal n'est configuré)."""

from __future__ import annotations

import html
import logging
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import requests

from .config import data_dir, env
from .db import Database
from .described import told_model
from .filters import desirable_brand
from .models import Ad
from .ranking import rank_ad

log = logging.getLogger(__name__)

TIMEOUT = 15
MESSAGE_LIMIT = 3500  # Telegram : 4096 caractères max par message
DISCORD_LIMIT = 1900  # Discord : 2000
MAX_ATTEMPTS = 3
LABELS = {"telegram": "Telegram", "discord": "Discord"}
OUTBOX_HOURS = 24     # message resté en attente plus longtemps : abandonné, l'annonce est sans doute partie
LATE = timedelta(hours=1)  # au-delà, un mot prévient que les messages ont du retard


def _pause(seconds: float) -> None:
    """Attente entre deux envois (point unique, remplacé par un no-op dans les tests)."""
    time.sleep(seconds)


def _eur(value: float | None) -> str:
    if value is None:
        return "?"
    return f"{value:.0f} €" if float(value).is_integer() else f"{value:.2f} €".replace(".", ",")


def _title(ad: Ad) -> str:
    """« PC portable Lenovo (ThinkPad T480) » : le modèle est ajouté quand seule la description le donne."""
    told = told_model(ad.title, ad.description)
    return f"{ad.title} ({told})" if told else ad.title


def _summary(ad: Ad, config: dict[str, Any] | None = None) -> dict[str, str]:
    """Les 5 informations d'une notification : titre, achat, revente (+ marge), panne, lien ; et, s'il y en a un, le
    point à contrôler avant d'acheter, le même que sur la carte (ranking.py)."""
    a = ad.analysis or {}
    buy = _eur(ad.price) + (f" + {_eur(ad.shipping)} port" if ad.shipping else "")
    fees = (a.get("cout_reel") or 0) - (ad.price or 0) - (ad.shipping or 0)
    if ad.price_mode == "enchere":
        buy += " (enchère en cours)"
    elif ad.price is not None and fees >= 1:  # Vinted, leboncoin livré : la marge annoncée en tient compte
        buy += f" (≈ {a['cout_reel']:.0f} € frais et port compris)"
    margin = a.get("marge_nette_estimee")
    margin_txt = f"{'+' if (margin or 0) >= 0 else ''}{_eur(margin)}" if margin is not None else "?"
    fault = a.get("panne_probable") or "?"
    ease = a.get("facilite_reparation")
    demand = a.get("facilite_vente")
    return {
        "title": f"⭐ {_title(ad)}" if desirable_brand(ad) else _title(ad),  # marque recherchée
        "buy": buy,
        "resale": f"{_eur(a.get('valeur_revente_estimee'))} (marge {margin_txt})"
                  + (f" · vente {demand}/10" if demand else ""),
        "fault": "aucune (revente en l'état)" if fault.lower() == "aucune"
        else f"{fault} (facilité {ease}/10)" if ease else fault,
        "check": (rank_ad(ad, config)["check"] or "") if a else "",
        "url": ad.url,
    }


def format_telegram(ad: Ad, config: dict[str, Any] | None = None) -> str:
    s, e = _summary(ad, config), html.escape
    check = f"⚠️ À contrôler : {e(s['check'])}\n" if s["check"] else ""
    return (
        f"<b>{e(s['title'])}</b>\n"
        f"💶 Achat : {e(s['buy'])}\n"
        f"📈 Revente : {e(s['resale'])}\n"
        f"🔧 Panne : {e(s['fault'])}\n"
        f"{check}"
        f'🔗 <a href="{e(s["url"], quote=True)}">Voir l\'annonce</a>'
    )


def format_discord(ad: Ad, config: dict[str, Any] | None = None) -> dict[str, Any]:
    s = _summary(ad, config)
    check = f"\n⚠️ À contrôler : {s['check']}" if s["check"] else ""
    embed: dict[str, Any] = {
        "title": s["title"][:256],
        "url": s["url"],
        "color": 0x16A34A,
        "description": f"💶 Achat : {s['buy']}\n📈 Revente : {s['resale']}\n🔧 Panne : {s['fault']}{check}"[:2000],
    }
    if ad.image:
        embed["thumbnail"] = {"url": ad.image}
    return embed


def format_console(ad: Ad) -> str:
    s = _summary(ad)
    return f"\n{s['title']}\n   Achat {s['buy']} · Revente {s['resale']} · Panne {s['fault']}\n   {s['url']}"


def _digest_line(ad: Ad, html_mode: bool, config: dict[str, Any] | None = None) -> str:
    s = _summary(ad, config)
    told = f"   Achat {s['buy']} · Revente {s['resale']} · {s['fault']}" + (f" · ⚠️ {s['check']}" if s["check"] else "")
    if html_mode:
        return (f'• <a href="{html.escape(s["url"], quote=True)}">{html.escape(s["title"][:70])}</a>\n'
                f"{html.escape(told)}")
    return f"• [{s['title'][:70]}]({s['url']})\n{told}"


def _chunks(header: str, lines: list[str], limit: int = MESSAGE_LIMIT) -> list[str]:
    """Découpe un récapitulatif en messages de taille acceptable."""
    messages, current = [], header
    for line in lines:
        if len(current) + len(line) + 2 > limit:
            messages.append(current)
            current = header + " (suite)"
        current += "\n\n" + line
    messages.append(current)
    return messages


@dataclass(frozen=True)
class Delivery:
    """Résultat d'un envoi ; vrai si le message est arrivé."""

    ok: bool
    reason: str = ""     # pourquoi il n'est pas arrivé
    later: bool = False  # service injoignable ou surchargé : le renvoyer plus tard a un sens

    def __bool__(self) -> bool:
        return self.ok


def _refusal(channel: str, code: int, text: str) -> str:
    """Refus définitif, dit clairement : c'est presque toujours une clé mal copiée ou un bot jamais contacté."""
    told = text.lower()
    if channel == "Discord" and code in (401, 403, 404):
        return "webhook introuvable ou supprimé : recopiez DISCORD_WEBHOOK_URL"
    if code in (401, 404):
        return "jeton du bot refusé : recopiez TELEGRAM_BOT_TOKEN (donné par @BotFather)"
    if "chat not found" in told or "chat_id" in told:
        return "conversation introuvable : écrivez un premier message au bot, puis vérifiez TELEGRAM_CHAT_ID"
    if code == 403:
        return "le bot est bloqué : débloquez-le dans Telegram et envoyez-lui un message"
    return f"message refusé (code {code})"


def _post(url: str, payload: dict[str, Any], channel: str) -> Delivery:
    """Envoie un message, avec quelques nouveaux essais. L'adresse contient le jeton du bot : ni elle ni le texte des
    erreurs réseau (qui la cite) ne doivent s'afficher."""
    reason = ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            resp = requests.post(url, json=payload, timeout=TIMEOUT)
        except requests.RequestException as exc:
            reason = "pas de réponse" if isinstance(exc, requests.Timeout) else "connexion impossible"
            log.warning("%s : %s, tentative %d/%d", channel, reason, attempt, MAX_ATTEMPTS)
            _pause(2 * attempt)
            continue
        if resp.ok:
            return Delivery(True)
        if resp.status_code == 429:
            reason = "trop de messages d'un coup"
            try:
                body = resp.json()
                wait = float(body.get("retry_after") or body.get("parameters", {}).get("retry_after") or 2)
            except ValueError:
                wait = 2.0
            _pause(min(wait, 30))
            continue
        if resp.status_code >= 500:
            reason = f"service en panne (code {resp.status_code})"
            _pause(2 * attempt)
            continue
        log.error("%s : échec HTTP %s — %s", channel, resp.status_code, resp.text[:200])
        return Delivery(False, _refusal(channel, resp.status_code, resp.text))
    return Delivery(False, reason, later=True)


class Notifier:
    """`keep` : un message qui ne peut pas partir (service ou connexion en panne) est gardé en base et renvoyé plus tard
    par `resend` ; les suivants du même canal aussi, sans attendre à chaque fois."""

    def __init__(self, config: dict[str, Any] | None = None, keep: bool = True) -> None:
        self.config = config
        self.keep = keep
        self.down: set[str] = set()         # canaux injoignables pendant cette série d'envois
        self.problems: dict[str, str] = {}  # canal → pourquoi le dernier message n'est pas arrivé
        self.tg_token = env("TELEGRAM_BOT_TOKEN")
        self.tg_chat = env("TELEGRAM_CHAT_ID")
        self.discord_url = env("DISCORD_WEBHOOK_URL")

    @property
    def channels(self) -> list[str]:
        out = []
        if self.tg_token and self.tg_chat:
            out.append("telegram")
        if self.discord_url:
            out.append("discord")
        return out

    def send(self, channel: str, payload: dict[str, Any]) -> bool:
        """Envoie un message sur un canal. Vrai s'il est arrivé, ou gardé pour plus tard ; faux s'il est perdu."""
        if channel not in self.down:
            delivery = self._deliver(channel, payload)
            with Database(data_dir() / "dealsniper.db") as db:  # montré dans Réglages → État de l'installation
                db.set_meta(f"notif:{channel}", "" if delivery else delivery.reason)
            if delivery:
                self.problems.pop(channel, None)
                return True
            self.problems[channel] = delivery.reason
            if not delivery.later:
                return False
            self.down.add(channel)
        if self.keep:
            with Database(data_dir() / "dealsniper.db") as db:
                db.keep_message(channel, payload)
        return self.keep

    def _deliver(self, channel: str, payload: dict[str, Any]) -> Delivery:
        if channel == "telegram":
            return _post(f"https://api.telegram.org/bot{self.tg_token}/sendMessage",
                         {**payload, "chat_id": self.tg_chat}, LABELS[channel])
        return _post(self.discord_url or "", payload, LABELS[channel])

    def _telegram(self, text_html: str) -> bool:
        return self.send("telegram", {"text": text_html, "parse_mode": "HTML"})

    def _discord(self, content: str | None = None, embeds: list[dict] | None = None) -> bool:
        payload: dict[str, Any] = {"username": "Deal Sniper"}
        if content:
            payload["content"] = content[:2000]
        if embeds:
            payload["embeds"] = embeds
        return self.send("discord", payload)

    def send_ad(self, ad: Ad) -> bool:
        """True si au moins un canal a accepté le message."""
        if not self.channels:
            print(format_console(ad))
            return True
        ok = False
        if "telegram" in self.channels and self._telegram(format_telegram(ad, self.config)):
            ok = True
            _pause(0.5)
            self._telegram_links([ad])  # lien complet à part : facile à transférer
        if "discord" in self.channels:
            ok |= self._discord(embeds=[format_discord(ad, self.config)])
        return ok

    def _telegram_links(self, ads: list[Ad]) -> None:
        """Second message Telegram : titre + lien COMPLET de chaque annonce, prêt à transférer à quelqu'un
        (Telegram en affiche l'aperçu ; dans le premier message, le lien est caché derrière le titre)."""
        lines = [html.escape(f"{_title(ad)}\n{ad.url}") for ad in ads]
        if len(lines) == 1:
            self._telegram(lines[0])
            return
        for message in _chunks("<b>Liens</b>", lines):
            self._telegram(message)
            _pause(0.5)

    def send_lines(self, header: str, html_lines: list[str], text_lines: list[str]) -> bool:
        """Récapitulatif : un en-tête et des lignes (HTML pour Telegram, Markdown pour Discord / console),
        découpé en autant de messages que nécessaire."""
        if not self.channels:
            print("\n".join([header, *text_lines]))
            return True
        ok = False
        if "telegram" in self.channels:
            for message in _chunks(f"<b>{html.escape(header)}</b>", html_lines):
                ok |= self._telegram(message)
                _pause(0.5)  # Telegram : ~1 message/seconde par conversation
        if "discord" in self.channels:
            for message in _chunks(f"**{header}**", text_lines, DISCORD_LIMIT):
                ok |= self._discord(content=message)
        return ok

    def send_digest(self, header: str, ads: list[Ad]) -> bool:
        """Un ou quelques messages regroupant plusieurs annonces (au lieu d'un message par annonce),
        puis, sur Telegram, les liens complets dans un message à part."""
        ok = self.send_lines(header, [_digest_line(a, True, self.config) for a in ads],
                             [_digest_line(a, False, self.config) for a in ads])
        if ok and "telegram" in self.channels:
            self._telegram_links(ads)
        return ok

    def send_text(self, text: str) -> bool:
        if not self.channels:
            print(text)
            return True
        ok = False
        if "telegram" in self.channels:
            ok |= self._telegram(html.escape(text))
        if "discord" in self.channels:
            ok |= self._discord(content=text)
        return ok


def _rank(ads: list[Ad], config: dict[str, Any] | None = None) -> list[Ad]:
    """Meilleures affaires d'abord, dans le même ordre que l'interface (ranking.py)."""
    def key(ad: Ad) -> tuple[float, int, float]:
        rank = rank_ad(ad, config)
        return -rank["order"], -ad.score, -(rank["margin"] or 0)

    return sorted(ads, key=key)


_resending = threading.Lock()  # l'interface et un passage peuvent y penser en même temps


def resend() -> int:
    """Renvoie, dans l'ordre, les messages qui n'avaient pas pu partir ; renvoie le nombre arrivé cette fois."""
    if not _resending.acquire(blocking=False):
        return 0
    try:
        with Database(data_dir() / "dealsniper.db") as db:
            waiting = db.waiting_messages(OUTBOX_HOURS)
            notifier, warned, arrived = Notifier(keep=False), set(), 0
            for number, channel, payload, added_at in waiting:
                if channel in notifier.channels:
                    since = datetime.fromisoformat(added_at)
                    if channel not in warned and datetime.now(UTC) - since > LATE:
                        late = f"⏳ Messages en retard : envoi impossible depuis {since.astimezone():%H:%M}."
                        notifier.send(channel, {"text": late} if channel == "telegram" else {"content": late})
                    warned.add(channel)
                    arrived += channel not in notifier.down and notifier.send(channel, payload)
                    if channel in notifier.down:
                        continue  # toujours injoignable : le message reste en attente
                    _pause(0.5)
                db.drop_message(number)  # arrivé, refusé pour de bon, ou canal retiré des réglages
        if arrived:
            log.info("%d message(s) en attente enfin envoyé(s)", arrived)
        return arrived
    finally:
        _resending.release()


def enabled(config: dict[str, Any]) -> bool:
    """Interrupteur général des notifications (Réglages → Notifications), coupé aussi pendant une recherche
    ponctuelle : les résultats sont à l'écran, inutile de les recevoir en plus sur Telegram."""
    return bool(config.get("notifier", {}).get("enabled", True))


def notify(ads: list[Ad], config: dict[str, Any]) -> list[Ad]:
    """Bonnes affaires (≥ min_score) : un message chacune. Annonces « à vérifier »
    (≥ watch_score) : un seul récapitulatif. Renvoie les bonnes affaires envoyées."""
    cfg = config["notifier"]
    if not enabled(config):
        return []  # notifications coupées (Réglages) ou recherche ponctuelle
    min_score = int(cfg["min_score"])
    watch_score = cfg.get("watch_score")
    deal_types = set(cfg.get("deal_types") or ("reparation", "revente_directe"))
    min_margin, min_ease, min_sale = cfg.get("min_margin"), cfg.get("min_ease"), cfg.get("min_sale")

    def wanted(ad: Ad) -> bool:
        if getattr(ad, "watched", False):
            return True  # veille : toujours notifiée, quelle que soit la note
        if not ad.analysis or ad.deal_type not in deal_types:
            return False
        margin = ad.analysis.get("marge_nette_estimee")
        if min_margin is not None and (margin is None or margin < float(min_margin)):
            return False
        ease = ad.analysis.get("facilite_reparation")  # ne concerne que les objets à réparer
        if min_ease is not None and ad.deal_type == "reparation" and (ease or 0) < int(min_ease):
            return False
        return min_sale is None or (ad.analysis.get("facilite_vente") or 0) >= int(min_sale)

    instant_score = int(cfg.get("instant_min_score") or min_score)
    instant_margin = cfg.get("instant_min_margin")

    def is_pepite(ad: Ad) -> bool:
        """Pépite = message immédiat. Le reste part dans un récap groupé, pour éviter le spam."""
        if getattr(ad, "watched", False):
            return True
        if ad.score < instant_score:
            return False
        margin = (ad.analysis or {}).get("marge_nette_estimee")
        return instant_margin is None or (margin is not None and margin >= float(instant_margin))

    analyzed = [a for a in ads if wanted(a)]
    good = _rank([a for a in analyzed if a.score >= min_score or getattr(a, "watched", False)], config)
    watch = _rank([a for a in analyzed if watch_score is not None and int(watch_score) <= a.score < min_score], config)
    pepites = [a for a in good if is_pepite(a)]
    grouped = [a for a in good if not is_pepite(a)]  # bonnes affaires, mais regroupées
    notifier = Notifier(config)

    if watch:
        header = f"À vérifier ({len(watch)} annonce(s) notée(s) {watch_score}-{min_score - 1}/10)"
        notifier.send_digest(header, watch)
    sent: list[Ad] = []
    if grouped and notifier.send_digest(f"💡 Bonnes affaires ({len(grouped)} annonce(s) ≥ {min_score}/10)", grouped):
        sent += grouped  # marquées notifiées (envoyées dans le récap)
    for ad in pepites:  # pépites et veilles : un message chacune
        try:
            if notifier.send_ad(ad):
                sent.append(ad)
            _pause(0.5)  # Telegram : ~1 message/seconde par conversation
        except Exception as exc:
            log.error("Notification impossible pour « %s » : %s", ad.title[:50], exc)
    log.info("Notifications : %d immédiate(s), %d en récap, %d « à vérifier »", len(pepites), len(grouped), len(watch))
    return sent


def worth_an_alert(ad: dict[str, Any], config: dict[str, Any]) -> bool:
    """Baisse de prix ou fin d'enchère à signaler : annonce en favori, ou au moins « à vérifier » (à son nouveau prix).
    Jamais une annonce masquée, ni une annonce qui reste mauvaise une fois moins chère."""
    if ad["status"] != "analyzed" or ad.get("hidden"):
        return False
    cfg = config["notifier"]
    return bool(ad.get("favorite")) or (ad["score"] or 0) >= int(cfg.get("watch_score") or cfg["min_score"])


def remind_auctions(config: dict[str, Any]) -> None:
    """Prévient peu avant la fin d'une enchère intéressante, une seule fois. Appelé toutes les 5 minutes."""
    minutes = float(config["notifier"].get("auction_reminder_minutes") or 0)
    if not minutes:
        return
    with Database(data_dir() / "dealsniper.db") as db:
        for ad in db.ending_soon(minutes + 5):
            if worth_an_alert(ad, config):
                end = datetime.fromisoformat(str(ad["ends_at"]).replace("Z", "+00:00")).astimezone()
                Notifier().send_text(f"⏰ Enchère bientôt finie ({end:%H:%M}) — {ad['title']}\n"
                                     f"Enchère actuelle : {_eur(ad['price'])}\n{ad['url']}")
                db.mark_reminded(ad["uid"])


def notify_price_drops(drops: list[dict[str, Any]]) -> None:
    """Prévient que des annonces déjà repérées ont baissé de prix (signal d'achat fort)."""
    lines = []
    for d in sorted(drops, key=lambda x: x["pct"], reverse=True):
        drop = _eur(d["from"] - d["to"])
        gain = d.get("margin")
        margin = f" · marge ≈ {'+' if gain >= 0 else ''}{_eur(gain)}" if gain is not None else ""
        lines.append(f"• {d['title'][:70]} : {_eur(d['from'])} → {_eur(d['to'])} (−{drop}, −{d['pct']} %){margin}"
                     f"\n   {d['url']}")
    Notifier().send_lines(f"⬇ Baisses de prix ({len(drops)})", [html.escape(x) for x in lines], lines)


def demo_ad() -> Ad:
    """Fausse annonce utilisée par `test-notif`."""
    return Ad(
        title="[TEST] Lenovo ThinkPad T480 i5 16 Go — sans SSD",
        url="https://example.com/annonce-de-test",
        source="test", price=85.0, shipping=6.5, category="PC portables pros", location="Lyon 69003",
        analysis={
            "type_affaire": "reparation", "score_rentabilite": 8, "facilite_reparation": 9, "facilite_vente": 8,
            "panne_probable": "SSD manquant", "cout_piece_estime": 25, "valeur_revente_estimee": 220,
            "marge_nette_estimee": 82,
        },
    )
