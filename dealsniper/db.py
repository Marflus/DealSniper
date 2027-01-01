"""Base SQLite locale : annonces déjà vues, pauses des sites, coût du jour."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import statistics
import threading
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .models import Ad
from .tastes import Tastes
from .utils.products import same_title
from .utils.text import normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (
    uid TEXT PRIMARY KEY,
    site TEXT NOT NULL,
    status TEXT NOT NULL,          -- 'rejected' (filtre) ou 'analyzed' (noté par Claude)
    score INTEGER,
    notified INTEGER NOT NULL DEFAULT 0,
    seen_at TEXT NOT NULL,
    data TEXT,                     -- annonce complète en JSON
    reason TEXT                    -- raison du rejet par le filtre
);
CREATE TABLE IF NOT EXISTS sites (name TEXT PRIMARY KEY, paused_until TEXT, last_error TEXT);
CREATE TABLE IF NOT EXISTS costs (day TEXT PRIMARY KEY, usd REAL NOT NULL DEFAULT 0);
-- Échecs d'analyse IA par annonce (refus, réponse illisible…) : abandon après quelques essais.
CREATE TABLE IF NOT EXISTS ai_failures (uid TEXT PRIMARY KEY, count INTEGER NOT NULL, last_at TEXT NOT NULL);
-- Cote du marché (market.py) : un prix observé par annonce, et des échantillons eBay par modèle.
CREATE TABLE IF NOT EXISTS prices (
    uid TEXT PRIMARY KEY, model TEXT NOT NULL, price REAL NOT NULL, working INTEGER NOT NULL,
    site TEXT, seen_at TEXT NOT NULL,
    cap REAL                          -- prix max de la recherche qui l'a trouvé (0 = aucun, NULL = inconnu)
);
CREATE INDEX IF NOT EXISTS prices_model ON prices (model, working, seen_at);
CREATE TABLE IF NOT EXISTS market_samples (model TEXT PRIMARY KEY, prices TEXT NOT NULL, updated_at TEXT NOT NULL);
-- Achats suivis depuis l'interface (onglet Achats) : bénéfices et calibrage des estimations.
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT, title TEXT NOT NULL, url TEXT, source TEXT, category TEXT, model TEXT,
    bought_at TEXT NOT NULL, buy_price REAL, repair_cost REAL,
    estimated_resale REAL,            -- revente estimée au moment de l'achat
    sold_at TEXT, sold_price REAL, notes TEXT,
    hours_spent REAL                  -- temps passé (réparation + revente) pour le €/h
);
-- Messages qui n'ont pas pu partir (Telegram, Discord ou connexion en panne) : renvoyés plus tard (notifier.resend).
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, channel TEXT NOT NULL, payload TEXT NOT NULL, added_at TEXT NOT NULL
);
-- Recherches lancées : depuis quand on compte ce que chacune rapporte (onglet Recherches).
CREATE TABLE IF NOT EXISTS searches (
    site TEXT NOT NULL, query TEXT NOT NULL, since TEXT NOT NULL, last_at TEXT NOT NULL, PRIMARY KEY (site, query)
);
-- Petits états à garder d'un lancement à l'autre (dernier refus de Telegram…).
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# Colonnes ajoutées après la première version (bases existantes mises à jour à l'ouverture).
SEEN_COLUMNS = {"reason": "TEXT", "favorite": "INTEGER NOT NULL DEFAULT 0", "hidden": "INTEGER NOT NULL DEFAULT 0",
                "fingerprint": "TEXT",
                "first_seen": "TEXT",   # première fois que l'annonce a été vue (seen_at change à chaque nouvel examen)
                "criteria": "TEXT",     # empreintes des critères avec lesquels elle a été écartée (filters.criteria_id)
                "reviewed": "INTEGER NOT NULL DEFAULT 0"}  # déjà passée en revue dans le tri rapide
ITEM_COLUMNS = "data, status, score, notified, seen_at, reason, favorite, hidden, first_seen, reviewed"
# Informations ajoutées après coup, gardées quand l'annonce est réexaminée.
KEPT_DATA = ("price_drop", "price_ref", "market_deep", "image_checked_at")
PURCHASE_FIELDS = ("title", "buy_price", "repair_cost", "estimated_resale", "sold_at", "sold_price", "notes",
                   "bought_at", "hours_spent")
PRICE_DAYS = 365  # mémoire des prix vus, plus longue que celle des annonces
# Annonce à ne pas perdre de vue : bien notée, ou dont le prix laisse la marge visée malgré la prudence de l'IA.
WORTH_SEEING = ("(score >= 5 OR json_extract(data, '$.analysis.cout_reel') "
                "<= json_extract(data, '$.analysis.achat_max'))")


def _now() -> datetime:
    return datetime.now(UTC)


def _stamp(delta: timedelta | None = None) -> str:
    """Horodatage ISO (UTC, à la seconde), éventuellement décalé : format unique de la base."""
    return (_now() + (delta or timedelta())).isoformat(timespec="seconds")


def _dumps(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False)


def _marks(n: int) -> str:
    return ",".join("?" * n)


def _item(row: tuple) -> dict:
    """Ligne de la table `seen` (ITEM_COLUMNS) → annonce telle que l'interface la reçoit."""
    data, status, score, notified, seen_at, reason, favorite, hidden, first_seen, reviewed = row
    return {**json.loads(data or "{}"), "status": status, "score": score, "notified": bool(notified),
            "seen_at": seen_at, "first_seen": first_seen or seen_at, "reason": reason, "favorite": bool(favorite),
            "hidden": bool(hidden), "reviewed": bool(reviewed)}


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        # 20 s d'attente si l'autre programme (passage, interface) écrit : sinon « database is locked » au bout de 5 s
        self._conn = sqlite3.connect(path, timeout=20, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")    # lectures/écritures sans blocage
        self._conn.execute("PRAGMA synchronous=NORMAL")  # ménage la carte SD d'un Raspberry Pi
        self._conn.executescript(SCHEMA)
        existing = {row[1] for row in self._conn.execute("PRAGMA table_info(seen)")}
        for column, kind in SEEN_COLUMNS.items():
            if column not in existing:
                self._conn.execute(f"ALTER TABLE seen ADD COLUMN {column} {kind}")
        self._conn.execute("CREATE INDEX IF NOT EXISTS seen_fingerprint ON seen (fingerprint)")
        # Onglet Annonces, bilan, récap : filtre et tri par date (et statut) sur une table qui grossit.
        self._conn.execute("CREATE INDEX IF NOT EXISTS seen_status_date ON seen (status, seen_at)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS seen_date ON seen (seen_at)")
        site_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(sites)")}
        for column, kind in (("last_ok", "TEXT"), ("last_count", "INTEGER")):
            if column not in site_cols:
                self._conn.execute(f"ALTER TABLE sites ADD COLUMN {column} {kind}")
        if "cap" not in {row[1] for row in self._conn.execute("PRAGMA table_info(prices)")}:
            self._conn.execute("ALTER TABLE prices ADD COLUMN cap REAL")
        purchase_cols = {row[1] for row in self._conn.execute("PRAGMA table_info(purchases)")}
        if "hours_spent" not in purchase_cols:
            self._conn.execute("ALTER TABLE purchases ADD COLUMN hours_spent REAL")
        self._lock = threading.Lock()

    def _sql(self, query: str, params: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._conn.execute(query, params).fetchall()

    async def _asql(self, query: str, params: tuple = ()) -> list[tuple]:
        return await asyncio.to_thread(self._sql, query, params)

    def _many(self, query: str, rows: list[tuple]) -> None:
        """Plusieurs écritures dans UNE transaction (bien plus rapide, et ménage la carte SD)."""
        if not rows:
            return
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.executemany(query, rows)
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _save_data(self, rows: list[tuple[str, dict]]) -> None:
        """Réécrit le JSON de plusieurs annonces : [(uid, données), ...]."""
        self._many("UPDATE seen SET data = ? WHERE uid = ?", [(_dumps(data), uid) for uid, data in rows])

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    async def unseen(self, uids: list[str]) -> set[str]:
        """Parmi `uids`, ceux qui ne sont pas encore en base."""
        if not uids:
            return set()
        rows = await self._asql(f"SELECT uid FROM seen WHERE uid IN ({_marks(len(uids))})", tuple(uids))
        return set(uids) - {uid for (uid,) in rows}

    async def remember(self, ad: Ad, status: str, notified: bool = False, reason: str | None = None,
                       fingerprint: str | None = None) -> None:
        """Enregistre une annonce traitée (favori / masquée conservés si elle l'était déjà)."""
        await self.remember_many([(ad, status, notified, reason, fingerprint)])

    async def remember_many(self, rows: Sequence[tuple[Ad, str, bool, str | None, str | None]],
                            criteria: str | None = None) -> None:
        """Plusieurs annonces d'un coup, en une transaction : [(annonce, statut, notifiée, raison, empreinte)].
        `criteria` : critères appliqués ; une annonce écartée n'est réexaminée que s'ils changent."""
        if rows:
            await asyncio.to_thread(self._remember, rows, criteria)

    def _remember(self, rows: Sequence[tuple[Ad, str, bool, str | None, str | None]], criteria: str | None) -> None:
        now = _stamp()
        uids = tuple(ad.uid for ad, *_ in rows)
        known = dict(self._sql(f"SELECT uid, data FROM seen WHERE uid IN ({_marks(len(uids))})", uids))
        values = []
        for ad, status, notified, reason, fingerprint in rows:
            data, old = ad.to_dict(), json.loads(known.get(ad.uid) or "{}")
            data.update({key: old[key] for key in KEPT_DATA if key in old})
            if old.get("image") and not data.get("image"):
                data["image"] = old["image"]
            values.append((ad.uid, ad.source, status, ad.score if ad.analysis else None, int(notified), now, now,
                           _dumps(data), reason, fingerprint, criteria))
        self._many(
            "INSERT INTO seen (uid, site, status, score, notified, seen_at, first_seen, data, reason, fingerprint, "
            "criteria) VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(uid) DO UPDATE SET site = excluded.site, "
            "status = excluded.status, score = excluded.score, notified = excluded.notified, "
            "seen_at = excluded.seen_at, first_seen = COALESCE(first_seen, seen_at), data = excluded.data, "
            "reason = excluded.reason, fingerprint = excluded.fingerprint, criteria = CASE "
            "WHEN excluded.criteria IS NULL OR instr(COALESCE(criteria, ''), excluded.criteria) > 0 THEN criteria "
            "ELSE substr(COALESCE(criteria, '') || ' ' || excluded.criteria, -180) END",  # les 20 dernières
            values)

    def count_failures(self, uids: list[str]) -> dict[str, int]:
        """Ajoute un échec d'analyse IA à chaque annonce ; renvoie le nombre d'échecs de chacune."""
        if not uids:
            return {}
        self._many("INSERT INTO ai_failures (uid, count, last_at) VALUES (?, 1, ?) "
                   "ON CONFLICT(uid) DO UPDATE SET count = count + 1, last_at = excluded.last_at",
                   [(uid, _stamp()) for uid in uids])
        rows = self._sql(f"SELECT uid, count FROM ai_failures WHERE uid IN ({_marks(len(uids))})", tuple(uids))
        return dict(rows)

    async def rejected_among(self, uids: list[str]) -> set[str]:
        """Parmi `uids`, ceux déjà vus mais écartés par le filtre (à réévaluer si les critères changent)."""
        if not uids:
            return set()
        rows = await self._asql(f"SELECT uid FROM seen WHERE status = 'rejected' AND uid IN ({_marks(len(uids))})",
                                tuple(uids))
        return {uid for (uid,) in rows}

    async def rejected_to_recheck(self, listed: Iterable[Ad], criteria: str) -> set[str]:
        """Annonces écartées qui méritent un nouvel examen : jamais vues avec ces critères (réglages changés, écartée
        par une recherche ponctuelle…), dont le prix a baissé, ou dont le vendeur a changé le titre
        (« RÉSERVÉ ThinkPad T480 » redevenu « ThinkPad T480 »)."""
        ads = {ad.uid: ad for ad in listed}
        if not ads:
            return set()
        rows = await self._asql(
            "SELECT uid, COALESCE(criteria, ''), json_extract(data, '$.price'), json_extract(data, '$.title') "
            f"FROM seen WHERE status = 'rejected' AND uid IN ({_marks(len(ads))})", tuple(ads))
        due = set()
        for uid, already, old_price, old_title in rows:
            ad = ads[uid]
            cheaper = ad.price is not None and old_price is not None and ad.price < old_price
            if criteria not in already or cheaper or normalize(ad.title) != normalize(old_title or ad.title):
                due.add(uid)
        return due

    def by_uids(self, uids: Iterable[str]) -> list[dict]:
        """Annonces précises (format de `search`), ex. les résultats d'une recherche ponctuelle."""
        wanted = tuple(uids)
        if not wanted:
            return []
        return [_item(row) for row in
                self._sql(f"SELECT {ITEM_COLUMNS} FROM seen WHERE uid IN ({_marks(len(wanted))})", wanted)]

    async def duplicate_of(self, fingerprint: str, site: str, days: int = 14, title: str | None = None) -> str | None:
        """Site où la même annonce a déjà été retenue récemment : même modèle, même prix, et même titre à peu de choses
        près s'il est donné. Deux T480 à 150 € n'ont rien d'un doublon ; et la copie d'une annonce écartée ailleurs
        (trop loin, sans envoi…) reste intéressante."""
        rows = await self._asql(
            "SELECT site, json_extract(data, '$.title') FROM seen "
            "WHERE fingerprint = ? AND site != ? AND seen_at >= ? AND status = 'analyzed'",
            (fingerprint, site, _stamp(-timedelta(days=days))))
        return next((where for where, other in rows if title is None or same_title(title, other or "")), None)

    def tastes(self) -> Tastes:
        """Goûts appris de vos favoris, achats et annonces masquées. Une masquée trop chère ou mal notée (moins de 5/10)
        ne compte pas : c'est son prix ou sa panne qui déplaisait."""
        marked = self._sql(
            "SELECT json_extract(data, '$.title'), json_extract(data, '$.category'), "
            "json_extract(data, '$.analysis.type_affaire'), favorite FROM seen "
            "WHERE favorite = 1 OR (hidden = 1 AND score >= 5)")
        choices = [(title or "", category, kind, 1.0, bool(kept)) for title, category, kind, kept in marked]
        choices += [(title or "", category, None, 2.0, True)  # un achat dit deux fois plus qu'un favori
                    for title, category in self._sql("SELECT title, category FROM purchases")]
        return Tastes.learn(choices)

    def mark(self, uid: str, **marks: bool | None) -> bool:
        """Favori (`favorite`), masquée (`hidden`), passée en revue (`reviewed`) ; False si l'annonce est inconnue."""
        if not self._sql("SELECT 1 FROM seen WHERE uid = ?", (uid,)):
            return False
        for column in ("favorite", "hidden", "reviewed"):
            if marks.get(column) is not None:
                self._sql(f"UPDATE seen SET {column} = ? WHERE uid = ?", (int(bool(marks[column])), uid))
        return True

    # --- messages en attente, petits états --------------------------------------------
    def keep_message(self, channel: str, payload: dict) -> None:
        self._sql("INSERT INTO outbox (channel, payload, added_at) VALUES (?, ?, ?)",
                  (channel, _dumps(payload), _stamp()))

    def waiting_messages(self, max_hours: float) -> list[tuple[int, str, dict, str]]:
        """(numéro, canal, message, date) des messages en attente, dans l'ordre ; les trop vieux sont abandonnés."""
        self._sql("DELETE FROM outbox WHERE added_at < ?", (_stamp(-timedelta(hours=max_hours)),))
        return [(number, channel, json.loads(payload), added_at) for number, channel, payload, added_at in
                self._sql("SELECT id, channel, payload, added_at FROM outbox ORDER BY id")]

    def drop_message(self, number: int) -> None:
        self._sql("DELETE FROM outbox WHERE id = ?", (number,))

    def meta(self, key: str) -> str:
        rows = self._sql("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0][0] if rows else ""

    def set_meta(self, key: str, value: str) -> None:
        """N'écrit que si la valeur change."""
        if self.meta(key) != value:
            self._sql("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    # --- achats ---------------------------------------------------------------------
    def add_purchase(self, values: dict) -> int:
        fields = ["uid", "url", "source", "category", "model", *PURCHASE_FIELDS]
        values = {"bought_at": _now().date().isoformat(), **values}
        row = [values.get(f) for f in fields]
        with self._lock:
            cur = self._conn.execute(f"INSERT INTO purchases ({', '.join(fields)}) VALUES ({_marks(len(fields))})",
                                     row)
            return cur.lastrowid or 0

    def update_purchase(self, purchase_id: int, values: dict) -> None:
        fields = [f for f in PURCHASE_FIELDS if f in values]
        if fields:
            self._sql(f"UPDATE purchases SET {', '.join(f + ' = ?' for f in fields)} WHERE id = ?",
                      (*[values[f] for f in fields], purchase_id))

    def delete_purchase(self, purchase_id: int) -> None:
        self._sql("DELETE FROM purchases WHERE id = ?", (purchase_id,))
        self._sql("DELETE FROM prices WHERE uid = ?", (f"achat:{purchase_id}",))

    def record_sale(self, purchase_id: int, model: str | None, price: float | None) -> None:
        """Un prix de revente réel est la meilleure donnée de cote qui soit : on l'ajoute aux observations."""
        uid = f"achat:{purchase_id}"
        if model and price:
            self._sql("INSERT OR REPLACE INTO prices (uid, model, price, working, site, seen_at, cap) "
                      "VALUES (?,?,?,1,?,?,0)", (uid, model, price, "vente", _stamp()))
        else:
            self._sql("DELETE FROM prices WHERE uid = ?", (uid,))

    def purchases(self) -> list[dict]:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM purchases ORDER BY bought_at DESC, id DESC")
            names = [d[0] for d in cur.description]
            return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]

    def search(self, status: str | None = None, days: int = 30, limit: int = 2000,
               only: str | None = None) -> list[dict]:
        """Annonces de la période pour l'interface (les filtres fins sont faits dans le navigateur) : les `limit` plus
        récentes de chaque statut et, parmi les notées plus anciennes, celles qui valent le coup (`limit` au plus). Sans
        elles, une très bonne affaire de la semaine passée disparaissait sous des milliers d'annonces sans intérêt.
        `only` : "favorite" ou "hidden" pour ne lire que les favoris / les masquées (vues dédiées)."""
        where, since = self._listed(only), _stamp(-timedelta(days=days))
        rows: dict[str, tuple] = {}
        # Une limite par statut : les écartées, dix fois plus nombreuses, ne chassent pas les annonces notées.
        for wanted in (status,) if status else ("analyzed", "rejected"):
            recent = self._sql(f"SELECT uid, {ITEM_COLUMNS} FROM seen WHERE {where} ORDER BY seen_at DESC LIMIT ?",
                               (since, wanted, limit))
            if wanted == "analyzed" and len(recent) == limit:
                oldest = min(row[5] for row in recent)
                recent += self._sql(f"SELECT uid, {ITEM_COLUMNS} FROM seen WHERE {where} AND seen_at <= ? "
                                    f"AND {WORTH_SEEING} ORDER BY score DESC, seen_at DESC LIMIT ?",
                                    (since, wanted, oldest, limit))
            rows.update((row[0], row[1:]) for row in recent)
        return sorted(map(_item, rows.values()), key=lambda ad: ad["seen_at"], reverse=True)

    @staticmethod
    def _listed(only: str | None) -> str:
        """Condition (date, statut) des annonces affichables ; `only` : une vue dédiée."""
        extra = f" AND {only} = 1" if only in ("favorite", "hidden") else ""  # nom de colonne : deux valeurs fixes
        return "seen_at >= ? AND status = ?" + extra

    def count_ads(self, status: str | None = None, days: int = 30, only: str | None = None) -> int:
        """Nombre d'annonces de la période, y compris celles que `search` laisse de côté."""
        since = _stamp(-timedelta(days=days))
        return sum(self._sql(f"SELECT COUNT(*) FROM seen WHERE {self._listed(only)}", (since, wanted))[0][0]
                   for wanted in ((status,) if status else ("analyzed", "rejected")))

    async def note_searches(self, site: str, queries: Iterable[str]) -> None:
        """Recherches qui viennent d'être lancées sur un site."""
        now = _stamp()
        await asyncio.to_thread(self._many, "INSERT INTO searches (site, query, since, last_at) VALUES (?,?,?,?) "
                                "ON CONFLICT(site, query) DO UPDATE SET last_at = excluded.last_at",
                                [(site, query, now, now) for query in queries])

    def found_by_search(self, days: int = 30) -> list[tuple[str, str, int, str]]:
        """(site, recherche, annonces trouvées, comptées depuis) de chaque recherche lancée depuis `days` jours."""
        start = _stamp(-timedelta(days=days))
        found = {(site, query): count for site, query, count in self._sql(
            "SELECT site, json_extract(data, '$.query'), COUNT(*) FROM seen WHERE seen_at >= ? GROUP BY 1, 2",
            (start,))}
        return [(site, query, found.get((site, query), 0), max(since, start)) for site, query, since in
                self._sql("SELECT site, query, since FROM searches WHERE last_at >= ?", (start,))]

    def ad_data(self, uid: str) -> dict | None:
        rows = self._sql("SELECT data FROM seen WHERE uid = ?", (uid,))
        return json.loads(rows[0][0] or "{}") if rows else None

    def set_image(self, uid: str, image: str | None) -> None:
        """Mémorise la photo d'une annonce (aperçu du lien) ; "" = aucune trouvée (nouvel essai plus tard)."""
        data = self.ad_data(uid)
        if data is not None:
            data["image"] = image or ""
            data["image_checked_at"] = _stamp()
            self._save_data([(uid, data)])

    def record_price_drops(self, prices: dict[str, float], min_drop: float,
                           reprice: Callable[[dict], dict | None] | None = None) -> list[dict]:
        """Prix du jour des annonces déjà vues, à la baisse comme à la hausse ; renvoie les baisses à signaler :
        {uid, title, status, score, margin, from, to, pct, favorite, hidden}.

        Une baisse compte à partir de `min_drop` € ou de 10 % (3 € au moins), cumulée depuis le dernier prix signalé :
        trois petites baisses de 5 € finissent par alerter. `reprice` : recalcule l'analyse au nouveau prix."""
        if not prices:
            return []
        rows = self._sql("SELECT uid, data, status, score, favorite, hidden FROM seen "
                         f"WHERE uid IN ({_marks(len(prices))})", tuple(prices))
        drops, updates = [], []
        for uid, data, status, score, favorite, hidden in rows:
            ad = json.loads(data or "{}")
            old, new = ad.get("price"), prices[uid]
            if old is None or new is None or abs(new - old) < 0.01:
                continue
            ref = ad.get("price_ref") or old
            fall, shown = ref - new, ad.get("price_drop")
            notable = fall >= min_drop or fall >= max(3, 0.10 * ref)
            ad["price"] = new
            if ad.get("total_price") is not None:
                ad["total_price"] = round(new + (ad.get("shipping") or 0), 2)
            ad["price_ref"] = new if notable or new > ref else ref
            if notable:
                ad["price_drop"] = {"from": max(ref, (shown or {}).get("from") or 0), "to": new, "at": _stamp()}
            elif shown and new < shown["from"]:
                ad["price_drop"] = {**shown, "to": new}
            else:
                ad.pop("price_drop", None)  # remontée au prix d'avant
            if reprice and (analysis := reprice(ad)):
                ad["analysis"], score = analysis, analysis.get("score_rentabilite", score)
            updates.append((_dumps(ad), score, uid))
            if notable:
                drops.append({"uid": uid, "title": ad.get("title", ""), "status": status, "score": score,
                              "favorite": bool(favorite), "hidden": bool(hidden),
                              "url": ad.get("url", ""), "from": ref, "to": new, "pct": round(100 * fall / ref),
                              "margin": (ad.get("analysis") or {}).get("marge_nette_estimee")})
        self._many("UPDATE seen SET data = ?, score = ? WHERE uid = ?", updates)
        # Déjà passée dans le tri rapide : à revoir, puisque son prix a baissé (masquée : elle le reste).
        self._many("UPDATE seen SET reviewed = 0 WHERE uid = ?", [(drop["uid"],) for drop in drops])
        return drops

    def set_availability(self, statuses: dict[str, str], checked_at: str) -> None:
        """Résultat d'une vérification : « gone » = annonce disparue (vendue, supprimée) ; « unknown » ignoré."""
        known = {uid: s for uid, s in statuses.items() if s in ("active", "gone")}
        if not known:
            return
        rows = self._sql(f"SELECT uid, data FROM seen WHERE uid IN ({_marks(len(known))})", tuple(known))
        self._save_data([(uid, {**json.loads(data or "{}"), "gone": known[uid] == "gone", "checked_at": checked_at})
                         for uid, data in rows])

    def note_listed(self, statuses: dict[str, str]) -> None:
        """Annonces revues dans la liste d'un site : « gone » (vendue, réservée) ou « active ». N'écrit que les
        changements : presque toutes sont encore en vente."""
        if not statuses:
            return
        rows = self._sql("SELECT uid, COALESCE(json_extract(data, '$.gone'), 0) FROM seen "
                         f"WHERE uid IN ({_marks(len(statuses))})", tuple(statuses))
        changed = {uid: statuses[uid] for uid, gone in rows if bool(gone) != (statuses[uid] == "gone")}
        self.set_availability(changed, _stamp())

    def update_analysis(self, uid: str, analysis: dict) -> None:
        """Remplace l'analyse d'une annonce (ex. recalcul après une baisse de prix), note comprise."""
        data = self.ad_data(uid)
        if data is None:
            return
        data["analysis"] = analysis
        with self._lock:
            self._conn.execute("UPDATE seen SET data = ?, score = ? WHERE uid = ?",
                               (_dumps(data), analysis.get("score_rentabilite"), uid))

    def patch_ad(self, uid: str, patch: dict) -> bool:
        """Fusionne des champs dans l'annonce stockée (ex. résultat d'analyse de marché). False si inconnue."""
        data = self.ad_data(uid)
        if data is None:
            return False
        data.update(patch)
        self._save_data([(uid, data)])
        return True

    async def fill_images(self, images: dict[str, str]) -> None:
        """Ajoute la photo des annonces déjà en base qui n'en ont pas."""
        if not images:
            return
        rows = await self._asql(f"SELECT uid, data FROM seen WHERE uid IN ({_marks(len(images))})", tuple(images))
        updates = []
        for uid, data in rows:
            ad = json.loads(data or "{}")
            if not ad.get("image"):
                updates.append((uid, {**ad, "image": images[uid]}))
        await asyncio.to_thread(self._save_data, updates)

    def ending_soon(self, minutes: float) -> list[dict[str, Any]]:
        """Enchères notées qui se terminent d'ici `minutes` et pas encore rappelées."""
        now = _now()
        rows = self._sql(f"SELECT {ITEM_COLUMNS} FROM seen WHERE status = 'analyzed' "
                         "AND json_extract(data, '$.price_mode') = 'enchere'")
        out = []
        for ad in map(_item, rows):
            with contextlib.suppress(ValueError, TypeError):  # fin inconnue
                end = datetime.fromisoformat(str(ad.get("ends_at")).replace("Z", "+00:00"))
                if not ad.get("reminded") and now <= end <= now + timedelta(minutes=minutes):
                    out.append(ad)
        return out

    def mark_reminded(self, uid: str) -> None:
        self.patch_ad(uid, {"reminded": True})

    def stats(self, days: int = 30, prepare=None) -> dict:
        """Bilan pour le tableau de bord : totaux, catégories, activité par jour (annonces notées).
        `prepare(annonces)` : mêmes corrections qu'à l'affichage de la liste (prudence des anciennes notes),
        pour que le bilan et les fiches donnent les mêmes marges."""
        since = _stamp(-timedelta(days=days))
        rows = self._sql("SELECT data, score, seen_at FROM seen WHERE status = 'analyzed' AND seen_at >= ?", (since,))
        items = [{**json.loads(data or "{}"), "score": score, "seen_at": seen_at} for data, score, seen_at in rows]
        if prepare:
            prepare(items)
        by_cat: dict[str, dict] = {}
        by_day: dict[str, int] = {}
        margins, scores = [], []
        for ad in items:
            score, seen_at = ad.get("score"), ad["seen_at"]
            cat = ad.get("category") or "Autre"
            margin = (ad.get("analysis") or {}).get("marge_nette_estimee")
            entry = by_cat.setdefault(cat, {"count": 0, "margins": [], "scores": []})
            entry["count"] += 1
            if margin is not None:
                entry["margins"].append(margin)
                margins.append(margin)
            if score is not None:
                entry["scores"].append(score)
                scores.append(score)
            by_day[seen_at[:10]] = by_day.get(seen_at[:10], 0) + 1
        categories = sorted(
            [{"name": c, "count": e["count"],
              "avg_margin": round(statistics.mean(e["margins"])) if e["margins"] else None,
              "avg_score": round(statistics.mean(e["scores"]), 1) if e["scores"] else None} for c, e in by_cat.items()],
            key=lambda x: (x["avg_margin"] is not None, x["avg_margin"] or 0, x["count"]), reverse=True)
        activity = [{"date": d, "prix": n} for d, n in sorted(by_day.items())]
        return {"days": days, "total": len(rows), "avg_margin": round(statistics.mean(margins)) if margins else None,
                "avg_score": round(statistics.mean(scores), 1) if scores else None,
                "best_margin": round(max(margins)) if margins else None,
                "categories": categories, "activity": activity}

    def analyzed_since(self, hours: int) -> list[Ad]:
        """Annonces notées par Claude ces dernières `hours` heures (meilleures d'abord)."""
        since = _stamp(-timedelta(hours=hours))
        rows = self._sql("SELECT data FROM seen WHERE status = 'analyzed' AND seen_at >= ? ORDER BY score DESC",
                         (since,))
        return [Ad.from_dict(json.loads(data)) for (data,) in rows]

    async def forget_older_than(self, days: int) -> None:
        """Oublie les vieilles annonces (sauf les favoris). Les prix vus, quelques octets chacun, restent un an : le
        graphique de la cote couvre 12 mois. Ceux de vos ventes ne sont jamais oubliés."""
        limit = _stamp(-timedelta(days=days))
        await self._asql("DELETE FROM seen WHERE seen_at < ? AND favorite = 0", (limit,))
        await self._asql("DELETE FROM prices WHERE seen_at < ? AND site != 'vente'",
                         (_stamp(-timedelta(days=max(days, PRICE_DAYS))),))
        await self._asql("DELETE FROM ai_failures WHERE last_at < ?", (limit,))
        await self._asql("DELETE FROM searches WHERE last_at < ?", (limit,))

    def reset(self) -> None:
        self._sql("DELETE FROM seen")
        self._sql("DELETE FROM searches")  # ce que rapporte chaque recherche se compte à nouveau

    async def paused_until(self, site: str) -> datetime | None:
        rows = await self._asql("SELECT paused_until FROM sites WHERE name = ?", (site,))
        until = datetime.fromisoformat(rows[0][0]) if rows and rows[0][0] else None
        return until if until and until > _now() else None

    async def pause(self, site: str, hours: float, reason: str) -> datetime:
        until = _now() + timedelta(hours=hours)
        await self._asql("INSERT INTO sites (name, paused_until, last_error) VALUES (?, ?, ?) "
                         "ON CONFLICT(name) DO UPDATE SET paused_until = excluded.paused_until, "
                         "last_error = excluded.last_error", (site, until.isoformat(timespec="seconds"), reason))
        return until

    def unpause(self, site: str) -> None:
        """Lève la pause d'un site (après avoir validé soi-même une vérification, par exemple)."""
        self._sql("UPDATE sites SET paused_until = NULL WHERE name = ?", (site,))

    async def record_site_ok(self, site: str, count: int) -> None:
        """Dernière récolte réussie d'un site (pour l'indicateur de santé)."""
        now = _stamp()
        await self._asql("INSERT INTO sites (name, last_ok, last_count, last_error) VALUES (?, ?, ?, NULL) "
                         "ON CONFLICT(name) DO UPDATE SET last_ok = excluded.last_ok, "
                         "last_count = excluded.last_count, last_error = NULL", (site, now, int(count)))

    async def record_site_error(self, site: str, reason: str) -> None:
        """Dernier passage en échec : montré jusqu'à la prochaine récolte réussie."""
        await self._asql("INSERT INTO sites (name, last_error) VALUES (?, ?) "
                         "ON CONFLICT(name) DO UPDATE SET last_error = excluded.last_error", (site, reason))

    def site_health(self) -> dict:
        rows = self._sql("SELECT name, last_ok, last_count, last_error, paused_until FROM sites")
        return {name: {"last_ok": ok, "last_count": count, "last_error": err, "paused_until": paused}
                for name, ok, count, err, paused in rows}

    # --- cote du marché -----------------------------------------------------------
    _SAVE_PRICE = (
        "INSERT INTO prices (uid, model, price, working, site, cap, seen_at) VALUES (?,?,?,?,?,?,?) "
        # Annonce revue : prix du jour, date de la première fois (une annonce invendue ne pèse pas plus lourd).
        # Une panne découverte dans la description reste connue ; trouvée aussi sans plafond → sans plafond.
        "ON CONFLICT(uid) DO UPDATE SET model = excluded.model, price = excluded.price, "
        "working = MIN(working, excluded.working), cap = CASE WHEN cap = 0 OR excluded.cap = 0 THEN 0 "
        "WHEN cap IS NULL OR excluded.cap IS NULL THEN COALESCE(excluded.cap, cap) ELSE MAX(cap, excluded.cap) END")

    async def record_prices(self, rows: list[tuple]) -> None:
        """(uid, modèle, prix, en état de marche, site[, plafond de la recherche]), une ligne par annonce."""
        now = _stamp()
        await asyncio.to_thread(self._many, self._SAVE_PRICE, [((*row, None)[:6] + (now,)) for row in rows])

    def index_version(self) -> int:
        """Version des règles de reconnaissance avec lesquelles les prix ont été enregistrés."""
        return int(self._sql("PRAGMA user_version")[0][0])

    def all_ads(self) -> list[tuple[str, dict]]:
        """(vue le, annonce) de toutes les annonces en base."""
        return [(seen_at, json.loads(data or "{}")) for seen_at, data in
                self._sql("SELECT seen_at, data FROM seen WHERE data IS NOT NULL")]

    def rebuild_prices(self, rows: list[tuple], version: int) -> None:
        """Remplace les prix des annonces en base (ceux de vos ventes et des annonces oubliées sont gardés)."""
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                self._conn.execute("DELETE FROM prices WHERE uid IN (SELECT uid FROM seen)")
                self._conn.executemany(self._SAVE_PRICE, rows)
                self._conn.execute(f"PRAGMA user_version = {int(version)}")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    async def price_rows(self, model: str, days: int) -> list[tuple[float, float | None]]:
        """(prix, plafond de la recherche) des annonces en état de marche d'un modèle."""
        rows = await self._asql("SELECT price, cap FROM prices WHERE model = ? AND working = 1 AND seen_at >= ?",
                                (model, _stamp(-timedelta(days=days))))
        return [(price, cap) for price, cap in rows]

    def price_history(self, model: str, months: int = 12) -> list[tuple[str, float, float | None]]:
        """(mois, prix, plafond de la recherche) des annonces en état de marche d'un modèle (graphe de cote)."""
        since = _stamp(-timedelta(days=30 * months))
        rows = self._sql("SELECT substr(seen_at, 1, 7), price, cap FROM prices "
                         "WHERE model = ? AND working = 1 AND seen_at >= ?", (model, since))
        return [(month, price, cap) for month, price, cap in rows]

    async def market_sample(self, model: str, max_age_days: int) -> list[float] | None:
        since = _stamp(-timedelta(days=max_age_days))
        rows = await self._asql("SELECT prices FROM market_samples WHERE model = ? AND updated_at >= ?", (model, since))
        return json.loads(rows[0][0]) if rows else None

    async def save_market_sample(self, model: str, prices: list[float]) -> None:
        await self._asql("INSERT OR REPLACE INTO market_samples (model, prices, updated_at) VALUES (?,?,?)",
                         (model, json.dumps(prices), _stamp()))

    async def add_cost(self, usd: float) -> None:
        await self._asql("INSERT INTO costs (day, usd) VALUES (?, ?) "
                         "ON CONFLICT(day) DO UPDATE SET usd = usd + excluded.usd", (_now().date().isoformat(), usd))

    async def cost_today(self) -> float:
        rows = await self._asql("SELECT usd FROM costs WHERE day = ?", (_now().date().isoformat(),))
        return rows[0][0] if rows else 0.0
