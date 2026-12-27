"""Sauvegardes : une archive ZIP de la base (annonces, favoris, achats, prix vus) et de config.yaml, jamais de .env.

À la demande depuis l'interface (Réglages → Fonctionnement), et toute seule une fois par jour dans data/backups, où les
7 dernières sont gardées. Les deux se restaurent de la même façon."""

from __future__ import annotations

import io
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import IO

from ruamel.yaml import YAML

from .config import config_file, data_dir, write_text

CONFIG, BASE = "config.yaml", "dealsniper.db"
KEPT = 7  # sauvegardes automatiques gardées


class BadBackup(ValueError):
    """Archive illisible, ou qui ne contient pas une sauvegarde de Deal Sniper."""


def _copy(source: Path, target: Path) -> None:
    """Copie d'une base par l'API de SQLite : juste même si quelqu'un écrit au même moment, journal WAL compris (sous
    Windows, un simple remplacement de fichier échouerait tant que l'interface a la base ouverte)."""
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


def write(target: str | Path | IO[bytes]) -> None:
    """Écrit l'archive dans un fichier ou en mémoire."""
    base = data_dir() / BASE
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        if config_file().exists():
            archive.write(config_file(), arcname=CONFIG)
        if base.exists():
            with tempfile.TemporaryDirectory() as tmp:
                snapshot = Path(tmp) / BASE
                _copy(base, snapshot)
                archive.write(snapshot, arcname=BASE)


def daily(now: datetime | None = None) -> Path | None:
    """Sauvegarde du jour, si elle n'est pas déjà faite ; None sinon."""
    folder = data_dir() / "backups"
    target = folder / f"dealsniper-{now or datetime.now():%Y-%m-%d}.zip"
    if target.exists() or not (data_dir() / BASE).exists():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:  # jamais d'archive à moitié écrite sous son nom définitif
        partial = Path(tmp) / target.name
        write(partial)
        partial.replace(target)
    for old in sorted(folder.glob("dealsniper-????-??-??.zip"))[:-KEPT]:
        old.unlink(missing_ok=True)
    return target


def _checked_config(archive: zipfile.ZipFile) -> str:
    try:
        text = archive.read(CONFIG).decode("utf-8")
        YAML().load(text)
    except Exception as exc:
        raise BadBackup(f"config.yaml invalide dans l'archive : {exc}") from exc
    return text


def _checked_base(archive: zipfile.ZipFile, folder: Path) -> Path:
    path = folder / BASE
    path.write_bytes(archive.read(BASE))
    try:
        with closing(sqlite3.connect(path)) as conn:
            sound = conn.execute("PRAGMA integrity_check").fetchone()
            tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.DatabaseError as exc:
        raise BadBackup(f"Base dealsniper.db illisible : {exc}") from exc
    if not sound or sound[0] != "ok" or "seen" not in tables:
        raise BadBackup("Base dealsniper.db invalide ou corrompue.")
    return path


def restore(raw: bytes) -> tuple[list[str], list[str]]:
    """Remplace la base et / ou config.yaml par ceux de l'archive, après en avoir gardé une copie datée.
    Renvoie (fichiers restaurés, copies gardées). Tout est vérifié avant de toucher à quoi que ce soit."""
    if not raw:
        raise BadBackup("Aucun fichier ZIP reçu.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as exc:
        raise BadBackup("Archive ZIP invalide.") from exc
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    restored, kept = [], []
    with archive, tempfile.TemporaryDirectory() as tmp:
        names = set(archive.namelist())
        if not names & {CONFIG, BASE}:
            raise BadBackup("L'archive ne contient ni config.yaml ni dealsniper.db.")
        config = _checked_config(archive) if CONFIG in names else None
        base = _checked_base(archive, Path(tmp)) if BASE in names else None
        if config is not None:
            path = config_file()
            if path.exists():
                old = path.with_name(f"config.{stamp}.bak.yaml")
                shutil.copyfile(path, old)
                kept.append(old.name)
            write_text(path, config)
            restored.append(CONFIG)
        if base is not None:
            path = data_dir() / BASE
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                old = path.with_name(f"dealsniper.{stamp}.bak.db")
                _copy(path, old)
                kept.append(old.name)
            _copy(base, path)
            restored.append(BASE)
    return restored, kept
