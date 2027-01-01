"""Moteur commun à tous les sites.

Par passage : liste → nouvelles annonces → filtre → fiche détaillée → filtre → Claude → notification.
`run_once` fait un passage par site ; `watch` boucle en continu, chaque site à son rythme.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import signal
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import islice
from typing import Any

import httpx

from . import analyzer, awake, backup, filters, notifier, ranking
from . import progress as progress_module
from . import watch as watchlist_match
from .config import data_dir, load_config
from .costs import cost_of, net_margin, target_profit
from .db import Database
from .http import AccessDenied, PoliteClient
from .market import Market, Quote, category_brands, fingerprint, free_estimate
from .models import Ad
from .progress import LiveLogHandler, Progress
from .purchases import calibrated_config
from .runlock import run_lock
from .sites import Site, load_sites, switched_off
from .sites import skipped as skipped_sites
from .sites.base import SiteProblem
from .utils.products import search_name

SITE_LABELS = {"ebay": "eBay", "leboncoin": "Leboncoin", "vinted": "Vinted", "facebook": "Facebook"}

log = logging.getLogger(__name__)

MAX_AI_ATTEMPTS = 3  # échecs d'analyse propres à une annonce avant de l'abandonner (évite de repayer sans fin)

# Annulation demandée depuis l'interface (bouton « Annuler ») : le passage s'arrête proprement au
# prochain point de contrôle (entre deux recherches, entre deux annonces, entre deux lots d'analyse IA).
CANCEL = threading.Event()


def missing_browser_hint(exc: Exception) -> str | None:
    """Navigateur de Playwright / Patchright pas encore téléchargé : la commande à lancer, sinon None."""
    text = str(exc).lower()
    if not any(sign in text for sign in ("executable doesn't exist", "playwright install", "patchright install")):
        return None
    tool = "patchright" if "patchright" in text else "playwright"
    python = ".venv\\Scripts\\python" if sys.platform == "win32" else ".venv/bin/python"
    return f"navigateur manquant : lancez « {python} -m {tool} install chromium »"


def plain_reason(exc: Exception) -> str | None:
    """Panne connue, dite simplement (à l'écran, sans pile d'appels) ; None si elle est inattendue."""
    if isinstance(exc, SiteProblem):
        return str(exc)
    if isinstance(exc, httpx.TransportError):
        return "pas de réponse du site : vérifiez la connexion"
    text = str(exc).lower()
    if "existing browser session" in text or "profile appears to be in use" in text:
        return "la fenêtre de navigateur de ce site est restée ouverte : fermez-la"
    return missing_browser_hint(exc)


def full_pass(config: dict[str, Any]) -> bool:
    """Passage complet (toutes les recherches), et non une recherche ponctuelle ou enregistrée."""
    return not config["filters"].get("query_groups")


def _total(searches: list[tuple[str, int]]) -> int:
    return sum(found for _, found in searches)


class RunCancelled(Exception):
    """Levée par le suivi des recherches quand un arrêt est demandé : interrompt `list_recent` entre deux
    recherches, quel que soit le site (chaque connecteur appelle `report` après chaque recherche)."""


# Annonces listées pendant le dernier passage (compte rendu de la recherche ponctuelle).
RUN_UIDS: set[str] = set()


class Engine:
    def __init__(self, config: dict[str, Any], db: Database, http: PoliteClient, progress: Progress | None = None,
                 market: Market | None = None):
        self.config = config
        self.market = market
        self.brands = market.brands if market else category_brands(config)
        self.criteria = filters.criteria_id(config)
        self.progress = progress or Progress()
        self.db = db
        self.http = http
        self.network = config["network"]
        self.stopping = asyncio.Event()
        self._ai_lock = asyncio.Lock()  # une seule analyse / série de notifications à la fois

    async def sleep(self, seconds: float) -> None:
        """Pause interrompue proprement par un arrêt (Ctrl+C, systemd)."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.stopping.wait(), timeout=max(0.0, seconds))

    async def market_problem(self, ad: Ad) -> str | None:
        """Renseigne la cote de l'annonce ; raison de rejet si la marge est impossible même sans réparation."""
        if not self.market:
            return None
        quote = await self.market.quote(ad)
        ad.market = quote.as_dict() if quote else None
        if not quote:
            return None
        cost = cost_of(ad, self.config)
        # Cote tronquée (la vraie valeur est plus haute) ou annonces seulement semblables : pas une preuve.
        if ad.price_mode == "enchere" or cost is None or quote.truncated or quote.high:
            return None
        analyzer_cfg = self.config["analyzer"]
        value = quote.value_of(ad)
        best = net_margin(value * float(analyzer_cfg["resale_haircut"]), cost.total)
        if best < min(float(analyzer_cfg["market_min_margin"]), target_profit(value)):
            here = "" if abs(value - quote.median) < 1 else f", {value:.0f} € dans cette configuration"
            return f"marge impossible selon la cote ({quote.median:.0f} € sur {quote.count} annonces{here})"
        return None

    async def budget_left(self) -> float | None:
        """Dollars encore disponibles aujourd'hui pour l'IA (None = pas de plafond)."""
        cap = self.config["analyzer"]["max_daily_cost_usd"]
        return None if cap is None else max(0.0, float(cap) - await self.db.cost_today())

    async def process(self, site: Site) -> dict[str, int]:
        """Un passage complet pour un site. Renvoie des compteurs pour les logs."""
        show = self.progress.update
        show(site.label, "recherche…")
        planned = len(site.cfg.get("searches") or [])
        searches: list[tuple[str, int]] = []  # (recherche, annonces trouvées), dans l'ordre

        def on_search(query: str, found: int) -> None:
            searches.append((query, found))
            self.progress.log_search(site.label, query, found)
            step = f" ({len(searches)}/{planned})" if planned else ""
            show(site.label, f'Recherche "{query}"{step} — {found} annonces · {_total(searches)} au total')
            if self.stopping.is_set():
                raise RunCancelled  # arrêt demandé : on n'attend pas la fin des recherches de ce site

        site.on_progress = on_search
        site.start()
        try:
            listed = await site.list_recent(self.http)
        except RunCancelled:
            listed = []
        if self.stopping.is_set():  # annulé pendant la recherche : rien n'est enregistré
            return {"listées": max(len(listed), _total(searches)), "nouvelles": 0, "retenues": 0,
                    "analysées": 0, "notifiées": 0}
        await self._note_searches(site, listed, searches)
        uids = [ad.uid for ad in listed]
        RUN_UIDS.update(uids)
        unseen = await self.db.unseen(uids)
        if self.config.get("recheck_rejected"):
            # Recherche ponctuelle : critères différents → les annonces déjà écartées sont réévaluées
            # (les annonces déjà notées par l'IA ne sont pas repayées : elles figurent dans le compte rendu).
            again = await self.db.rejected_among(uids)
        else:  # écartées avec d'autres critères, prix baissé ou titre changé : nouvel examen, gratuit
            again = await self.db.rejected_to_recheck(listed, self.criteria)
        new_uids = unseen | again
        # Annonces déjà vues mais enregistrées sans photo : on complète avec celle de la liste (aucune requête).
        await self.db.fill_images({ad.uid: ad.image for ad in listed if ad.image and ad.uid not in new_uids})
        new_ads = list({ad.uid: ad for ad in listed if ad.uid in new_uids}.values())
        await self._price_drops([ad for ad in listed if ad.uid not in unseen])
        await self._still_for_sale([ad for ad in listed if ad.uid not in new_uids])
        await self._recall([ad for ad in listed if ad.uid not in unseen])
        if self.market:
            await self.market.observe(listed)  # cote : chaque prix vu enrichit la référence (gratuit)
        if self.config["analyzer"].get("enabled", True) and await self.budget_left() == 0:
            # Budget IA du jour épuisé : les nouvelles annonces restent « non vues » et seront
            # analysées demain ; inutile de lire leurs fiches maintenant.
            show(site.label, f"{len(listed)} annonces · budget IA du jour atteint")
            return {"listées": len(listed), "nouvelles": len(new_ads), "retenues": 0, "analysées": 0, "notifiées": 0}

        prints: dict[str, str | None] = {}  # empreintes anti-doublons (même annonce sur plusieurs sites)
        candidates = await self._select(site, listed, new_ads, prints)
        stats = {"listées": len(listed), "nouvelles": len(new_ads), "retenues": len(candidates),
                 "analysées": 0, "notifiées": 0}
        if not candidates or self.stopping.is_set():  # annulé : les retenues seront revues au prochain passage
            return stats

        if not self.config["analyzer"].get("enabled", True):
            return await self._process_without_ai(site, candidates, prints, stats)

        show(site.label, f"{len(listed)} annonces · analyse IA de {len(candidates)}…")
        async with self._ai_lock:
            budget = await self.budget_left()
            result = await asyncio.to_thread(analyzer.analyze, candidates, self.config, budget,
                                             self.stopping.is_set)
            await self.db.add_cost(result.cost_usd)
            self.progress.add_cost(site.label, result.cost_usd)
        dropped = []
        if self._details_after_scoring(site) and result.analyzed and not (self.stopping.is_set() or site.problem):
            dropped = await self._read_best_details(site, result, prints)
        if not (self.stopping.is_set() or site.problem):  # un site qui vient de refuser l'accès est laissé tranquille
            await self._look_at_photos(site, result.analyzed)
        sent = await self._notify(result.analyzed)
        await self.db.remember_many([*[(ad, "analyzed", ad.uid in sent, None, prints.get(ad.uid))
                                       for ad in result.analyzed], *dropped], self.criteria)
        await self._count_failures(result.failed, prints)
        stats.update(analysées=len(result.analyzed), notifiées=len(sent))
        return stats

    async def _note_searches(self, site: Site, listed: list[Ad], searches: list[tuple[str, int]]) -> None:
        """Chaque annonce retient la recherche qui l'a trouvée : l'onglet Recherches montre ce que chacune rapporte.
        Les sites rendent leurs annonces dans l'ordre des recherches ; un site qui compte autrement est laissé."""
        if _total(searches) > len(listed):
            return
        ads, planned, ran = iter(listed), iter(site.cfg.get("searches") or []), []
        for query, found in searches:
            search: dict[str, Any] = next((search for search in planned if search.get("query") == query), {})
            name = search_name(query, search.get("condition"))  # eBay : « pour pièces » et « occasion » à part
            for ad in islice(ads, found):
                ad.query = name
            if found or not site.problem:
                ran.append(name)
        await self.db.note_searches(site.name, ran)

    async def _notify(self, ads: list[Ad]) -> set[str]:
        """Envoie les alertes ; renvoie les annonces signalées. Un échec n'emporte jamais les notes payées à l'IA."""
        async with self._ai_lock:
            try:
                return {ad.uid for ad in await asyncio.to_thread(notifier.notify, ads, self.config)}
            except Exception:
                log.exception("Notifications impossibles")
                return set()

    @staticmethod
    def _details_after_scoring(site: Site) -> bool:
        """Sites à `max_details` (Vinted…) : la fiche n'est lue que pour les MIEUX NOTÉES, après la notation.
        Lire les fiches avant (sur les signaux et le prix) tombait souvent sur des annonces sans intérêt."""
        wants = site.cfg.get("fetch_details", getattr(site, "details_default", True))
        return bool(wants) and site.cfg.get("max_details", getattr(site, "max_details_default", None)) is not None

    async def _read_best_details(self, site: Site, result, prints: dict[str, str | None]):
        """Lit la fiche (texte du vendeur : pannes, défauts) des annonces les mieux notées, puis les renote.
        Renvoie les annonces écartées par leur description ; un refus d'accès est noté dans `site.problem`."""
        limit = int(site.cfg.get("max_details", getattr(site, "max_details_default", 15)))
        floor = int(self.config["notifier"].get("watch_score") or 5) - 1  # au moins proches d'une alerte
        best = sorted((a for a in result.analyzed if (a.score or 0) >= floor),
                      key=lambda a: -ranking.rank_ad(a, self.config)["order"])[:limit]
        reread: list[Ad] = []
        dropped: list[tuple[Ad, str, bool, str | None, str | None]] = []
        for i, ad in enumerate(best, 1):
            if self.stopping.is_set():
                break
            self.progress.update(site.label, f"lecture des fiches des mieux notées {i}/{len(best)}")
            pause = site.cfg.get("detail_delay") or self.network["detail_delay"]
            await self.sleep(random.uniform(*pause))
            before = ad.description
            try:
                await site.fetch_detail(self.http, ad)
            except AccessDenied as exc:
                site.problem = exc  # site mis en pause, mais les annonces notées sont gardées
                break
            except Exception as exc:  # fiche illisible : la note de la liste reste
                log.debug("%s : fiche non lue (%s)", site.name, exc)
                continue
            if ad.description == before:
                continue
            if reason := await self._problem(ad):
                result.analyzed.remove(ad)
                dropped.append((ad, "rejected", False, reason, prints.get(ad.uid)))
            else:
                reread.append(ad)
        await self._learn([*reread, *(row[0] for row in dropped)])
        if reread:
            self.progress.update(site.label, f"nouvelle note de {len(reread)} annonce(s) avec leur description")
            async with self._ai_lock:
                again = await asyncio.to_thread(analyzer.analyze, reread, self.config, await self.budget_left())
                await self.db.add_cost(again.cost_usd)
                self.progress.add_cost(site.label, again.cost_usd)
            # analyzer.analyze remplit ad.analysis sur place ; une renotation échouée garde la première note
        return dropped

    async def _look_at_photos(self, site: Site, analyzed: list[Ad]) -> None:
        """L'IA regarde la photo des meilleures annonces juste avant les alertes : boîte vide, casse que le texte ne
        dit pas… (photos.py). `max_photos` : combien par site et par passage (0 = aucune)."""
        limit = int(self.config["analyzer"].get("max_photos") or 0)
        ranked = [(ranking.rank_ad(ad, self.config), ad) for ad in analyzed if ad.image] if limit > 0 else []
        worth = [(rank["order"], ad) for rank, ad in ranked if ad.watched or rank["verdict"] != ranking.PASS]
        best = [ad for _, ad in sorted(worth, key=lambda row: -row[0])[:limit]]
        if not best:
            return
        self.progress.update(site.label, f"coup d'œil à la photo des mieux notées ({len(best)})…")
        async with self._ai_lock:
            cost = await asyncio.to_thread(analyzer.look_at_photos, best, self.config, await self.budget_left(),
                                           self.stopping.is_set)
            await self.db.add_cost(cost)
            self.progress.add_cost(site.label, cost)

    async def zone_problem(self, ad: Ad) -> str | None:
        """Zone éliminatoire (`filters.zone` : {near, km}) : annonce trop loin du centre choisi.
        Une annonce sans ville connue est gardée (on ne peut pas savoir)."""
        zone = self.config["filters"].get("zone") or {}
        if not zone.get("km"):
            return None
        if not hasattr(self, "_geo"):
            from .geo import Geo

            self._geo = Geo(data_dir() / "communes.json")
            await asyncio.to_thread(self._geo.load)
            self._center = self._geo.locate(zone.get("near") or self.config["location"].get("home") or "")
        distance = self._geo.distance(self._center, ad.location) if self._center else None
        if distance is not None and distance > float(zone["km"]):
            return f"hors zone ({distance:.0f} km > {float(zone['km']):.0f} km)"
        return None

    async def _count_failures(self, failed: list[Ad], prints: dict[str, str | None]) -> None:
        """Annonces que l'IA n'a pas pu noter : réessayées au passage suivant, abandonnées au bout de
        MAX_AI_ATTEMPTS échecs (sinon un refus du modèle serait repayé à chaque passage)."""
        if not failed:
            return
        counts = await asyncio.to_thread(self.db.count_failures, [ad.uid for ad in failed])
        given_up = [ad for ad in failed if counts.get(ad.uid, 0) >= MAX_AI_ATTEMPTS]
        if given_up:
            log.warning("%d annonce(s) abandonnée(s) après %d échecs d'analyse IA", len(given_up), MAX_AI_ATTEMPTS)
            reason = f"analyse IA impossible ({MAX_AI_ATTEMPTS} essais)"
            await self.db.remember_many([(ad, "rejected", False, reason, prints.get(ad.uid)) for ad in given_up],
                                        self.criteria)

    def _check(self, ad: Ad) -> str | None:
        """Raison de rejet par le filtre ; une annonce surveillée n'est jamais écartée
        (le filtre renseigne quand même sa catégorie et ses signaux)."""
        reason = filters.check(ad, self.config)
        return None if ad.watched else reason

    def _reprice(self, data: dict[str, Any]) -> dict[str, Any] | None:
        """Analyse d'une annonce enregistrée, recalculée à son prix du jour (sans nouvel appel IA)."""
        cost = cost_of(data, self.config)
        return analyzer.reprice(analyzer.revalue(data.get("analysis"), data, self.config), cost.total if cost else None,
                                data.get("price_mode", "fixe"))

    async def _problem(self, ad: Ad) -> str | None:
        """Raison d'écarter l'annonce : filtre, zone, puis cote de son modèle, renseignée au passage. À redemander quand
        sa description est lue : elle peut révéler une panne grave, « vendu », ou le modèle exact. Une annonce
        surveillée n'est jamais écartée."""
        reason = self._check(ad) or (None if ad.watched else await self.zone_problem(ad))
        problem = None if reason else await self.market_problem(ad)
        return reason or (None if ad.watched else problem)

    async def _learn(self, described: list[Ad]) -> None:
        """Descriptions lues : le prix rejoint la cote du modèle décrit, et quitte celle des appareils qui marchent si
        le vendeur avoue une panne."""
        if self.market and described:
            await self.market.observe(described)

    async def _price_drops(self, already_seen: list[Ad]) -> None:
        """Annonces déjà vues dont le prix a changé : prix, marge et note mis à jour ; alerte pour les vraies baisses
        d'annonces qui valent le coup à leur nouveau prix."""
        prices = {ad.uid: ad.price for ad in already_seen if ad.price is not None}
        min_drop = float(self.config["filters"].get("price_drop_min_eur") or 10)
        drops = await asyncio.to_thread(self.db.record_price_drops, prices, min_drop, self._reprice)
        notable = [d for d in drops if notifier.worth_an_alert(d, self.config)]
        if notable and notifier.enabled(self.config):
            await asyncio.to_thread(notifier.notify_price_drops, notable)

    async def _still_for_sale(self, already_seen: list[Ad]) -> None:
        """La liste du site dit aussi si une annonce connue est vendue ou réservée, ou de nouveau en vente (gratuit)."""
        sold = {ad.uid: "gone" if filters.sold_problem(ad, self.config["filters"]) else "active"
                for ad in already_seen}
        await asyncio.to_thread(self.db.note_listed, sold)

    async def _recall(self, already_seen: list[Ad]) -> None:
        """Annonces déjà vues : on reprend la description et la photo déjà lues, sans rouvrir leur fiche. Le modèle et
        la panne qu'elle révèle ne sont ainsi pas oubliés quand leur prix est de nouveau compté."""
        uids = [ad.uid for ad in already_seen]
        known = {data.get("uid"): data for data in await asyncio.to_thread(self.db.by_uids, uids)}
        for ad in already_seen:
            old = known.get(ad.uid) or {}
            if len(old.get("description") or "") > len(ad.description):
                ad.description = old["description"]
            ad.image = ad.image or old.get("image") or None
            ad.seller = ad.seller or old.get("seller")

    async def _select(self, site: Site, listed: list[Ad], new_ads: list[Ad],
                      prints: dict[str, str | None]) -> list[Ad]:
        """Tri des nouvelles annonces, en deux temps :
        1. gratuit (aucune requête) : doublons, filtre, zone, cote ;
        2. fiche détaillée + second filtre, seulement pour les plus prometteuses, dans la limite de
           `max_ads_per_run` : les autres ne sont pas « vues » et reviendront au prochain passage,
           sans qu'on ait lu leur fiche pour rien.
        """
        kept: list[Ad] = []
        rejected: list[tuple[Ad, str, bool, str | None, str | None]] = []
        for i, ad in enumerate(new_ads, 1):
            if self.stopping.is_set():
                break  # annulé : les annonces restantes ne sont pas « vues », elles reviendront
            self.progress.update(site.label, f"{len(listed)} annonces · tri des nouvelles {i}/{len(new_ads)}")
            prints[ad.uid] = fingerprint(ad, self.brands)
            ad.watched = watchlist_match.matches(ad, self.config.get("watchlist") or [])
            key = prints[ad.uid]
            duplicate = await self.db.duplicate_of(key, ad.source, title=ad.title) if key else None
            # Une annonce surveillée passe outre la catégorie, la zone et la cote (mais pas les doublons).
            reason = (f"doublon d'une annonce déjà vue sur {SITE_LABELS.get(duplicate, duplicate)}" if duplicate
                      else await self._problem(ad))
            if reason:
                rejected.append((ad, "rejected", False, reason, prints[ad.uid]))
            else:
                kept.append(ad)
        await self.db.remember_many(rejected, self.criteria)

        # Les plus prometteuses d'abord (veilles, puis prix face à la valeur attendue) ; plafond d'analyse appliqué ici.
        kept.sort(key=lambda ad: ranking.promise(ad, self.config))
        cap = int(self.config["analyzer"].get("max_ads_per_run") or 0)
        candidates: list[Ad] = []
        described: list[Ad] = []
        rejected = []
        # Fiches ouvertes par passage (une page de plus chacune) : les plus prometteuses d'abord, les
        # suivantes sont notées avec les seules infos de la liste.
        max_details = site.cfg.get("max_details", getattr(site, "max_details_default", None))
        details = 0
        try:
            for ad in kept:
                if self.stopping.is_set() or (cap and len(candidates) >= cap):
                    break  # le reste reviendra au prochain passage
                wants_detail = (site.cfg.get("fetch_details", getattr(site, "details_default", True))
                                and not site.problem  # le site vient de nous refuser : plus une page
                                and not self._details_after_scoring(site))  # sinon : après la notation
                if wants_detail and (max_details is None or details < int(max_details)):
                    details += 1
                    self.progress.update(site.label, f"{len(listed)} annonces · lecture des fiches ({details})")
                    pause = site.cfg.get("detail_delay") or self.network["detail_delay"]  # propre au site si fixé
                    await self.sleep(random.uniform(*pause))
                    try:
                        ad = await site.fetch_detail(self.http, ad)
                    except AccessDenied as exc:
                        site.problem = exc  # plus une page : la suite est notée avec les seules infos de la liste
                    except Exception as exc:  # fiche illisible : on garde les infos de la liste
                        log.debug("%s : fiche non lue (%s)", site.name, exc)
                    described.append(ad)
                    if reason := await self._problem(ad):
                        rejected.append((ad, "rejected", False, reason, prints[ad.uid]))
                        continue
                candidates.append(ad)
        finally:
            await self.db.remember_many(rejected, self.criteria)
            await self._learn(described)
        return candidates

    async def _process_without_ai(self, site: Site, candidates: list[Ad], prints: dict[str, str | None],
                                  stats: dict[str, int]) -> dict[str, int]:
        """Mode sans IA : estimation par la cote du marché, notifications sur la marge, zéro appel Claude."""
        haircut = float(self.config["analyzer"]["resale_haircut"])
        estimated = []
        for ad in candidates:
            if ad.market and ad.market.get("median"):
                ad.analysis = free_estimate(ad, Quote(**ad.market), haircut, self.config)
                estimated.append(ad)
        self.progress.update(site.label, f"{stats['listées']} annonces · cote du marché (sans IA)")
        sent = await self._notify(estimated)
        # On garde toutes les retenues, notées ou non par la cote.
        await self.db.remember_many([(ad, "analyzed", ad.uid in sent, None, prints.get(ad.uid)) for ad in candidates])
        stats.update(analysées=len(estimated), notifiées=len(sent))
        return stats

    async def process_safely(self, site: Site) -> None:
        """`process` + gestion des erreurs : un site en panne n'arrête jamais les autres."""
        paused = await self.db.paused_until(site.name)
        if paused:
            log.info("%s en pause jusqu'à %s", site.name, paused.strftime("%d/%m %H:%M UTC"))
            self.progress.done(site.label, f"en pause jusqu'à {paused.astimezone().strftime('%H:%M')}", ok=False)
            return
        stats: dict[str, int] = {}
        try:
            stats = await self.process(site)
            if stats["listées"] or not site.problem:
                await self.db.record_site_ok(site.name, stats["listées"])  # santé du connecteur
            log.info("%s : %s", site.name, stats)
            if site.problem:
                raise site.problem  # interrompu par le site : les annonces lues avant sont déjà traitées
            if CANCEL.is_set():
                self.progress.done(site.label, f"annulé · {stats['listées']} annonces vues, "
                                               f"{stats['analysées']} analysées")
                return
            searches = len(site.cfg.get("searches") or [])
            if not stats["listées"] and searches >= 3 and full_pass(self.config):
                raise SiteProblem(f"aucune annonce sur {searches} recherches")
            self.progress.done(site.label, f"{stats['listées']} annonces · {stats['nouvelles']} nouvelles · "
                                           f"{stats['analysées']} analysées · {stats['notifiées']} notifiées")
        except AccessDenied as exc:
            hours = float(self.network["access_denied_pause_hours"])
            await self.db.pause(site.name, hours, str(exc))
            log.warning("%s refuse l'accès (%s) : pause de %.0f h", site.name, exc, hours)
            kept = f"{stats['listées']} annonces lues, puis " if stats.get("listées") else ""
            self.progress.done(site.label, f"{kept}accès refusé, en pause {hours:.0f} h", ok=False)
            if notifier.enabled(self.config):
                await asyncio.to_thread(notifier.Notifier().send_text,
                                        f"⚠️ Deal Sniper : {site.name} refuse l'accès ({exc}). Pause de {hours:.0f} h.")
        except Exception as exc:
            reason = plain_reason(exc)
            if reason:
                log.error("%s : %s", site.name, reason)
            else:
                log.exception("%s : passage en échec (nouvel essai au prochain passage)", site.name)
                reason = f"erreur : {str(exc) or type(exc).__name__}".splitlines()[0][:120]
            await self.db.record_site_error(site.name, reason)
            self.progress.done(site.label, reason, ok=False)

    async def housekeeping(self) -> None:
        """En surveillance continue : `housekeeping` toutes les 5 minutes."""
        while not self.stopping.is_set():
            awake.keep_awake(awake.allowed(self.config))  # ici, et pas dans un autre fil d'exécution
            await self.sleep(300)
            await asyncio.to_thread(housekeeping, self.config)

    async def watch_site(self, site: Site) -> None:
        await self.sleep(random.uniform(0, 30))  # démarrages étalés
        while not self.stopping.is_set():
            await self.process_safely(site)
            paused = await self.db.paused_until(site.name)
            wait = (paused - datetime.now(UTC)).total_seconds() if paused else random.uniform(*site.interval)
            next_run = (datetime.now() + timedelta(seconds=wait)).strftime("%H:%M")
            self.progress.append(site.label, f" · prochain passage à {next_run}")
            await self.sleep(wait)


