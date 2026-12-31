"""Boucles sur un PC Windows : pas de mise en veille tant que quelque chose est prévu, reprise après un redémarrage."""

import subprocess
import sys
import time

import pytest

from dealsniper import awake, startup

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="propre à Windows")


@pytest.fixture
def start_file(tmp_path, monkeypatch):
    """Option « Lancer avec Windows » dans des dossiers temporaires, avec un start_ui.bat qui laisse une trace."""
    launcher = tmp_path / "Deal Sniper (1) & été 100%" / "start_ui.bat"
    launcher.parent.mkdir()
    launcher.write_bytes(b'@echo ok> "%~dp0lance.txt"\r\n@exit\r\n')
    monkeypatch.setattr(startup, "SUPPORTED", True)
    monkeypatch.setattr(startup, "LAUNCHER", launcher)
    return tmp_path / "AppData" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "DealSniper.bat"


def test_start_with_windows_is_one_file(start_file, tmp_path, monkeypatch):
    assert startup.enabled() is False
    startup.enable(False)
    assert not start_file.parent.exists()  # rien d'écrit tant qu'on ne l'a pas demandé
    startup.enable(True)
    assert startup.enabled() is True and "100%%" in start_file.read_text(encoding="utf-8")
    startup.enable(False)
    assert startup.enabled() is False and not start_file.exists()

    startup.enable(True)
    moved = tmp_path / "ailleurs" / "start_ui.bat"  # dossier déplacé : l'ancien fichier ne vaut plus rien
    moved.parent.mkdir()
    moved.touch()
    monkeypatch.setattr(startup, "LAUNCHER", moved)
    assert startup.enabled() is False
    startup.enable(True)
    assert startup.enabled() is True
    moved.unlink()                         # pas de start_ui.bat (Docker, serveur) : rien à proposer
    assert startup.enabled() is None


def test_refusal_by_the_pc_is_said_plainly(start_file, monkeypatch):
    start_file.parent.parent.mkdir(parents=True)
    start_file.parent.write_text("pas un dossier")
    with pytest.raises(OSError, match="« Lancer avec Windows » : votre PC a refusé"):
        startup.enable(True)


@on_windows
def test_windows_starts_it_whatever_the_folder_name(start_file):
    startup.enable(True)
    subprocess.run(["cmd", "/c", str(start_file)], check=True, timeout=30)
    trace, start = startup.LAUNCHER.with_name("lance.txt"), time.time()
    while not trace.exists() and time.time() - start < 20:
        time.sleep(0.1)
    assert trace.exists()


@on_windows
def test_windows_holds_the_request_until_nothing_is_planned():
    import ctypes

    current = ctypes.WinDLL("kernel32").SetThreadExecutionState  # renvoie la demande en cours du fil d'exécution
    current.argtypes, current.restype = [ctypes.c_uint], ctypes.c_uint
    said = awake.keep_awake(True)
    assert (said, bool(current(awake.CONTINUOUS) & awake.SYSTEM_REQUIRED)) in {("oui", True), ("batterie", False)}
    assert awake.keep_awake(True) == said
    assert awake.keep_awake(False) == "" and not current(awake.CONTINUOUS) & awake.SYSTEM_REQUIRED


@pytest.mark.skipif(sys.platform == "win32", reason="ailleurs que sous Windows")
def test_nothing_to_do_elsewhere():
    assert awake.keep_awake(True) == awake.keep_awake(False) == "" and startup.enabled() is None
