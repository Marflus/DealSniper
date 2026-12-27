"""Interface d'un site.

`list_recent` renvoie les annonces récentes (titre, prix, URL au minimum).
`fetch_detail`, facultatif, complète une annonce nouvelle qui a passé le filtre.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import data_dir
from ..http import AccessDenied, PoliteClient
from ..models import Ad

log = logging.getLogger(__name__)

MAX_SILENT = 3    # pages de suite sans réponse ou en erreur (500…) : connexion coupée ou site en panne
MAX_REFUSED = 2   # pages de suite refusées (403, 429) : le site bloque, continuer aggraverait le blocage


class SiteProblem(RuntimeError):
    """Site inutilisable pour l'instant (pas de réponse, session fermée…) : le message est montré tel quel."""


def snapshot_path(site: str) -> Path:
    """Photo de la page reçue quand un site n'a rien donné (Réglages → État de l'installation)."""
    return data_dir() / "diagnostics" / f"{site}.png"


async def link_image(link) -> str | None:
    """Vignette d'une annonce dans une page de résultats (lien Playwright) : <img> du lien, sinon de son bloc."""
    for scope in (link, link.locator("xpath=..")):
        img = scope.locator("img").first
        if await img.count():
            src = await img.get_attribute("src") or await img.get_attribute("data-src")
            if src and src.startswith("http"):
                return src
    return None


def merge_description(listed: str, body: str, limit: int = 2000) -> str:
    """Description de la fiche (texte du vendeur : pannes, défauts…) ajoutée après les infos de la liste
    (« État : Bon état | Marque : Lenovo »)."""
    body = (body or "").strip()
    if not body:
        return listed
    return " | ".join(p for p in (listed.strip(), body) if p)[:limit]


class Site:
    name = "site"                 # clé du site dans config.yaml > sites
    label = ""                    # nom affiché (par défaut : name avec une majuscule)
    uses_condition = False        # True si le site sait filtrer l'état (« pour pièces », « occasion »)
    details_default = True        # `fetch_details` absent de config.yaml : lire les fiches ?
    max_details_default: int | None = None  # `max_details` absent : fiches lues au plus par passage

    def __init__(self, cfg: dict[str, Any], config: dict[str, Any]):
        self.cfg = cfg            # le bloc config.yaml > sites > <name>
        self.config = config      # toute la configuration
        low, high = cfg.get("interval", [600, 900])
        self.interval = (float(low), float(high))
        self.label = self.label or self.name.capitalize()
        self.on_progress: Callable[[str, int], None] | None = None   # branché par le moteur
        self.start()

    def start(self) -> None:
        """Début d'un passage."""
        # Ce qui a interrompu le passage : à renseigner puis `return ads`, pour garder les annonces déjà lues.
        self.problem: Exception | None = None
        self._silent = self._refused = 0

    def report(self, query: str, found: int) -> None:
        """À appeler dans list_recent après chaque recherche, avec le nombre d'annonces de CETTE recherche."""
        if self.on_progress:
            self.on_progress(query, found)

    def is_configured(self) -> bool:
        """False si un secret ou un réglage manque : le site est alors ignoré."""
        return True

    async def list_recent(self, http: PoliteClient) -> list[Ad]:
        raise NotImplementedError

    async def fetch_detail(self, http: PoliteClient, ad: Ad) -> Ad:
        return ad

    async def sample_prices(self, http: PoliteClient, query: str) -> list[tuple[str, float]]:
        """Pour la cote : (titre, prix) d'occasions qui marchent, si le site a une API officielle pour les demander."""
        return []

    # --- connecteurs qui passent par un navigateur ------------------------------------
    async def open_page(self, page: Any, url: str, query: str) -> int | None:
        """Ouvre une page de résultats : son code HTTP, ou None si elle ne répond pas (`problem` est renseigné au bout
        de quelques fois de suite : inutile d'attendre 30 s par recherche quand la connexion est coupée)."""
        codes: list[int] = []

        def note(response: Any) -> None:
            codes.append(response.status)

        page.on("response", note)
        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=30000)
            return response.status if response else 200
        except Exception as exc:
            reason = str(exc).splitlines()[0]
            log.warning("%s : « %s » interrompue (%s)", self.label, query, reason)
            # Chrome affiche encore sa page d'erreur : ouvrir la suivante tout de suite la ferait échouer aussi.
            await asyncio.sleep(random.uniform(2.0, 4.0))
            if codes and "ERR_HTTP_RESPONSE_CODE_FAILURE" in reason:
                return codes[-1]  # le site a répondu : une erreur, sans rien dans la page
            self.note_page(None)
            return None
        finally:
            page.remove_listener("response", note)

    def note_page(self, status: int | None, found: int = 0) -> None:
        """À appeler après lecture d'une page (code HTTP, annonces trouvées) : quand plusieurs de suite sont vides,
        refusées ou en erreur, `problem` dit pourquoi s'arrêter."""
        self._refused = self._refused + 1 if status in (403, 429) and not found else 0
        self._silent = self._silent + 1 if status is None or (status >= 500 and not found) else 0
        if self._refused >= MAX_REFUSED:
            self.problem = AccessDenied(f"HTTP {status} sur {self._refused} pages de suite")
        elif self._silent >= MAX_SILENT:
            self.problem = SiteProblem(f"{self._silent} pages de suite sans réponse : connexion coupée "
                                       "ou site en panne")

    async def snapshot(self, page: Any) -> None:
        """Garde une image de la page reçue : vérification, connexion demandée ou panne se voient tout de suite."""
        path = snapshot_path(self.name)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=path, timeout=10000)
        except Exception as exc:  # navigateur déjà fermé, disque plein : le message suffira
            log.debug("%s : pas d'image de la page (%s)", self.label, exc)
