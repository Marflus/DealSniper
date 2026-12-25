"""Goûts appris de vos choix : annonces gardées (favoris, achats) et annonces masquées.

Chaque choix compte pour la catégorie de l'annonce, pour sa gamme (« thinkpad », « iphone », « dyson »…) et pour son
type (à réparer ou prête à revendre). La part gardée est comparée à votre part habituelle : quand on masque neuf
annonces sur dix, une masquée de plus n'apprend presque rien. Une annonce trop chère que vous masquez ne compte pas :
c'est son prix qui déplaisait. Peu de choix, peu d'effet ; jamais plus de 8 points sur 100.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .catalog import known_model

PRIOR = 6                  # il faut plusieurs choix pour s'éloigner de l'habitude
WEIGHT, LIMIT = 4.0, 8.0   # points par « logit » d'écart ; effet maximum
KIND_SHARE = 0.5           # le type d'affaire compte moitié moins
SAID = 2.5                 # à partir de là, la raison est affichée
TWO_WORDS = {"steam deck", "mac mini", "galaxy tab", "galaxy watch"}  # gammes dont le premier mot ne suffit pas
KINDS = {"reparation": "les appareils à réparer", "revente_directe": "les appareils prêts à revendre"}


def family(title: str) -> str:
    """Gamme de l'appareil : « Lenovo ThinkPad T480 i5 » → « thinkpad » ; vide si le modèle n'est pas reconnu."""
    words = (known_model(title) or "").split()
    pair = " ".join(words[:2])
    return pair if pair in TWO_WORDS else words[0] if words else ""


def _logit(share: float) -> float:
    return math.log(share / (1 - share))


@dataclass
class Tastes:
    """Choix comptés par trait : (sorte de trait, valeur) → [gardées, masquées]."""

    counts: dict[tuple[str, str], list[float]] = field(default_factory=dict)

    @classmethod
    def learn(cls, choices: Iterable[tuple[str, str | None, str | None, float, bool]]) -> Tastes:
        """`choices` : (titre, catégorie, type d'affaire, poids, gardée ?)."""
        tastes = cls()
        for title, category, kind, weight, kept in choices:
            for trait in (("tout", ""), ("catégorie", category or ""), ("gamme", family(title)), ("type", kind or "")):
                if trait[1] or trait[0] == "tout":
                    tastes.counts.setdefault(trait, [0.0, 0.0])[0 if kept else 1] += weight
        return tastes

    def _share(self, trait: tuple[str, str], usual: float) -> float:
        """Part gardée pour ce trait, ramenée vers `usual` tant que les choix sont peu nombreux."""
        kept, hidden = self.counts.get(trait, (0.0, 0.0))
        return (kept + PRIOR * usual) / (kept + hidden + PRIOR)

    def points(self, title: str, category: str | None, kind: str | None) -> tuple[float, str]:
        """(points de −8 à +8, raison à afficher ou vide)."""
        kept, hidden = self.counts.get(("tout", ""), (0.0, 0.0))
        if not kept + hidden:
            return 0.0, ""
        usual = (kept + 1) / (kept + hidden + 2)
        name = family(title)
        by_category = self._share(("catégorie", category or ""), usual)
        by_family = self._share(("gamme", name), by_category) if name else by_category
        by_kind = self._share(("type", kind or ""), usual)
        about_device = WEIGHT * (_logit(by_family) - _logit(usual))
        about_kind = KIND_SHARE * WEIGHT * (_logit(by_kind) - _logit(usual))
        total = max(-LIMIT, min(LIMIT, about_device + about_kind))
        if abs(total) < SAID:
            return total, ""
        known = ("gamme", name) in self.counts
        subject = KINDS.get(kind or "", "") if about_kind * total > about_device * total else \
            name if known else (category or "")
        return total, (f"vous gardez souvent : {subject}" if total > 0 else f"vous masquez souvent : {subject}")

    def summary(self) -> list[dict[str, Any]]:
        """Ce qui a été appris, du plus aimé au moins aimé (page Bilan)."""
        rows = []
        for (sort, value), (kept, hidden) in self.counts.items():
            if sort in ("catégorie", "gamme"):
                usual_kept, usual_hidden = self.counts[("tout", "")]
                usual = (usual_kept + 1) / (usual_kept + usual_hidden + 2)
                points = WEIGHT * (_logit(self._share((sort, value), usual)) - _logit(usual))
                rows.append({"sort": sort, "name": value, "kept": round(kept), "hidden": round(hidden),
                             "points": round(max(-LIMIT, min(LIMIT, points)), 1)})
        return sorted(rows, key=lambda r: -r["points"])


def taste_of(tastes: Tastes | None, item: Mapping[str, Any]) -> tuple[float, str]:
    """Points de goût d'une annonce de l'interface."""
    if tastes is None:
        return 0.0, ""
    return tastes.points(str(item.get("title") or ""), item.get("category"),
                         (item.get("analysis") or {}).get("type_affaire"))
