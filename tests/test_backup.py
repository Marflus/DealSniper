"""Sauvegardes, mémoire des prix, fichiers de réglages : rien d'important ne se perd."""

import asyncio
import os
import sqlite3
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from dealsniper import backup
from dealsniper.config import data_dir, write_text
from dealsniper.db import Database, _stamp


def database():
    return Database(data_dir() / "dealsniper.db")


def test_one_backup_a_day_and_the_last_seven_kept(client):
    start = datetime(2026, 12, 1, 9)
    assert backup.daily(start).name == "dealsniper-2026-12-01.zip"
    assert backup.daily(start + timedelta(hours=8)) is None  # déjà faite aujourd'hui
    for day in range(1, 10):
        backup.daily(start + timedelta(days=day))
    folder = data_dir() / "backups"
    assert sorted(p.name for p in folder.iterdir()) == [f"dealsniper-2026-12-{d:02d}.zip" for d in range(4, 11)]


def test_automatic_backup_can_be_restored_from_the_interface(client):
    c, config_path = client
    archive = backup.daily()
    with zipfile.ZipFile(archive) as content:
        assert set(content.namelist()) == {"config.yaml", "dealsniper.db"}  # jamais .env
    with database() as db:
        db.reset()
    config_path.write_text("searches: []\n", encoding="utf-8")
    assert c.get("/api/ads").get_json()["ads"] == []
    answer = c.post("/api/restore", data=archive.read_bytes(), content_type="application/zip").get_json()
    assert answer["ok"] and set(answer["restored"]) == {"config.yaml", "dealsniper.db"} and len(answer["backups"]) == 2
    assert len(c.get("/api/ads").get_json()["ads"]) == 2 and "categories:" in config_path.read_text(encoding="utf-8")


def test_no_backup_of_a_missing_base():
    assert backup.daily() is None and not (data_dir() / "backups").exists()


@pytest.mark.parametrize("raw, message", [(b"", "Aucun fichier"), (b"pas un zip", "invalide")])
def test_unreadable_archive(raw, message):
    with pytest.raises(backup.BadBackup, match=message):
        backup.restore(raw)


def test_damaged_base_is_refused_before_anything_changes(client, tmp_path):
    _, config_path = client
    before = config_path.read_text(encoding="utf-8")
    path = tmp_path / "abimee.zip"
    with zipfile.ZipFile(path, "w") as content:
        content.writestr("config.yaml", "searches: []\n")
        content.writestr("dealsniper.db", b"pas une base")
    with pytest.raises(backup.BadBackup, match="dealsniper.db"):
        backup.restore(path.read_bytes())
    assert config_path.read_text(encoding="utf-8") == before


def test_prices_outlive_ads_and_real_sales_stay_forever(tmp_path):
    async def go():
        with Database(tmp_path / "prix.db") as db:
            await db.record_prices([("a", "thinkpad t480", 200, 1, "ebay"), ("b", "thinkpad t480", 180, 1, "ebay"),
                                    ("achat:1", "thinkpad t480", 210, 1, "vente")])
            for uid, days in (("a", 100), ("b", 400), ("achat:1", 900)):
                db._sql("UPDATE prices SET seen_at = ? WHERE uid = ?", (_stamp(-timedelta(days=days)), uid))
            await db.forget_older_than(90)
            return {uid for (uid,) in db._sql("SELECT uid FROM prices")}

    assert asyncio.run(go()) == {"a", "achat:1"}


def test_settings_file_is_replaced_in_one_go(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("ANCIEN=1\n", encoding="utf-8")
    path.chmod(0o600)
    write_text(path, "NOUVEAU=é\n")
    assert path.read_text(encoding="utf-8") == "NOUVEAU=é\n" and list(tmp_path.iterdir()) == [path]
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600  # toujours lisible par vous seul

    def busy(self, target):
        raise PermissionError("ouvert par un autre programme")

    monkeypatch.setattr(Path, "replace", busy)  # fichier verrouillé sous Windows, ou monté seul dans Docker
    write_text(path, "ENCORE=1\n")
    assert path.read_text(encoding="utf-8") == "ENCORE=1\n" and list(tmp_path.iterdir()) == [path]


def test_full_disk_keeps_the_old_settings(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text("ancien: vrai\n", encoding="utf-8")

    def full(self, *args, **kwargs):
        raise OSError("disque plein")

    monkeypatch.setattr(Path, "write_text", full)
    with pytest.raises(OSError, match="disque plein"):
        write_text(path, "nouveau: vrai\n")
    monkeypatch.undo()
    assert path.read_text(encoding="utf-8") == "ancien: vrai\n" and list(tmp_path.iterdir()) == [path]


def test_base_of_an_older_version_opens_with_the_new_tables(tmp_path):
    path = tmp_path / "ancienne.db"
    with Database(path) as db:
        db._sql("DROP TABLE outbox")
        db._sql("DROP TABLE meta")
    with Database(path) as db:
        db.keep_message("telegram", {"text": "é"})
        db.set_meta("last_pass", "12.5")
        assert db.meta("last_pass") == "12.5" and db.meta("inconnu") == "" and len(db.waiting_messages(1)) == 1
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM outbox").fetchone() == (1,)
