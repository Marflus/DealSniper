import asyncio
import os
import shutil
import socket
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dealsniper import progress  # noqa: E402
from dealsniper.config import SECRET_KEYS, data_dir, load_config  # noqa: E402
from dealsniper.db import Database  # noqa: E402
from dealsniper.engine import CANCEL  # noqa: E402
from dealsniper.models import Ad  # noqa: E402
from dealsniper.web.app import create_app  # noqa: E402

TEST_CONFIG = Path(__file__).with_name("config_test.yaml")


def no_browser(exc: Exception) -> None:
    """Navigateur absent : le test est ignoré sur un PC, mais jamais sur GitHub (un oubli passerait inaperçu)."""
    if os.getenv("CI"):
        raise exc
    pytest.skip(f"navigateur indisponible : {str(exc).splitlines()[0]}")


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    """Aucun test ne contacte un vrai site (ni eBay, ni la carte des communes, ni Telegram)."""
    lookup = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        if host not in (None, "127.0.0.1", "::1", "localhost"):
            raise socket.gaierror(f"pas d'Internet pendant les tests ({host})")
        return lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_only)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Base SQLite temporaire, aucun canal de notification réel, pas d'attente."""
    monkeypatch.setenv("DEALSNIPER_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DEALSNIPER_CONFIG", str(TEST_CONFIG))
    monkeypatch.setenv("DEALSNIPER_ENV", str(tmp_path / ".env"))  # jamais le vrai fichier de clés
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))      # ni le vrai dossier « Démarrage » de Windows
    for key in SECRET_KEYS:
        monkeypatch.setenv(key, "")  # valeur d'avant retenue : une clé écrite par un test disparaît avec lui
        monkeypatch.delenv(key)
    monkeypatch.setattr("dealsniper.notifier._pause", lambda s: None)
    CANCEL.clear()  # un test a pu cliquer sur « Annuler »
    monkeypatch.setattr(progress, "current", progress.Progress())


@pytest.fixture
def config():
    cfg = load_config(TEST_CONFIG)
    cfg["network"]["detail_delay"] = [0, 0]
    return cfg


@pytest.fixture
def client(tmp_path, monkeypatch, config):
    """Interface de test : config.yaml modifiable (copie) et deux annonces en base."""
    source = os.environ["DEALSNIPER_CONFIG"]
    path = tmp_path / "config.yaml"
    shutil.copy(source, path)
    monkeypatch.setenv("DEALSNIPER_CONFIG", str(path))

    async def seed():
        db = Database(data_dir() / "dealsniper.db")
        good = Ad(title="ThinkPad T480 sans SSD", url="https://www.ebay.fr/itm/100000000001", source="ebay", price=90,
                  category="PC portables pros", analysis={"score_rentabilite": 8, "marge_nette_estimee": 80,
                                                   "valeur_revente_estimee": 200, "cout_piece_estime": 20})
        bad = Ad(title="Canapé", url="https://www.ebay.fr/itm/100000000002", source="ebay", price=50)
        await db.remember(good, "analyzed", notified=True)
        await db.remember(bad, "rejected", reason="hors catégorie")
        db.close()

    asyncio.run(seed())
    return create_app().test_client(), path
