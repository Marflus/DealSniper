"""Sites surveillés.

Pour en ajouter un : copiez `_template.py`, ajoutez-le dans SITE_MODULES,
puis ajoutez un bloc à son nom sous `sites:` dans config.yaml.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
from typing import Any

from .base import Site

log = logging.getLogger(__name__)

# nom dans config.yaml → "module:Classe"
SITE_MODULES = {
    "ebay": "ebay:EbaySite",
    "vinted": "vinted:VintedSite",
    "leboncoin": "leboncoin:LeboncoinSite",
    "facebook": "facebook:FacebookMarketplaceSite",
}


# Sites ignorés au dernier chargement : (nom, raison), affichés dans la progression.
skipped: list[tuple[str, str]] = []
_logged: dict[str, str] = {}  # raison déjà écrite dans le journal : l'interface relit l'état des sites sans arrêt


def _skip(name: str, reason: str) -> None:
    skipped.append((name, reason))
    if _logged.get(name) != reason:
        _logged[name] = reason
        log.warning("Site %s ignoré : %s.", name, reason)


def _load_class(name: str) -> type[Site] | None:
    """Importe la classe d'un site ; un site dont une dépendance manque est ignoré sans bloquer les autres."""
    module, cls = SITE_MODULES[name].split(":")
    try:
        return getattr(importlib.import_module(f".{module}", __name__), cls)
    except ImportError as exc:
        _skip(name, f"module Python manquant ({exc.name or exc})")
        return None


def merge_searches(common: list[dict], own: list[dict], uses_condition: bool) -> list[dict]:
    """Recherches communes + recherches propres au site, sans doublon.

    Un site qui ne sait pas filtrer l'état (Vinted, Leboncoin…) ignore `condition` :
    « ps5 pour pièces ≤ 200 € » et « ps5 occasion ≤ 260 € » y deviennent une seule recherche « ps5 ≤ 260 € ».
    """
    merged: dict[tuple, dict] = {}
    for search in [*common, *own]:
        search = dict(search)
        query = str(search.get("query") or "").strip()
        if not query:
            continue
        if not uses_condition:
            search.pop("condition", None)
        key = (query.lower(), search.get("condition")) if uses_condition else (query.lower(),)
        previous = merged.get(key)
        if previous and not uses_condition:
            caps = [s["max_price"] for s in (previous, search) if s.get("max_price") is not None]
            search = {**previous, **search, "max_price": max(caps, default=None)}  # le plus large des deux
            if len(caps) < 2:
                search.pop("max_price")  # l'une des deux est sans plafond
        merged[key] = search
    return list(merged.values())


def _needs_missing_screen(cfg: dict[str, Any]) -> bool:
    """Le site ouvre une fenêtre (headless: false), mais ce serveur Linux n'a pas de bureau (Docker, SSH)."""
    window = cfg.get("headless") is False and (cfg.get("backend") or "browser") == "browser"
    return window and sys.platform == "linux" and not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY"))


def switched_off(config: dict[str, Any], name: str) -> bool:
    """Site laissé de côté par choix (désactivé, décoché pour une recherche) : rien à réparer."""
    return not (config["sites"].get(name) or {}).get("enabled", True)


def load_sites(config: dict[str, Any]) -> list[Site]:
    """Sites activés dans config.yaml et correctement configurés."""
    sites = []
    skipped.clear()
    common = config.get("searches") or []
    for name in SITE_MODULES:  # connecteur fourni mais sans bloc dans config.yaml : on le dit
        if name not in config["sites"]:
            _skip(name, "absent de config.yaml (ajoutez son bloc sous sites:, voir config.example.yaml)")
    for name, cfg in config["sites"].items():
        if switched_off(config, name):
            _skip(name, cfg.get("skip_reason") or "désactivé (onglet Recherches)")
            continue
        if name not in SITE_MODULES:
            _skip(name, "absent de SITE_MODULES (dealsniper/sites/__init__.py)")
            continue
        if _needs_missing_screen(cfg or {}):
            _skip(name, "ouvre une fenêtre de navigateur (headless: false), impossible sur ce serveur sans écran : "
                        "gardez ce site sur votre PC")
            continue
        cls = _load_class(name)
        if cls is None:
            continue
        own = cfg.get("searches") or []
        use_common = cfg.get("common_searches", True)
        cfg = {**cfg, "searches": merge_searches(common if use_common else [], own, cls.uses_condition)}
        site = cls(cfg, config)
        if site.is_configured():
            sites.append(site)
        else:
            _skip(name, "secrets (.env) ou recherches manquants")
    return sites
