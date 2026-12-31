"""PC gardé éveillé tant qu'une boucle, un passage automatique ou un passage en cours en a besoin.

Windows se met en veille après quelques minutes sans clavier ni souris : les recherches en boucle s'arrêtaient alors
sans rien dire. La demande faite ici est celle d'un lecteur vidéo : l'écran peut s'éteindre, la veille choisie à la main
marche toujours, et tout redevient normal dès que plus rien n'est prévu ou que Deal Sniper est fermé. Rien sur batterie
(elle se viderait), ni ailleurs que sous Windows : un serveur ne se met pas en veille.
"""

from __future__ import annotations

import sys
from typing import Any

SUPPORTED = sys.platform == "win32"
CONTINUOUS, SYSTEM_REQUIRED = 0x8000_0000, 0x0000_0001  # ES_CONTINUOUS, ES_SYSTEM_REQUIRED


def allowed(config: dict[str, Any]) -> bool:
    """Réglage « Garder le PC éveillé » (oui, sauf refus)."""
    return (config.get("schedule") or {}).get("keep_awake") is not False


def keep_awake(wanted: bool) -> str:
    """À rappeler régulièrement, toujours depuis le même fil d'exécution (Windows lui attribue la demande). Renvoie
    « oui » (PC gardé éveillé), « batterie » (débranché : il peut se mettre en veille) ou « » (rien à signaler)."""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    class PowerStatus(ctypes.Structure):
        _fields_ = [("line", wintypes.BYTE), ("flag", wintypes.BYTE), ("percent", wintypes.BYTE),
                    ("saver", wintypes.BYTE), ("left", wintypes.DWORD), ("full", wintypes.DWORD)]

    kernel, power = ctypes.WinDLL("kernel32"), PowerStatus()
    kernel.SetThreadExecutionState.argtypes = [wintypes.DWORD]
    kernel.SetThreadExecutionState.restype = wintypes.DWORD
    unplugged = bool(kernel.GetSystemPowerStatus(ctypes.byref(power))) and power.line == 0
    done = kernel.SetThreadExecutionState(CONTINUOUS | (SYSTEM_REQUIRED if wanted and not unplugged else 0))
    if not wanted:
        return ""
    return "batterie" if unplugged else "oui" if done else ""
