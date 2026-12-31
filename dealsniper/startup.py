"""Deal Sniper relancé à l'ouverture de la session Windows (facultatif, Réglages → Fonctionnement).

Sans cela, un redémarrage du PC (mise à jour de Windows la nuit, coupure de courant) arrête les boucles jusqu'à ce
qu'on relance l'interface. Un petit fichier dans le dossier « Démarrage » de Windows suffit : c'est lui, et non
config.yaml, qui dit si l'option est active. Le supprimer à la main la coupe.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

LAUNCHER = Path(__file__).resolve().parent.parent / "start_ui.bat"
SUPPORTED = sys.platform == "win32"


def _file() -> Path | None:
    """Fichier de démarrage ; None si l'option n'a pas lieu d'être (pas sous Windows, ou sans start_ui.bat)."""
    folder = os.environ.get("APPDATA")
    if not SUPPORTED or not folder or not LAUNCHER.exists():
        return None
    return Path(folder, "Microsoft", "Windows", "Start Menu", "Programs", "Startup", "DealSniper.bat")


def _script() -> str:
    """Se placer dans le dossier évite de citer son nom à `start`, qui comprend mal « Deal Sniper (1) »."""
    folder = str(LAUNCHER.parent).replace("%", "%%")
    return ("@echo off\r\nchcp 65001 >nul\r\nrem Deal Sniper : Reglages, Fonctionnement, Lancer avec Windows\r\n"
            f'cd /d "{folder}" 2>nul && if exist {LAUNCHER.name} start "" /min .\\{LAUNCHER.name}\r\n')


def enabled() -> bool | None:
    """L'option est-elle active ? None : elle n'a pas lieu d'être ici. Dossier déplacé depuis : non."""
    path = _file()
    if path is None:
        return None
    try:
        return path.read_bytes() == _script().encode()
    except OSError:
        return False


def enable(wanted: bool) -> None:
    path = _file()
    if path is None or wanted == enabled():
        return
    try:
        if wanted:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_script().encode())
        else:
            path.unlink(missing_ok=True)
    except OSError as exc:
        raise OSError(f"« Lancer avec Windows » : votre PC a refusé ({exc.strerror or exc})") from exc
