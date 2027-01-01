"""Interface web locale : `python -m dealsniper ui` puis http://127.0.0.1:5000.

Onglet « Annonces » : toutes les annonces vues, filtrables.
Onglets « Recherches », « Catégories », « Filtres », « Réglages » : édition de config.yaml
(les commentaires sont conservés).
"""

from __future__ import annotations

import asyncio
import copy
import gzip
import io
import itertools
import json
import logging
import shutil
import threading
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, request, send_file, send_from_directory
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from .. import awake, backup, progress, purchases, startup
from ..catalog import known_model, quantity
from ..config import DEFAULT_SAVED_SEARCHES, DESIRABLE_BRANDS, config_file, data_dir, env, load_config, write_text
from ..costs import cost_of, offer_for
from ..db import Database
from ..described import told_model
from ..geo import Geo
from ..kinds import label_of
from ..market import free_estimate, monthly_quotes, quote_key, unit_price, usual_quote
from ..ranking import BARGAIN, BUY, mark_copies, rank_item
from ..sites.base import snapshot_path
from ..utils.products import matches_query, query_words
from ..utils.text import normalize
from .once import once
from .security import protect, ui_token

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"
LIST_FIELDS = ("keywords", "exclude_keywords", "include_keywords")
CATEGORY_FIELDS = ("name", "max_budget", "require_include", *LIST_FIELDS)


def config_path() -> Path:
    return config_file()


def _code_date() -> float:
    """Date du fichier Python le plus récent : plus récente qu'au démarrage = mise à jour pas encore prise en compte
    (l'interface, elle, est rechargée par le navigateur : d'où des boutons « introuvables » côté serveur)."""
    return max(path.stat().st_mtime for path in Path(__file__).parents[1].rglob("*.py"))


_config_cache: dict[str, Any] = {}


def current_config() -> dict[str, Any]:
    """Configuration validée, relue seulement si config.yaml a changé (l'interface la lit à chaque appel).
    Copie profonde : un appelant peut la modifier (recherche ponctuelle) sans toucher au cache."""
    path = config_path()
    stamp = (str(path), path.stat().st_mtime_ns if path.exists() else 0)
    if _config_cache.get("stamp") != stamp:
        _config_cache.update(stamp=stamp, config=load_config(path))
    return copy.deepcopy(_config_cache["config"])


def _yaml() -> YAML:
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096  # ne jamais couper une liste de mots en plein milieu
    yaml.indent(mapping=2, sequence=4, offset=2)
    # « min_margin: null » plutôt que « min_margin: » (plus lisible dans config.yaml)
    yaml.representer.add_representer(type(None), lambda r, _: r.represent_scalar("tag:yaml.org,2002:null", "null"))
    return yaml


def _plain(value: Any) -> Any:
    """Objets ruamel → dict / list / scalaires JSON."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _seq(old: Any, items: list, flow: bool = False) -> CommentedSeq:
    """Remplace le contenu d'une liste YAML sur place, en gardant ses commentaires (dont ceux de fin)."""
    if not isinstance(old, CommentedSeq):
        old = CommentedSeq()
        if flow:
            old.fa.set_flow_style()
    tail = old.ca.items.pop(len(old) - 1, None) if len(old) else None
    kept = {i: c for i, c in old.ca.items.items() if i < len(items) - 1}
    del old[:]
    old.extend(items)
    old.ca.items.clear()
    old.ca.items.update(kept)
    if tail and items:
        old.ca.items[len(items) - 1] = tail
    return old


def _flow_map(values: dict) -> CommentedMap:
    """Ligne de recherche sur une ligne : {query: "ps5", max_price: 150}."""
    row = CommentedMap((k, DoubleQuotedScalarString(v) if k == "query" else v) for k, v in values.items())
    row.fa.set_flow_style()
    return row


def _number(value: Any) -> float | int | None:
    if value in (None, ""):
        return None
    number = float(str(value).replace(",", "."))
    return int(number) if number.is_integer() else number


def _words(value: Any) -> list[DoubleQuotedScalarString]:
    """« a, b ,c » ou ["a", "b"] → liste de mots entre guillemets, comme dans config.yaml."""
    if isinstance(value, str):
        value = value.split(",")
    return [DoubleQuotedScalarString(str(w).strip()) for w in value or [] if str(w).strip()]


def _search_rows(rows: list[dict], old: Any) -> CommentedSeq:
    """Lignes de recherche reçues de l'interface → liste YAML (lignes sans recherche ignorées)."""
    searches = []
    for row in rows or []:
        row = {k: (_number(v) if k in ("max_price", "min_price", "limit") else str(v).strip())
               for k, v in row.items() if str(v).strip() != ""}
        if row.get("query"):
            searches.append(_flow_map(row))
    return _seq(old, searches)


def read_settings() -> dict[str, Any]:
    """Partie de config.yaml modifiable depuis l'interface."""
    doc = _yaml().load(config_path().read_text(encoding="utf-8")) or {}
    return {
        "searches": _plain(doc.get("searches") or []),
        "sites": _plain(doc.get("sites") or {}),
        "categories": _plain(doc.get("categories") or []),
        "watchlist": _plain(doc.get("watchlist") or []),
        "saved_searches": _plain(doc["saved_searches"]) if "saved_searches" in doc else DEFAULT_SAVED_SEARCHES,
        "filters": {"desirable_brands": DESIRABLE_BRANDS, **_plain(doc.get("filters") or {})},
        "location": _plain(doc.get("location") or {}),
        "notifier": _plain(doc.get("notifier") or {}),
        "analyzer": {k: _plain((doc.get("analyzer") or {}).get(k))
                     for k in ("enabled", "model", "max_daily_cost_usd", "max_ads_per_run", "max_photos",
                               "batch_size", "max_description_chars")},
        "storage": _plain(doc.get("storage") or {}),
        "network": _plain(doc.get("network") or {}),
        "schedule": {"every_minutes": pass_every(doc),  # les deux suivants : None ailleurs que sous Windows
                     "keep_awake": awake.allowed(doc) if awake.SUPPORTED else None, "with_windows": startup.enabled()},
    }


def _set_numbers(doc: CommentedMap, section: str, values: dict[str, Any], keys: tuple[str, ...],
                 nullable: tuple[str, ...] = ()) -> None:
    """Copie les nombres reçus dans `doc[section]` (vide = null pour les clés `nullable`, sinon ignoré)."""
    target = doc.setdefault(section, CommentedMap())
    for key in keys:
        if key not in values:
            continue
        number = _number(values[key])
        if number is not None or key in nullable:
            target[key] = number


MAX_SAVED_QUERIES = 25  # modèles par recherche enregistrée (chacun = une recherche par site)
LOOP_MIN_MINUTES = 30      # recherche en boucle : jamais plus souvent (rythme poli, risque de blocage)
LOOP_DEFAULT_MINUTES = 60
PASS_MIN_MINUTES = 60      # passage automatique : toutes les recherches de tous les sites, donc plus espacé
FULL_PASS = "passage complet"
LOOP_TICK_S = 30           # le planificateur regarde toutes les 30 s si une recherche ou un passage est dû
HOUSEKEEPING_TICKS = 10    # messages en attente, rappels d'enchère et sauvegarde du jour : toutes les 5 min