def housekeeping(config: dict[str, Any]) -> None:
    """Entre deux passages : messages en attente renvoyés, rappels de fin d'enchère, sauvegarde du jour."""
    chores: list[Callable[[], object]] = [backup.daily]
    if notifier.enabled(config):
        chores += [notifier.resend, lambda: notifier.remind_auctions(config)]
    for chore in chores:
        try:
            chore()
        except Exception:  # l'une n'empêche pas les autres
            log.exception("Sauvegarde du jour, messages en attente ou rappels : nouvel essai dans 5 minutes")


def _live_logging(progress: Progress) -> None:
    """En affichage dynamique, seuls avertissements et erreurs s'affichent, au-dessus des lignes de progression."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, logging.StreamHandler):
            root.removeHandler(handler)
    root.addHandler(LiveLogHandler(progress))


async def _watch_cancel(engine: Engine) -> None:
    """Relaie le bouton « Annuler » de l'interface (autre thread) vers l'arrêt du moteur."""
    while not engine.stopping.is_set():
        if CANCEL.is_set():
            log.info("Passage annulé depuis l'interface")
            engine.stopping.set()
            return
        await asyncio.sleep(0.3)


async def _main(config: dict[str, Any], forever: bool, live: bool = False) -> None:
    progress = Progress(live=live)
    progress_module.current = progress
    if progress.live:
        _live_logging(progress)
    sites = load_sites(config)
    for name, reason in skipped_sites:
        label = SITE_LABELS.get(name, name.capitalize())
        if switched_off(config, name):
            progress.done(label, reason, ok=None)
        else:
            progress.done(label, f"ignoré : {reason}", ok=False)
    if not sites:
        log.error("Aucun site configuré (voir config.yaml > sites et les secrets dans .env).")
        return
    settings = load_config()  # celle du fichier : une recherche ponctuelle en remplace une partie dans `config`
    await asyncio.to_thread(housekeeping, settings)  # avant : la sauvegarde du jour garde l'état d'avant le passage
    db = Database(data_dir() / "dealsniper.db")
    await db.forget_older_than(int(config["storage"]["seen_retention_days"]))
    if full_pass(config):
        db.set_meta("last_pass", str(time.time()))  # point de départ du prochain passage automatique
    try:
        # Règles de reconnaissance changées par une mise à jour : prix déjà vus réindexés, une seule fois. Avec la
        # configuration du fichier : les recherches donnent les plafonds de prix.
        count = await Market(db, settings).refresh_index()
        if count:
            log.info("Cote du marché : %d prix réindexés avec les nouvelles règles", count)
    except Exception:
        log.exception("Réindexation de la cote impossible (nouvel essai au prochain passage)")
    config = calibrated_config(config, db.purchases())  # prudence ajustée à vos ventes réelles
    network = config["network"]
    async with PoliteClient(network["user_agent"], float(network["min_host_interval"]),
                            host_intervals=network.get("host_intervals")) as http:
        # Cote du marché : échantillons d'occasions demandés à l'API eBay si elle est configurée.
        ebay = next((s for s in sites if s.name == "ebay"), None)
        sampler = (lambda query: ebay.sample_prices(http, query)) if ebay else None
        engine = Engine(config, db, http, progress, Market(db, config, sampler))
        spinner = asyncio.create_task(progress.animate()) if progress.live else None
        CANCEL.clear()
        RUN_UIDS.clear()
        canceller = asyncio.create_task(_watch_cancel(engine))
        try:
            if forever:
                for sig in (signal.SIGINT, signal.SIGTERM):
                    # Windows : non pris en charge ; hors du thread principal (ex. depuis l'interface) : ValueError.
                    with contextlib.suppress(NotImplementedError, ValueError, RuntimeError):
                        asyncio.get_running_loop().add_signal_handler(sig, engine.stopping.set)
                log.info("Surveillance continue : %s", ", ".join(s.name for s in sites))
                await asyncio.gather(engine.housekeeping(), *(engine.watch_site(s) for s in sites))
            else:
                # Sites en parallèle : chacun garde son propre rythme, seul le total est plus court.
                await asyncio.gather(*(engine.process_safely(site) for site in sites))
        finally:
            canceller.cancel()
            if spinner:
                spinner.cancel()
                progress.render()
            if not forever:
                progress.print_summary()  # détail des recherches, laissé à l'écran
            db.close()


def run_once(config: dict[str, Any], live: bool = False) -> None:
    """Un passage. Lève runlock.Busy si un autre passage tourne déjà (autre fenêtre, `watch`…)."""
    with run_lock(data_dir(), "un passage"):
        asyncio.run(_main(config, forever=False, live=live))


def watch(config: dict[str, Any], live: bool = False) -> None:
    """Surveillance continue : garde le verrou tant qu'elle tourne (pas de passage en double)."""
    with run_lock(data_dir(), "la surveillance continue"):
        asyncio.run(_main(config, forever=True, live=live))
