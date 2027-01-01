"""Photo d'une annonce : son téléchargement pour l'IA, et ce que son constat change.

Un titre honnête peut cacher une boîte vide ou un écran fissuré. Juste avant les alertes, l'IA regarde la photo des
meilleures annonces du passage (`analyzer.look_at_photos`) : une image chacune, aucune page de plus chez le site. Son
constat est montré dans la fiche ; il peut rendre une annonce « à vérifier », jamais changer son prix estimé : un
reflet pris pour une fissure ne doit pas faire disparaître une bonne affaire.
"""

from __future__ import annotations

import base64
import logging
from typing import Any

log = logging.getLogger(__name__)

PHOTO_MAX_BYTES = 4_500_000  # l'API accepte 5 Mo par image
_IMAGE_TYPES = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG", "image/png"), (b"GIF8", "image/gif"))

PHOTO_STATES = ("bon", "moyen", "mauvais", "inconnu")
PHOTO_OBJECTS = ("conforme", "autre", "catalogue", "inconnu")
OTHER_OBJECT, BAD_STATE = "autre objet que l'annonce (photo)", "état mauvais (photo)"
DOUBTFUL_SCORE = 6  # note la plus haute d'une annonce que sa photo dément : « à vérifier »


def _image_type(data: bytes) -> str | None:
    """Type réel d'une image d'après ses premiers octets (l'en-tête HTTP ment parfois)."""
    for magic, kind in _IMAGE_TYPES:
        if data.startswith(magic):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def photo_block(url: str | None, fetch: Any = None) -> dict[str, Any] | None:
    """Photo de l'annonce prête à envoyer à l'IA (bloc image), ou None si absente / illisible / trop lourde.
    Téléchargée ici (une requête) plutôt que par l'API : certains sites refusent les robots d'Anthropic."""
    if not url or not str(url).startswith(("http://", "https://")):
        return None
    try:
        if fetch is None:
            import httpx

            resp = httpx.get(url, timeout=10, follow_redirects=True,
                             headers={"User-Agent": "DealSniper/3.0 (analyse de la photo, usage personnel)"})
            if resp.status_code != 200:
                return None
            data = resp.content
        else:
            data = fetch(url)
    except Exception as exc:  # réseau, délai… : l'analyse se fait sans la photo
        log.info("Photo non récupérée (%s) : analyse sans photo", exc)
        return None
    kind = _image_type(data or b"")
    if not kind or len(data) > PHOTO_MAX_BYTES:
        return None
    return {"type": "image", "source": {"type": "base64", "media_type": kind,
                                       "data": base64.standard_b64encode(data).decode("ascii")}}


def photo_report(raw: Any) -> dict[str, Any] | None:
    """Constat de l'IA sur la photo, nettoyé (None si elle n'en a pas donné)."""
    if not isinstance(raw, dict):
        return None
    state = str(raw.get("etat", "")).strip().lower()
    alerts = [str(a).strip()[:140] for a in (raw.get("alertes") or []) if str(a).strip()][:4]
    report: dict[str, Any] = {"etat": state if state in PHOTO_STATES else "inconnu",
                              "constat": str(raw.get("constat") or "").strip()[:320], "alertes": alerts}
    if (shown := str(raw.get("objet", "")).strip().lower()) in PHOTO_OBJECTS:  # coup d'œil d'avant alerte seulement
        report.update(objet=shown, allume=raw.get("allume") is True)
    return report


def photo_doubt(photo: dict[str, Any] | None, broken: bool) -> str | None:
    """Ce que la photo dément : autre objet que l'annonce, ou très abîmé alors qu'aucune panne n'est annoncée."""
    if not photo:
        return None
    if photo.get("objet") == "autre":
        return OTHER_OBJECT
    return BAD_STATE if photo.get("etat") == "mauvais" and not broken else None