def _read_json(path: Path) -> dict[str, Any]:
    """Petit fichier JSON de data/ (absent ou abîmé : vide)."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def loop_every(row: dict[str, Any]) -> int:
    """Intervalle d'une recherche en boucle, en minutes (au moins LOOP_MIN_MINUTES)."""
    value = _number(row.get("every"))
    return max(LOOP_MIN_MINUTES, int(value) if value is not None else LOOP_DEFAULT_MINUTES)


def pass_every(config: dict[str, Any]) -> int | None:
    """Intervalle du passage automatique, en minutes (au moins PASS_MIN_MINUTES) ; None s'il est coupé."""
    value = _number((config.get("schedule") or {}).get("every_minutes"))
    return max(PASS_MIN_MINUTES, int(value)) if value else None


SAVED_SEARCH_CHOICES = {"condition": ("any", "used", "parts"), "delivery": ("ship",), "seller": ("particulier", "pro")}


def _saved_searches(rows: Any) -> CommentedSeq:
    """Recherches enregistrées reçues de l'interface → liste YAML lisible (listes de mots sur une ligne)."""
    out = CommentedSeq()
    for row in rows or []:
        name = str((row or {}).get("name") or "").strip()
        queries = _words(row.get("queries"))
        if not name or not queries:
            continue  # une recherche sans nom ou sans modèle ne sert à rien
        entry = CommentedMap(name=DoubleQuotedScalarString(name[:60]))
        entry["queries"] = _seq(None, queries, flow=True)
        for key in ("min_price", "max_price", "km", "max_ads"):
            value = _number(row.get(key))
            if value is not None:
                entry[key] = int(value) if float(value).is_integer() else value
        for key, allowed in SAVED_SEARCH_CHOICES.items():
            if row.get(key) in allowed and row.get(key) != "any":
                entry[key] = row[key]
        if str(row.get("near") or "").strip():
            entry["near"] = DoubleQuotedScalarString(str(row["near"]).strip())
        if _words(row.get("exclude")):
            entry["exclude"] = _seq(None, _words(row.get("exclude")), flow=True)
        if row.get("loop") in (True, "true", "1", 1):  # relancée automatiquement (onglet Enregistrées)
            entry["loop"] = True
            entry["every"] = loop_every(row)
        out.append(entry)
    return out


def write_settings(new: dict[str, Any]) -> None:
    """Applique les réglages reçus de l'interface dans config.yaml en gardant le reste du fichier."""
    path = config_path()
    yaml = _yaml()
    doc = yaml.load(path.read_text(encoding="utf-8")) or CommentedMap()

    if "searches" in new:
        doc["searches"] = _search_rows(new["searches"], doc.get("searches"))
    if "watchlist" in new:
        doc["watchlist"] = _search_rows(new["watchlist"], doc.get("watchlist"))
    if "saved_searches" in new:
        doc["saved_searches"] = _saved_searches(new["saved_searches"])

    for name, site in (new.get("sites") or {}).items():
        target = doc.setdefault("sites", CommentedMap()).setdefault(name, CommentedMap())
        target["enabled"] = bool(site.get("enabled", True))
        if site.get("interval"):
            target["interval"] = _seq(target.get("interval"), [int(_number(v) or 0) for v in site["interval"]], True)
        target["searches"] = _search_rows(site.get("searches"), target.get("searches"))
        if "common_searches" in site and (not site["common_searches"] or "common_searches" in target):
            target["common_searches"] = bool(site["common_searches"])

    if "categories" in new:
        # Mise à jour sur place des catégories existantes (leurs commentaires sont conservés).
        old = doc.get("categories")
        old = old if isinstance(old, CommentedSeq) else CommentedSeq()
        wanted = [c for c in new["categories"] if str(c.get("name", "")).strip()]
        while len(old) > len(wanted):
            del old[-1]
        for i, cat in enumerate(wanted):
            if i == len(old):
                old.append(CommentedMap())
            entry = old[i]
            require = bool(cat.get("require_include"))
            values: dict[str, Any] = {
                "name": str(cat["name"]).strip(), "max_budget": _number(cat.get("max_budget")),
                "require_include": require if (require or "require_include" in entry) else None,
                **{f: _words(cat.get(f)) or None for f in LIST_FIELDS}}
            for field in CATEGORY_FIELDS:
                value = values[field]
                if value is None:
                    entry.pop(field, None)
                elif isinstance(value, list):
                    entry[field] = _seq(entry.get(field), value, flow=True)
                else:
                    entry[field] = value
        doc["categories"] = old

    filters = doc.setdefault("filters", CommentedMap())
    for field in ("global_exclude_keywords", "deal_signals", "desirable_brands", "buyer_ad_keywords"):
        if field in (new.get("filters") or {}):
            filters[field] = _seq(filters.get(field), _words(new["filters"][field]))
    for field in ("sold_title_keywords", "sold_phrases"):  # listes courtes : sur une ligne
        if field in (new.get("filters") or {}):
            filters[field] = _seq(filters.get(field), _words(new["filters"][field]), flow=True)
    if "min_price" in (new.get("filters") or {}):
        filters["min_price"] = _number(new["filters"]["min_price"]) or 0
    for key in ("drop_uncategorized", "drop_accessories", "keep_unknown_price"):
        if key in (new.get("filters") or {}):
            filters[key] = bool(new["filters"][key])

    for section, keys in (("location", ("france_only", "exclude_overseas")),):
        for key in keys:
            if key in (new.get(section) or {}):
                doc.setdefault(section, CommentedMap())[key] = bool(new[section][key])
    if "home" in (new.get("location") or {}):  # chez vous : code postal ou ville, pour les distances
        home = DoubleQuotedScalarString(str(new["location"]["home"]).strip())
        doc.setdefault("location", CommentedMap())["home"] = home

    notifier = new.get("notifier") or {}
    target = doc.setdefault("notifier", CommentedMap())
    notifier_keys = ("min_score", "watch_score", "instant_min_score", "instant_min_margin",
                     "min_margin", "min_ease", "min_sale")
    _set_numbers(doc, "notifier", notifier, notifier_keys,
                 nullable=("watch_score", "instant_min_margin", "min_margin", "min_ease", "min_sale"))
    if "enabled" in notifier:
        target["enabled"] = bool(notifier["enabled"])
    if "deal_types" in notifier:
        target["deal_types"] = _seq(target.get("deal_types"), _words(notifier["deal_types"]), flow=True)

    analyzer = new.get("analyzer") or {}
    target = doc.setdefault("analyzer", CommentedMap())
    if "enabled" in analyzer:
        target["enabled"] = bool(analyzer["enabled"])
    if analyzer.get("model"):
        target["model"] = str(analyzer["model"]).strip()
    if "max_daily_cost_usd" in analyzer:
        cap = analyzer["max_daily_cost_usd"]
        target["max_daily_cost_usd"] = None if cap in (None, "") else float(str(cap).replace(",", "."))
    _set_numbers(doc, "analyzer", analyzer, ("batch_size", "max_description_chars", "max_ads_per_run", "max_photos"),
                 nullable=("max_ads_per_run",))
    _set_numbers(doc, "storage", new.get("storage") or {}, ("seen_retention_days",))
    _set_numbers(doc, "network", new.get("network") or {}, ("access_denied_pause_hours",))
    if "schedule" in new and (pass_every(new) or not awake.allowed(new) or "schedule" in doc):  # rien ajouté pour rien
        section = doc.setdefault("schedule", CommentedMap())
        section["every_minutes"] = pass_every(new)
        if (new["schedule"] or {}).get("keep_awake") is not None:
            section["keep_awake"] = awake.allowed(new)

    buffer = io.StringIO()
    yaml.dump(doc, buffer)
    text = buffer.getvalue()
    _yaml().load(text)  # le fichier écrit doit se relire
    write_text(path, text)


def _realistic(items: list[dict]) -> dict[str, Any] | None:
    """Même calcul d'argent pour toutes les annonces affichées, quel que soit l'âge de leur analyse : coût réel (port et
    frais acheteur compris), prudence sur la revente, marge et note recalculées avec la formule actuelle.
    Renvoie la configuration utilisée (None si config.yaml est illisible)."""
    from ..analyzer import make_realistic, reprice, revalue, sanitize_analysis
    from ..deep import apply_to_card, refresh
    from ..models import Ad

    try:
        config = current_config()
        haircut = float(config["analyzer"].get("resale_haircut", 0.9))
    except Exception:
        config, haircut = None, 0.9
    for item in items:
        cost = cost_of(item, config)
        total = cost.total if cost else None
        if cost:
            item["cost"] = cost.as_dict()
        # Annonce vue avant que son genre soit reconnu (« HP Victus RTX 3050 » avait la cote de la carte graphique)
        quote = usual_quote(str(item.get("title") or ""), str(item.get("description") or ""))
        if quote and (item.get("market") or {}).get("model") != quote.model:
            item["market"] = quote.as_dict()
            if (item.get("analysis") or {}).get("sans_ia"):
                item["analysis"] = free_estimate(Ad.from_dict(item), quote, haircut, config)
        analysis, mode = item.get("analysis"), item.get("price_mode") or "fixe"
        if analysis and analysis.get("realiste"):
            analysis = reprice(revalue(analysis, item, config), total, mode)
        elif analysis and analysis.get("valeur_revente_estimee"):  # notée avant le garde-fou de prudence
            notes = ("facilite_reparation", "facilite_vente")
            clean = make_realistic({**sanitize_analysis(analysis), **{n: analysis[n] for n in notes if n in analysis}},
                                   Ad.from_dict(item), haircut, config)
            for note in notes:
                if note not in analysis:  # notes absentes des anciennes analyses : on ne les invente pas
                    clean.pop(note)
            analysis = clean
        if item.get("market_deep"):  # analyse approfondie : formule actuelle, et la carte reprend son verdict
            item["market_deep"] = refresh(item["market_deep"], {**item, "analysis": analysis}, config)
            analysis = apply_to_card(analysis, item["market_deep"], total, mode == "enchere")
        if analysis:
            item["analysis"] = analysis
            if analysis.get("score_rentabilite") is not None:
                item["score"] = analysis["score_rentabilite"]
    return config


IMAGE_RETRY_DAYS = 7
NO_PREVIEW_SITES = {"leboncoin", "facebook"}  # aperçu de lien bloqué (protection / connexion) : inutile d'insister


def _image_retry_due(ad: dict) -> bool:
    """Photo introuvable au dernier essai : on réessaie après quelques jours (le site a pu répondre de
    travers ce jour-là), sauf pour les sites qui bloquent toujours ces aperçus."""
    if ad.get("image") != "" or ad.get("source") in NO_PREVIEW_SITES:
        return False
    checked = ad.get("image_checked_at")
    if not checked:
        return True  # ancienne annonce marquée « sans photo » sans date : un nouvel essai
    try:
        age = datetime.now(UTC) - datetime.fromisoformat(checked)
    except ValueError:
        return True
    return age > timedelta(days=IMAGE_RETRY_DAYS)


def _json_body() -> dict[str, Any]:
    """Corps JSON de la requête ; {} si absent, invalide, ou pas un objet (jamais d'exception)."""
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _health(name: str, health: dict[str, dict]) -> dict:
    """Résumé de santé d'un site pour /api/status : dernière récolte, nombre, dernière erreur (et l'image de la page
    reçue à la place des annonces, s'il y en a une), pause."""
    row = health.get(name, {})
    return {"last_ok": row.get("last_ok"), "last_count": row.get("last_count"),
            "last_error": row.get("last_error"), "paused_until": row.get("paused_until"),
            "snapshot": bool(row.get("last_error")) and snapshot_path(name).exists()}


# Actions refusées en mode démo : elles contacteraient les vrais sites, Telegram / Discord ou l'IA payante.
DEMO_BLOCKED = ("/api/run", "/api/search-now", "/api/check", "/api/test-notif", "/market-analysis", "/questions",
                "/api/secrets", "/api/link-analysis")
LINK_HISTORY = 30  # analyses de liens gardées (onglet Analyse)


def create_app(demo: bool = False, loops_enabled: bool = False) -> Flask:
    """`loops_enabled` : tant que l'interface tourne, lance les recherches « en boucle » et le passage automatique,
    renvoie les messages en attente et fait la sauvegarde du jour."""
    app = Flask(__name__, static_folder=None)
    protect(app, ui_token(data_dir()))  # anti-CSRF, anti-rebinding DNS, jeton pour le réseau local
    started_with = _code_date()

    @app.after_request
    def _compress(response):
        """Liste d'annonces compressée (3,6 Mo → 0,2 Mo pour 4 000 annonces) : le téléphone sur le Wi-Fi le sent."""
        if (response.mimetype == "application/json" and (response.content_length or 0) > 20_000
                and "gzip" in request.headers.get("Accept-Encoding", "")):
            response.set_data(gzip.compress(response.get_data(), 5))
            response.headers["Content-Encoding"] = "gzip"
            response.vary.add("Accept-Encoding")
        return response

    if demo:
        @app.before_request
        def _demo_only():
            if request.method == "POST" and request.path.endswith(DEMO_BLOCKED):
                return jsonify(ok=False, error="Mode démo : fausses données, aucun passage ni appel extérieur. "
                                               "Lancez start_ui.bat pour le vrai Deal Sniper."), 409
            return None
    state: dict[str, Any] = {"running": False, "error": None}
    check: dict[str, Any] = {"running": False, "report": None, "stop": False}  # « Encore en ligne ? »
    lock = threading.Lock()

    def database() -> Database:
        return Database(data_dir() / "dealsniper.db")

    geo = Geo(data_dir() / "communes.json")

    def _charge(usd: float) -> None:
        """Ajoute une dépense IA au compteur du jour (plafond quotidien)."""
        if usd:
            with database() as db:
                asyncio.run(db.add_cost(usd))

    def add_distances(items: list[dict], home: str) -> None:
        """Distance depuis chez vous ; la liste des communes se charge en arrière-plan la première fois."""
        if not home:
            return
        if not geo.ready:
            if not state.get("geo_loading") and not geo.error:
                state["geo_loading"] = True
                threading.Thread(target=lambda: (geo.load(), state.update(geo_loading=False)), daemon=True).start()
            return
        point = geo.locate(home)
        for item in items:
            item["distance_km"] = geo.distance(point, item.get("location"))

    def prepare(items: list[dict], near: str | None = None) -> tuple[dict[str, Any] | None, str]:
        """Annonces prêtes à afficher : argent recalculé, photo à redemander, distance, classement (verdict, prix à
        proposer, raisons) et copies regroupées. Renvoie (configuration, lieu d'où sont comptées les distances)."""
        config = _realistic(items)
        for item in items:  # photo à rechercher de nouveau : l'interface la redemandera
            if _image_retry_due(item):
                item["image"] = None
        center = (near or "").strip() or str((config or {}).get("location", {}).get("home") or "")
        add_distances(items, center)  # zone choisie dans les filtres, sinon le domicile
        with database() as db:
            tastes = db.tastes()
        now = datetime.now(UTC)
        for item in items:
            item["rank"] = rank_item(item, config, tastes, now)
            if told := told_model(str(item.get("title") or ""), str(item.get("description") or "")):
                item["told_model"] = told
        mark_copies(items)
        return config, center

    def with_verdict(record: dict[str, Any]) -> dict[str, Any]:
        """Analyse d'un lien : coût réel et verdict au même barème que les annonces suivies."""
        from ..deep import as_analysis, refresh

        try:
            config = current_config()
        except Exception:  # config.yaml illisible : barème par défaut
            config = None
        ad = record.get("ad") or {}
        cost, result = cost_of(ad, config), refresh(record.get("result") or {}, ad, config)
        return {**record, "ad": {**ad, "cost": cost.as_dict() if cost else None}, "result": result,
                "rank": rank_item({**ad, "market_deep": result, "analysis": as_analysis(result)}, config)}

    def price_key(ad: dict[str, Any]) -> str | None:
        """Clé sous laquelle les prix comparables à cette annonce sont enregistrés ; None pour un lot."""
        title = str(ad.get("title") or "")
        if quantity(title) != 1:
            return None
        return quote_key(title, current_config(), description=str(ad.get("description") or "")) \
            or (ad.get("market") or {}).get("model")

    @app.get("/")
    def index():
        return send_from_directory(STATIC_DIR, "index.html")

    @app.get("/static/<path:name>")
    def static_files(name: str):
        mimetype = "application/manifest+json" if name.endswith(".webmanifest") else None
        return send_from_directory(STATIC_DIR, name, mimetype=mimetype)

    @app.get("/api/ads")
    def ads():
        with database() as db:
            status = request.args.get("status") or None
            days = request.args.get("days", 30, type=int)
            only = request.args.get("only")  # vues Favoris / Masquées : lues directement en base
            wanted: dict[str, Any] = {"status": status if status in ("analyzed", "rejected") else None, "days": days,
                                      "only": only if only in ("favorite", "hidden") else None}
            items = db.search(**wanted)
            left_out = db.count_ads(**wanted) - len(items)  # trop nombreuses : plus anciennes et mal notées
            cost = asyncio.run(db.cost_today())
            last_pass = float(db.meta("last_pass") or 0)
        near = (request.args.get("near") or "").strip()
        config, center = prepare(items, near)
        every = pass_every(config or {}) if loops["active"] else None
        cap = (config or {}).get("analyzer", {}).get("max_daily_cost_usd")  # config.yaml invalide : plafond absent
        home = str((config or {}).get("location", {}).get("home") or "")
        geo_state = "ok" if geo.ready else "erreur" if geo.error else "chargement" if center else "inactif"
        if near and geo.ready and geo.locate(near) is None:
            geo_state = "ville inconnue"
        return jsonify(ads=items, left_out=left_out, cost_today=round(cost, 4), cost_cap=cap, running=state["running"],
                       error=state["error"], progress=progress.current.snapshot(), geo=geo_state, home=home,
                       next_pass=last_pass + every * 60 if every else None)

    @app.get("/api/progress")
    def run_progress():
        """Suivi léger d'un passage (interrogé toutes les 1,5 s) : sans la liste des annonces."""
        with database() as db:
            cost = asyncio.run(db.cost_today())
        try:
            cap = current_config()["analyzer"].get("max_daily_cost_usd")
        except Exception:
            cap = None
        return jsonify(running=state["running"], error=state["error"], progress=progress.current.snapshot(),
                       cost_today=round(cost, 4), cost_cap=cap)

    @app.get("/api/stats")
    def stats():
        with database() as db:
            return jsonify(db.stats(request.args.get("days", 30, type=int), prepare=_realistic))

    @app.get("/api/searches/results")
    def what_searches_bring():
        """Ce que chaque recherche a rapporté en 30 jours : {recherche: {site: {found, good, since}}}. Une bonne
        affaire est « à acheter » ou « à négocier », comme dans la liste."""
        days = min(30, int(current_config()["storage"].get("seen_retention_days") or 30))  # au-delà : effacées
        with database() as db:
            searches, items = db.found_by_search(days), db.search(status="analyzed", days=days)
        prepare(items)
        good = Counter((item.get("source"), item.get("query")) for item in items
                       if item["rank"]["verdict"] in (BUY, BARGAIN))
        results: dict[str, dict[str, Any]] = {}
        for site, query, found, since in searches:
            results.setdefault(query, {})[site] = {"found": found, "good": good[site, query], "since": since}
        return jsonify(results=results)

    @app.get("/api/preferences")
    def preferences():
        """Goûts appris de vos favoris, achats et masquées, pour le tri « Recommandé »."""
        with database() as db:
            return jsonify(tastes=db.tastes().summary())

    @app.post("/api/ads/<uid>/mark")
    def mark_ad(uid: str):
        """Favori, masquée, passée en revue : {"favorite": true} / {"hidden": true} / {"reviewed": true}."""
        body = _json_body()
        with database() as db:
            found = db.mark(uid, **{key: body.get(key) for key in ("favorite", "hidden", "reviewed")})
        return jsonify(ok=found), 200 if found else 404

    @app.get("/api/ads/<uid>/history")
    def ad_history(uid: str):
        """Cote du modèle de l'annonce dans le temps, à partir des prix déjà observés (sans IA)."""
        with database() as db:
            ad = db.ad_data(uid)
            model = price_key(ad) if ad else None
            history, floor = monthly_quotes(db.price_history(model) if model else [])
        return jsonify(model=model, label=label_of(model or ""), history=history, floor=floor)

    @app.post("/api/ads/<uid>/market-analysis")
    @once
    def market_analysis(uid: str):
        """Analyse de marché approfondie d'une annonce (gros modèle + recherche web, à la demande)."""
        from ..deep import AnalysisFailed, analyze_market
        from ..models import Ad

        with database() as db:
            ad = db.ad_data(uid)
        if ad is None:
            return jsonify(ok=False, error="Annonce inconnue"), 404
        try:
            result = analyze_market(Ad.from_dict(ad), current_config())
        except AnalysisFailed as exc:  # refus, réponse vide : rien d'enregistré, mais la dépense compte
            _charge(exc.cost_usd)
            return jsonify(ok=False, error=str(exc)), 502
        except Exception as exc:  # clé manquante, API indisponible, recherche web refusée…
            return jsonify(ok=False, error=str(exc)[:200]), 502
        card = [{**ad, "market_deep": result}]
        _realistic(card)  # note et revente de la carte alignées sur le verdict (liste, Bilan, tri)
        with database() as db:
            db.patch_ad(uid, {"market_deep": result})
            if card[0].get("analysis"):
                db.update_analysis(uid, card[0]["analysis"])
            asyncio.run(db.add_cost(result.get("cost_usd", 0)))
            fresh = db.by_uids([uid])
        prepare(fresh, request.args.get("near"))  # nouveau verdict, nouvelle place dans le classement
        return jsonify(ok=True, market_deep=result, analysis=card[0].get("analysis"), ad=fresh[0])

    links_file = data_dir() / "link_analyses.json"

    @app.get("/api/link-analyses")
    def link_analyses():
        """Analyses de liens déjà faites (les plus récentes d'abord)."""
        return jsonify(items=[with_verdict(r) for r in _read_json(links_file).get("items") or []])

    @app.delete("/api/link-analyses/<rid>")
    def forget_link_analysis(rid: str):
        history = _read_json(links_file).get("items") or []
        _write_json(links_file, {"items": [r for r in history if r.get("id") != rid]})
        return jsonify(ok=True)

    @app.post("/api/link-analysis")
    @once
    def link_analysis():
        """Onglet Analyse : lien d'une annonce (Vinted, leboncoin…) → lecture de la page → bilan complet par
        Claude Opus 5.5 (prix réels sur le web, photos, risque d'arnaque, verdict). Infos saisies à la main
        si le site refuse la lecture automatique."""
        from ..deep import AnalysisFailed, analyze_link
        from ..link_reader import LinkUnreadable, check_url, fetch_ad, site_of
        from ..models import Ad
        from ..utils.urls import ad_uid, canonical_url

        body = _json_body()
        url = str(body.get("url") or "").strip()
        manual = {k: str(body.get(k) or "").strip() for k in ("title", "price", "description", "image")}
        try:
            if url:
                url = check_url(url)
            photos: list[str] = []
            if manual["title"]:  # saisie manuelle (site qui refuse la lecture, ou annonce hors ligne)
                if not url and not manual["description"]:
                    return jsonify(ok=False, error="Ajoutez au moins le lien ou la description"), 400
                image = check_url(manual["image"]) if manual["image"] else None
                ad = Ad(title=manual["title"][:200], url=canonical_url(url) if url else "",
                        price=_number(manual["price"]), source=site_of(url) if url else "saisie manuelle",
                        description=manual["description"][:3000], image=image)
                photos = [image] if image else []
            elif not url:
                return jsonify(ok=False, error="Collez le lien de l'annonce"), 400
            else:
                with database() as db:
                    known = db.ad_data(ad_uid(url))
                if known and known.get("title"):  # déjà vue lors d'un passage : aucune requête vers le site
                    ad = Ad.from_dict(known)
                    photos = [ad.image] if ad.image else []
                else:
                    ad, photos = fetch_ad(url, current_config())
        except ValueError as exc:
            return jsonify(ok=False, error=str(exc)), 400
        except LinkUnreadable as exc:
            return jsonify(ok=False, error=str(exc), manual=True), 422
        try:
            result = analyze_link(ad, photos, current_config())
        except AnalysisFailed as exc:
            _charge(exc.cost_usd)
            return jsonify(ok=False, error=str(exc)), 502
        except Exception as exc:  # clé manquante, API indisponible…
            return jsonify(ok=False, error=str(exc)[:200]), 502
        _charge(result.get("cost_usd", 0))
        record = {"id": datetime.now(UTC).strftime("%Y%m%d%H%M%S%f"),
                  "at": datetime.now(UTC).isoformat(timespec="seconds"),
                  "ad": {"title": ad.title, "url": ad.url, "source": ad.source, "price": ad.price,
                         "total_price": ad.total_price, "shipping": ad.shipping, "price_mode": ad.price_mode,
                         "seller": ad.seller, "location": ad.location, "image": ad.image,
                         "photos": photos[:4], "available": ad.available, "description": ad.description[:600]},
                  "result": result}
        history = _read_json(links_file).get("items") or []
        _write_json(links_file, {"items": [record, *history][:LINK_HISTORY]})
        return jsonify(ok=True, item=with_verdict(record))

    @app.post("/api/ads/<uid>/questions")
    @once
    def ad_questions(uid: str):
        """Questions au vendeur sur mesure (à la demande, après l'analyse approfondie)."""
        from ..deep import AnalysisFailed, seller_questions
        from ..models import Ad

        with database() as db:
            ad = db.ad_data(uid)
        if ad is None:
            return jsonify(ok=False, error="Annonce inconnue"), 404
        try:
            result = seller_questions(Ad.from_dict(ad), current_config(), ad.get("market_deep"))
        except AnalysisFailed as exc:
            _charge(exc.cost_usd)
            return jsonify(ok=False, error=str(exc)), 502
        except Exception as exc:
            return jsonify(ok=False, error=str(exc)[:200]), 502
        deep = {**(ad.get("market_deep") or {}), "questions": result["questions"]}
        with database() as db:
            db.patch_ad(uid, {"market_deep": deep})
            asyncio.run(db.add_cost(result["cost_usd"]))
        return jsonify(ok=True, questions=result["questions"], cost_usd=result["cost_usd"])

    @app.get("/api/ads/<uid>/negotiation")
    def ad_negotiation(uid: str):
        """Message de négociation prêt à copier, basé sur le prix conseillé de l'analyse."""
        from ..deep import build_negotiation_message
        from ..models import Ad

        with database() as db:
            ad_dict = db.ad_data(uid)
        if ad_dict is None:
            return jsonify(ok=False, error="Annonce inconnue"), 404
        _realistic([ad_dict])  # garde-fou et prix d'achat max à la formule actuelle
        deep = ad_dict.get("market_deep") or {}
        ad = Ad.from_dict(ad_dict)
        # Achat max : coût total qui laisse la marge visée (30 % de la revente, au moins 10 €) ; offre : le prix de
        # l'article qui y mène, une fois le port et les frais du site retirés.
        limit = deep.get("prix_achat_max") if deep else (ad.analysis or {}).get("achat_max")
        limit = limit if limit and limit > 0 else None
        offer = offer_for(limit, ad.shipping, ad.source, current_config())
        message = deep.get("message_negociation") or build_negotiation_message(ad, offer)
        return jsonify(ok=True, message=message, prix_achat_max=limit, offre_max=offer,
                       source="deep" if deep else "auto")

    # --- achats -------------------------------------------------------------------
    @app.get("/api/purchases")
    def list_purchases():
        with database() as db:
            rows = db.purchases()
        for row in rows:
            row["hourly_rate"] = purchases.hourly_rate(row)  # €/h quand le temps passé est renseigné
        try:
            base = float(current_config()["analyzer"]["resale_haircut"])
        except Exception:
            base = 0.9
        return jsonify(purchases=rows, summary=purchases.summary(rows), tax=purchases.tax_overview(rows),
                       calibration={**purchases.calibration(rows, base), "base": base})

    @app.post("/api/purchases")
    def add_purchase():
        """Depuis une annonce (« uid ») ou à la main (« title », « buy_price », « hours_spent »)."""
        body = _json_body()
        with database() as db:
            values: dict[str, Any] = {"title": str(body.get("title") or "").strip(),
                                      "buy_price": _number(body.get("buy_price")),
                                      "hours_spent": _number(body.get("hours_spent"))}
            ad = db.ad_data(body["uid"]) if body.get("uid") else None
            if ad:
                items = [ad]
                _realistic(items)
                analysis = items[0].get("analysis") or {}
                values.update(uid=body["uid"], title=ad.get("title"), url=ad.get("url"), source=ad.get("source"),
                              category=ad.get("category"), model=price_key(ad),
                              estimated_resale=analysis.get("valeur_revente_estimee"))
                if values["buy_price"] is None:
                    values["buy_price"] = (items[0].get("cost") or {}).get("total")  # port et frais compris
            if not values["title"]:
                return jsonify(ok=False, error="Titre manquant"), 400
            purchase_id = db.add_purchase(values)
        return jsonify(ok=True, id=purchase_id)

    @app.put("/api/purchases/<int:purchase_id>")
    def update_purchase(purchase_id: int):
        body = _json_body()
        values: dict[str, Any] = {}
        for key in ("buy_price", "repair_cost", "sold_price", "estimated_resale", "hours_spent"):
            if key in body:
                values[key] = _number(body[key])
        for key in ("title", "notes", "sold_at", "bought_at"):
            if key in body:
                values[key] = str(body[key] or "").strip() or None
        if values.get("sold_price") is not None and not values.get("sold_at"):
            values["sold_at"] = datetime.now().date().isoformat()
        with database() as db:
            db.update_purchase(purchase_id, values)
            row = next((p for p in db.purchases() if p["id"] == purchase_id), None)
            if row:  # vraie vente → cote
                model, sold = row.get("model"), row.get("sold_price")
                if model and sold:
                    sold = unit_price(str(row.get("title") or ""), "", model, float(sold))
                db.record_sale(purchase_id, model, sold)
        return jsonify(ok=row is not None)

    @app.delete("/api/purchases/<int:purchase_id>")
    def delete_purchase(purchase_id: int):
        with database() as db:
            db.delete_purchase(purchase_id)
        return jsonify(ok=True)

    # --- sauvegarde & restauration ------------------------------------------------
    @app.get("/api/backup")
    def backup_data():
        """Archive ZIP de la base et de config.yaml (jamais .env)."""
        buffer = io.BytesIO()
        backup.write(buffer)
        buffer.seek(0)
        return send_file(buffer, mimetype="application/zip", as_attachment=True,
                         download_name=f"dealsniper-backup-{datetime.now():%Y%m%d-%H%M%S}.zip")

    @app.post("/api/restore")
    def restore_data():
        """Restaure la base et / ou config.yaml depuis une archive de sauvegarde (copie des actuels avant)."""
        from ..runlock import Busy, run_lock

        if state["running"] or check["running"]:
            return jsonify(ok=False, error="Impossible de restaurer pendant un passage ou une vérification."), 409
        raw = request.files["file"].read() if "file" in request.files else request.get_data()
        try:
            with run_lock(data_dir(), "une restauration"):  # aucun passage, même `watch` dans une autre fenêtre
                restored, kept = backup.restore(raw)
        except Busy as exc:
            return jsonify(ok=False, error=str(exc)), 409
        except backup.BadBackup as exc:
            return jsonify(ok=False, error=str(exc)), 400
        return jsonify(ok=True, restored=restored, backups=kept)

    @app.get("/api/image/<uid>")
    def ad_image(uid: str):
        """Photo d'une annonce sans image : aperçu de son lien, cherché une seule fois."""
        from .preview import fetch_image

        with database() as db:
            ad = db.ad_data(uid)
        if ad is None:
            return jsonify(image=None), 404
        if demo or (ad.get("image") is not None and not _image_retry_due(ad)):  # déjà connue ("" = aucune)
            return jsonify(image=ad.get("image") or None)
        image = fetch_image(ad.get("url") or "")  # requête réseau : base fermée pendant l'attente
        with database() as db:
            db.set_image(uid, image)
        return jsonify(image=image)

    @app.get("/api/status")
    def status():
        """Ce qui empêcherait Deal Sniper de fonctionner : clés manquantes, sites ignorés."""
        from ..engine import SITE_LABELS
        from ..notifier import OUTBOX_HOURS, Notifier
        from ..sites import load_sites, skipped, switched_off

        channels = Notifier().channels
        with database() as db:  # messages refusés ou en attente : sinon, seule la fenêtre noire le disait
            problems = {channel: db.meta(f"notif:{channel}") for channel in channels}
            waiting = len(db.waiting_messages(OUTBOX_HOURS))
        report: dict[str, Any] = {"demo": demo, "restart_needed": _code_date() > started_with,
                                  "anthropic": bool(env("ANTHROPIC_API_KEY")), "channels": channels,
                                  "channel_problems": {c: why for c, why in problems.items() if why},
                                  "waiting_messages": waiting,
                                  "sites": [], "error": None, "ai_enabled": True}
        try:
            config = current_config()
            report["ai_enabled"] = bool(config["analyzer"].get("enabled", True))
            loaded = load_sites(config)
            with database() as db:
                health = db.site_health()
            report["sites"] = [{"name": s.name, "label": s.label, "ok": True, **_health(s.name, health)}
                               for s in loaded] + [
                {"name": name, "label": SITE_LABELS.get(name, name.capitalize()), "ok": False, "reason": reason,
                 "off": switched_off(config, name), **_health(name, health)}
                for name, reason in skipped]
        except Exception as exc:  # config.yaml illisible : affiché tel quel
            report["error"] = str(exc)
        return jsonify(report)

    @app.get("/api/sites/<site_name>/page")
    def site_page(site_name: str):
        """Image de la page reçue quand le site n'a rien donné : vérification, connexion demandée, panne."""
        from ..engine import SITE_LABELS

        path = snapshot_path(site_name)
        if site_name not in SITE_LABELS or not path.exists():
            return jsonify(error="Pas d'image pour ce site"), 404
        return send_file(path, mimetype="image/png", max_age=0)

    @app.post("/api/sites/<site_name>/unpause")
    def unpause_site(site_name: str):
        """Lève la pause d'un site pour permettre un nouvel essai sans attendre la fin du délai.
        À utiliser après avoir validé la vérification dans la fenêtre : retenter juste après un refus
        prolonge souvent le blocage (l'interface demande confirmation)."""
        from ..engine import SITE_LABELS

        if site_name not in SITE_LABELS:
            return jsonify(ok=False, error="Site inconnu"), 404
        with database() as db:
            db.unpause(site_name)
        return jsonify(ok=True)

    @app.post("/api/secrets")
    def save_secrets():
        """Enregistre des clés dans le .env local. Les valeurs ne sont jamais renvoyées."""
        from ..config import write_secrets
        from ..notifier import Notifier

        updated = write_secrets(_json_body())
        with database() as db:  # clé changée : le refus de l'ancienne ne compte plus
            for channel in ("telegram", "discord"):
                if any(name.startswith(channel.upper()) for name in updated):
                    db.set_meta(f"notif:{channel}", "")
        return jsonify(ok=True, updated=updated, anthropic=bool(env("ANTHROPIC_API_KEY")),
                       channels=Notifier().channels)

    @app.get("/api/settings")
    def get_settings():
        try:
            return jsonify(read_settings())
        except Exception as exc:  # YAML invalide : l'interface affiche l'erreur
            return jsonify(error=f"config.yaml illisible : {exc}"), 500

    @app.post("/api/settings/reset")
    def reset_settings():
        """Remplace config.yaml par config.example.yaml, après en avoir gardé une copie datée."""
        path = config_path()
        example = path.parent / "config.example.yaml"
        if not example.exists():
            return jsonify(ok=False, error="config.example.yaml introuvable"), 404
        backup = None
        if path.exists():
            backup = path.with_name(f"config.{datetime.now():%Y%m%d-%H%M%S}.bak.yaml")
            shutil.copyfile(path, backup)
        shutil.copyfile(example, path)
        return jsonify(ok=True, backup=backup.name if backup else None)

    @app.put("/api/settings")
    def put_settings():
        try:
            new = _json_body()
            write_settings(new)
            load_config(config_path())  # vérification complète (sans cache)
            if (with_windows := (new.get("schedule") or {}).get("with_windows")) is not None:
                startup.enable(bool(with_windows))
        except Exception as exc:
            return jsonify(ok=False, error=str(exc)), 400
        return jsonify(ok=True)

    def launch(prepare: Callable[[dict[str, Any]], None] | None = None, query: str | None = None,
               queries: list[str] | None = None) -> str | None:
        """Lance un passage en arrière-plan (un seul à la fois) ; `prepare` adapte la configuration.
        `query` : nom affiché d'une recherche ponctuelle (réaffiché après rechargement) ;
        `queries` : ses termes (un ou plusieurs modèles), pour trier les résultats qui s'y rapportent.
        Renvoie None si le passage est lancé, sinon la raison du refus (utilisable hors requête web)."""
        with lock:
            if state["running"]:
                return "Un passage est déjà en cours."
            if check["running"]:
                return "Une vérification « Encore en ligne ? » est en cours."
            state["running"], state["error"], state["query"] = True, None, query
            state["queries"] = queries or ([query] if query else [])

        def worker() -> None:
            from ..engine import run_once

            try:
                config = current_config()
                if prepare:
                    prepare(config)
                run_once(config)
            except Exception as exc:
                state["error"] = str(exc)
            finally:
                state["running"] = False

        threading.Thread(target=worker, daemon=True).start()
        return None

    def start_run(prepare: Callable[[dict[str, Any]], None] | None = None, query: str | None = None,
                  queries: list[str] | None = None):
        refused = launch(prepare, query, queries)
        return (jsonify(ok=False, message=refused), 409) if refused else jsonify(ok=True)

    # --- vérification « l'annonce est-elle toujours en ligne ? » -----------------------

    @app.post("/api/check")
    def start_check():
        """Lance la vérification des annonces données (uids) en arrière-plan."""
        uids = [str(u) for u in _json_body().get("uids") or []][:500]
        if not uids:
            return jsonify(ok=False, error="Aucune annonce à vérifier"), 400
        with lock:
            if check["running"]:
                return jsonify(ok=False, error="Une vérification est déjà en cours."), 409
            if state["running"]:  # même verrou que les passages : jamais deux fois le rythme vers un site
                return jsonify(ok=False, error="Un passage est en cours : vérifiez une fois qu'il est fini."), 409
            check.update(running=True, stop=False, report={"total": len(uids), "done": 0, "active": 0,
                                                             "gone": [], "unknown": []})

        def worker() -> None:
            from ..availability import check_ads
            from ..runlock import run_lock

            try:
                with run_lock(data_dir(), "une vérification"):  # pas en même temps qu'un passage
                    with database() as db:
                        ads = [{**(db.ad_data(uid) or {}), "uid": uid} for uid in uids]
                    report = asyncio.run(check_ads([a for a in ads if a.get("url")], current_config(),
                                                   on_progress=lambda r: check.update(report=dict(r)),
                                                   stop=lambda: check["stop"]))
                    with database() as db:
                        db.set_availability(report.pop("statuses"), report["checked_at"])
                check["report"] = report
            except Exception as exc:
                check["report"] = {**(check["report"] or {}), "error": str(exc)[:200]}
            finally:
                check["running"] = False

        threading.Thread(target=worker, daemon=True).start()
        return jsonify(ok=True)

    @app.get("/api/check")
    def check_status():
        return jsonify(running=check["running"], report=check["report"])

    @app.post("/api/check/cancel")
    def cancel_check():
        check["stop"] = True
        return jsonify(ok=True)

    @app.post("/api/ads/hide")
    def hide_many():
        """Masque plusieurs annonces d'un coup (ex. toutes celles qui ont disparu)."""
        uids = [str(u) for u in _json_body().get("uids") or []]
        with database() as db:
            for uid in uids:
                db.mark(uid, hidden=True)
        return jsonify(ok=True, count=len(uids))

    @app.post("/api/cancel")
    def cancel_run():
        """Bouton « Annuler » : arrêt propre du passage en cours (au prochain point de contrôle)."""
        from ..engine import CANCEL

        if not state["running"]:
            return jsonify(ok=False, message="Aucun passage en cours."), 409
        CANCEL.set()
        return jsonify(ok=True)

    @app.post("/api/run")
    def run_now():
        return start_run()

    def build_search(body: dict[str, Any], loop: bool = False):
        """Critères d'une recherche ponctuelle ou enregistrée → (nom affiché, modèles, préparation de la config).
        Renvoie None sans modèle. `loop` : relance automatique d'une recherche enregistrée : seules les nouvelles
        annonces comptent, les notifications suivent le réglage habituel (c'est tout l'intérêt de la boucle) et
        le nombre d'annonces chargées par site reste celui des réglages."""
        queries = [str(q).strip() for q in body.get("queries") or [] if str(q).strip()][:MAX_SAVED_QUERIES]
        queries = queries or [q for q in [str(body.get("query") or "").strip()] if q]
        if not queries:
            return None
        label = str(body.get("name") or "").strip()[:60] or queries[0]
        condition = body.get("condition") if body.get("condition") in ("parts", "used") else "any"
        min_price, max_price = _number(body.get("min_price")), _number(body.get("max_price"))
        searches: list[dict[str, Any]] = []
        for query in queries:
            search: dict[str, Any] = {"query": query, "condition": condition}
            if max_price is not None:
                search["max_price"] = max_price
                if min_price is not None:
                    search["min_price"] = min_price  # eBay filtre la fourchette côté API
            searches.append(search)
        sites = {str(s) for s in body.get("sites") or []}  # vide = tous les sites actifs
        exclude = [normalize(str(w)) for w in _words(body.get("exclude") or [])]
        max_ads = _number(body.get("max_ads"))
        delivery = body.get("delivery") if body.get("delivery") == "ship" else None
        seller_type = body.get("seller") if body.get("seller") in ("pro", "particulier") else None
        zone = {"near": str(body.get("near") or "").strip(), "km": _number(body.get("km"))}

        def prepare(config: dict[str, Any]) -> None:
            config["searches"] = searches              # recherche(s) de l'utilisateur, communes à tous les sites
            if not loop:
                config["notifier"]["enabled"] = False  # résultats à l'écran : pas de messages Telegram en plus
                config["recheck_rejected"] = True      # réévalue ce qui avait été écarté avec d'autres critères
            for name, site in config["sites"].items():
                site["searches"] = []                  # on ignore les recherches habituelles
                site["common_searches"] = True
                if not loop:  # plus de résultats pour une recherche ciblée (la boucle garde le volume habituel)
                    site["limit"] = max(int(site.get("limit") or 25), 60)
                if sites and name not in sites and site.get("enabled", True):  # décoché : pas interrogé
                    site.update(enabled=False, skip_reason="non coché pour cette recherche")
            filters = config["filters"]
            # Résultats sans rapport avec AUCUNE des recherches : écartés (les sites renvoient des articles voisins).
            filters["query_groups"] = [query_words(q) for q in queries]
            models = [known_model(q) for q in queries]  # modèles précis : un autre modèle de la marque est hors sujet
            filters["query_models"] = models if all(models) else None
            filters["drop_uncategorized"] = False      # ne pas écarter un terme hors catégories
            filters["ignore_category_budget"] = True   # seul VOTRE prix max compte (pas les budgets des catégories)
            filters["default_max_budget"] = None
            if min_price is not None:
                filters["min_price"] = min_price       # appliqué à tous les sites par le filtre
            if max_price is not None:
                filters["max_price"] = max_price       # éliminatoire, même hors catégorie
            if delivery:
                filters["delivery"] = delivery         # livraison obligatoire
            if seller_type:
                filters["seller_type"] = seller_type   # particuliers seulement, ou pros seulement
            if zone["km"]:
                filters["zone"] = zone                 # trop loin : écartée avant l'IA
            if exclude:
                filters["global_exclude_keywords"] = [*filters.get("global_exclude_keywords", []), *exclude]
            if max_ads:
                config["analyzer"]["max_ads_per_run"] = int(max_ads)

        return label, queries, prepare

    @app.post("/api/search-now")
    def search_now():
        """Recherche ponctuelle : tous les sites cherchent CE terme en une fois, puis notation.
        Recherche enregistrée : `queries` (plusieurs modèles, lancés ensemble) et `name` (son nom)."""
        built = build_search(_json_body())
        if built is None:
            return jsonify(ok=False, error="Tapez ce que vous cherchez"), 400
        label, queries, prepare = built
        return start_run(prepare, label, queries)

    # ---------- Recherches en boucle et passage automatique ----------
    loops_file = data_dir() / "saved_loops.json"
    loops: dict[str, Any] = {"active": False, "last": _read_json(loops_file), "current": None, "awake": ""}

    def loop_rows() -> list[dict[str, Any]]:
        try:
            rows = current_config().get("saved_searches") or []
        except Exception:
            return []
        return [r for r in rows if isinstance(r, dict) and r.get("loop") and r.get("name") and r.get("queries")]

    def loop_tick(now: float | None = None) -> str | None:
        """Lance ce qui a le plus de retard (recherche en boucle ou passage automatique), si rien d'autre ne tourne.
        Renvoie son nom (ou None)."""
        from ..runlock import Busy, run_lock

        now = time.time() if now is None else now
        if state["running"] or check["running"]:
            return None
        waiting: list[tuple[float, int, dict[str, Any] | None]] = [
            (float(loops["last"].get(r["name"]) or 0), loop_every(r), r) for r in loop_rows()]
        if every := pass_every(current_config()):
            with database() as db:  # un passage lancé à la main, ici ou en ligne de commande, compte aussi
                waiting.append((float(db.meta("last_pass") or 0), every, None))
        due = [(last, row) for last, minutes, row in waiting if now - last >= minutes * 60]
        if not due:
            return None
        try:  # surveillance continue ou autre fenêtre en plein passage : on attend le prochain tour
            with run_lock(data_dir(), "un test de verrou"):
                pass
        except Busy:
            return None
        _, row = min(due, key=lambda item: item[0])
        if row is None:
            if launch():
                return None
            with database() as db:  # noté tout de suite : un passage qui échoue ne repart pas toutes les 30 s
                db.set_meta("last_pass", str(now))
            return FULL_PASS
        built = build_search(dict(row), loop=True)
        if built is None:
            return None
        label, queries, prepare = built
        if launch(prepare, f"🔁 {label}", queries):
            return None
        loops["last"][row["name"]] = now
        loops["current"] = row["name"]
        _write_json(loops_file, loops["last"])
        return row["name"]

    def must_stay_awake() -> bool:
        """Une boucle, un passage automatique ou un passage en cours : le PC ne doit pas se mettre en veille."""
        config = current_config()
        busy = state["running"] or check["running"]
        return awake.allowed(config) and bool(busy or loop_rows() or pass_every(config))

    def loop_scheduler() -> None:
        from ..engine import housekeeping

        for turn in itertools.count():
            time.sleep(LOOP_TICK_S)
            try:
                if turn % HOUSEKEEPING_TICKS == 0:
                    housekeeping(current_config())
                loop_tick()
                loops["awake"] = awake.keep_awake(must_stay_awake())
            except Exception as exc:  # le planificateur ne doit jamais s'arrêter
                state["error"] = f"Recherche automatique : {exc}"[:200]

    if loops_enabled and not demo:
        loops["active"] = True
        threading.Thread(target=loop_scheduler, daemon=True, name="saved-loops").start()
    app.extensions.update(loop_tick=loop_tick, must_stay_awake=must_stay_awake)  # tests

    @app.get("/api/saved-loops")
    def saved_loops():
        """Dernier et prochain scan de chaque recherche en boucle (affiché sur les cartes)."""
        now = time.time()
        rows = {}
        for row in loop_rows():
            last = float(loops["last"].get(row["name"]) or 0)
            rows[row["name"]] = {"last_s": round(now - last) if last else None,
                                 "next_s": max(0, round(last + loop_every(row) * 60 - now)) if last else 0,
                                 "every": loop_every(row)}
        return jsonify(active=loops["active"], searches=rows, awake=loops["awake"],
                       running=loops["current"] if state["running"] and (state.get("query") or "").startswith("🔁")
                       else None)

    @app.get("/api/search-results")
    def search_results():
        """Compte rendu de la dernière recherche : toutes les annonces trouvées (notées ou écartées, avec la raison)."""
        from ..engine import RUN_UIDS

        with database() as db:
            items = db.by_uids(sorted(RUN_UIDS))
        if state.get("queries"):  # annonces déjà notées par une autre recherche et sans rapport avec celle-ci
            groups = [query_words(q) for q in state["queries"]]
            items = [i for i in items if i.get("status") != "analyzed"
                     or any(matches_query(f"{i.get('title', '')} {i.get('description', '')}", g) for g in groups)]
        prepare(items, request.args.get("near"))
        # query : None après un passage normal (ces annonces ne sont pas celles d'une recherche)
        return jsonify(ads=items, query=state.get("query"), queries=state.get("queries") or [],
                       running=state["running"])

    @app.post("/api/test-notif")
    def test_notif():
        from ..notifier import LABELS, Notifier, demo_ad

        notifier = Notifier(keep=False)  # un essai raté se voit tout de suite, il ne repart pas plus tard
        if not notifier.channels:
            return jsonify(ok=False, error="aucune clé Telegram ou Discord (Réglages → État de l'installation)")
        ok = notifier.send_ad(demo_ad())
        problems = " ; ".join(f"{LABELS[channel]} : {why}" for channel, why in notifier.problems.items())
        return jsonify(ok=ok and not problems, error=problems)

    return app
