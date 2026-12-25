"""Prix de référence d'occasion (France, appareil en état de marche) des modèles les plus surveillés.

Pourquoi : sans cote du marché (modèle encore peu vu), la notation rapide n'a que le titre et ses estimations
varient d'un lot à l'autre (même Steam Deck OLED 512 Go estimé 300 € puis 420 €). Le repère est donné à l'IA,
il borne son estimation (analyzer.typical_value) et complète une cote qui repose sur peu d'annonces (market.py).

Fourchettes de revente entre particuliers, configuration courante : le bas = vente rapide, le haut = bon état.
À revoir quand les prix bougent. La cote réelle (annonces vues) reste prioritaire.
À ajuster ou compléter dans config.yaml, prioritaire sur la table (tous les mots doivent être dans le titre ;
« sauf » : mots qui excluent la ligne) :
    analyzer:
      reference_prices:
        - {match: "steam deck oled 1 to", low: 450, high: 520}
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from .catalog import known_model
from .utils.products import accessory_kind
from .utils.text import first_keyword, normalize

# Clé : nom du modèle dans catalog.py (known_model). Relevé du 25/12/2026, d'après :
# - FlipDeal : médiane des prix demandés sur Vinted et leboncoin (30 jours) = le haut, son seuil « bon prix » = le bas ;
# - reconditionné (Combak, Back Market, Dero, RefurbMe) : prix d'entrée « dès X € ». Un particulier vend moins cher
#   (ni garantie, ni retour) : 75 à 90 % pour un téléphone, une console ou un casque. Pour un PC, le prix d'entrée est
#   celui de la plus petite configuration : 80 à 115 % ;
# - ventes conclues sur eBay et annonces leboncoin quand elles sont citées.
MODELS: dict[str, tuple[int, int]] = {
    # --- consoles
    "steam deck oled 1to": (520, 620),       # neuf 919 €, FlipDeal 580 € pour l'OLED
    "steam deck oled": (430, 520),           # annonces 450-600 €, neuf 779 €
    "steam deck 512": (320, 380),            # FlipDeal 375 € pour le LCD
    "steam deck 256": (280, 340),            # vendu 300 €, annonces 350 €
    "steam deck 64": (220, 270),
    "steam deck": (280, 350),
    "ps portal": (140, 180),
    "ps5 pro": (620, 750),                   # reprise Micromania 700 €
    "ps5 digital": (360, 420),               # eBay Slim Digital ≈ 420 €
    "ps5": (400, 460),                       # FlipDeal 460 € (9 185 annonces), bon prix sous 390 €
    "ps4 pro": (130, 155),                   # FlipDeal 150 €, reconditionnée 181 €
    "ps4": (85, 105),                        # FlipDeal 100 € (3 301 annonces), reconditionnée 121 €
    "xbox series x": (500, 600),             # FlipDeal 630 €, en forte hausse ; reprise 500 €, neuf 799 €
    "xbox series s": (280, 330),             # FlipDeal 333 €, bon prix sous 300 € ; reprise 285-320 €
    "nintendo switch 2": (365, 410),         # FlipDeal 399 €, eBay 404 €
    "nintendo switch oled": (190, 230),      # reconditionnée 199-236 €
    "nintendo switch lite": (100, 125),      # FlipDeal 110 €, reconditionnée 148 €
    "nintendo switch": (130, 155),           # FlipDeal 150 € (8 724 annonces), bon prix sous 130 €
    # --- cartes graphiques (FlipDeal, octobre à décembre 2026 : + 21 % en trois mois pour la RTX 3060)
    "gtx 1060": (55, 70), "gtx 1070": (75, 90), "gtx 1080": (105, 120),
    "gtx 1650": (65, 75), "gtx 1660": (85, 100), "gtx 1660 super": (85, 105),
    "rtx 2060": (120, 140),
    "rtx 3060": (255, 300), "rtx 3060 ti": (250, 290), "rtx 3070": (280, 325), "rtx 3080": (355, 410),
    "rtx 4060": (260, 300), "rtx 4060 ti": (330, 370), "rtx 4070": (510, 580),
    "rx 580": (65, 75), "rx 6600": (170, 190), "rx 6600 xt": (180, 205), "rx 6700 xt": (285, 330),
    # --- téléphones et tablettes, plus petit stockage (reconditionné dès…)
    "iphone 11": (105, 130),                 # dès 129-146 €
    "iphone 12": (125, 150),                 # dès 159 €
    "iphone 13": (185, 220),                 # dès 233 €
    "iphone 14": (235, 275),                 # dès 294 €
    "iphone 15": (305, 360),                 # dès 389 €
    "iphone 16": (435, 510),                 # dès 555 €
    "galaxy s21": (145, 175),                # dès 189 €
    "galaxy s22": (140, 175),                # dès 159-195 €
    "galaxy s23": (200, 245),                # dès 250-269 €
    "ipad 9": (135, 160),                    # dès 169 €
    "ipad 10": (240, 285),                   # dès 310 €
    "ipad air 4": (240, 310),                # dès 341 €, vu à 211 € sur eBay
    # --- Mac
    "macbook air m3": (780, 880),
    "macbook air m2": (600, 680),            # dès 749-770 €
    "macbook air m1": (370, 440),            # dès 424-449 €
    "macbook pro m1": (470, 540),            # 13 pouces, dès 574 €
    "macbook pro 2017": (150, 220),          # annonces 145-240 €
    "macbook air 2017": (130, 190),          # annonces 115-225 €
    "macbook air 2015": (100, 140),
    "mac mini m1": (340, 410),               # dès 415-454 €
    # --- ThinkPad (i5, 8 Go, SSD)
    "thinkpad t480": (165, 225),             # ventes eBay : médiane 171-175 € ; leboncoin 160-300 € ; dès 149-189 €
    "thinkpad t480s": (175, 235),
    "thinkpad t490": (190, 250),             # dès 209 €
    "thinkpad t490s": (215, 280),            # dès 259 €
    "thinkpad t14": (215, 280), "thinkpad t14 gen 1": (215, 280),  # dès 233 €
    "thinkpad t14 gen 2": (260, 340),        # dès 306-329 €
    "thinkpad t470": (130, 175),             # dès 166 €
    "thinkpad t460": (95, 130),
    "thinkpad x390": (165, 220),             # dès 169-199 €
    "thinkpad x280": (160, 215),             # dès 229 €
    "thinkpad x270": (130, 175),             # 193-239 €
    "thinkpad x260": (95, 130),
    "thinkpad x1 carbon gen 7": (215, 280),  # dès 256-269 €
    # --- Dell Latitude
    "latitude 7490": (210, 275),             # dès 261 €
    "latitude 7480": (165, 220),             # dès 211 €
    "latitude 7470": (130, 170),
    "latitude 7450": (100, 135),
    "latitude 7410": (190, 250),             # dès 199 €
    "latitude 7400": (185, 245),             # dès 199 €
    "latitude 7390": (175, 230),
    "latitude 5490": (165, 220),             # dès 198 €
    "latitude 5400": (185, 245),             # dès 218 €
    "latitude 5410": (195, 260),             # dès 219 €
    "latitude 5420": (210, 275),             # dès 229 €
    # --- HP EliteBook, Microsoft Surface
    "elitebook 840 g5": (170, 225),          # dès 212 €
    "elitebook 840 g6": (180, 240),          # dès 208 €
    "elitebook 840 g7": (220, 290),          # dès 269 €
    "elitebook 840 g8": (275, 355),          # dès 343 €
    "elitebook 830 g6": (155, 210),          # dès 188 €
    "elitebook 830 g7": (180, 240),          # dès 208 €
    "surface pro 5": (140, 185),             # dès 189 €
    "surface pro 7": (250, 330),             # dès 340 €
    "surface laptop 3": (200, 265),          # dès 249 €
    # --- mini PC
    "thinkcentre m920q": (145, 200),         # dès 109-149 €
    "thinkcentre m720q": (125, 175),         # dès 138 €, leboncoin 100-200 €
    "thinkcentre m910q": (120, 165),         # dès 189 €
    "thinkcentre m710q": (85, 120),          # dès 80 €
    "thinkcentre m700": (60, 90),
    "thinkcentre m73": (45, 70),
    "thinkcentre m70q": (185, 245),          # dès 218 €
    "thinkcentre m90q": (275, 360),          # dès 339 €
    "thinkcentre m75q": (170, 225),          # dès 235 €
    "thinkcentre m75q gen 2": (250, 330),    # dès 309 €
    "elitedesk 800 g4 mini": (150, 205),     # dès 189-196 €
    "optiplex 5060 micro": (140, 190),       # dès 189-199 €
    "optiplex 7060 micro": (145, 200),       # dès 168-189 €
    "optiplex 7070 micro": (180, 240),       # dès 248 €
    # --- son
    "sony wh-1000xm4": (125, 155),           # dès 159-169 €
    "sony wh-1000xm5": (140, 175),           # dès 179-189 €
    "bose quietcomfort 45": (85, 110),       # dès 112 €
    "airpods pro 2": (80, 105),              # dès 113 €, annonces Vinted 80-95 €
    "sonos era 100": (150, 190),             # annonces 140-200 €
    "sonos beam": (250, 320), "sonos beam 2": (250, 320),
    "sonos move": (250, 330),
    "sonos roam": (120, 160),
    "sonos one": (110, 140),
    "sonos play 1": (90, 130),               # annonces 110-180 €
    # --- Dyson complet, avec batterie (annonces : V8 119-180 €, V10 140-310 €, V11 220-350 €, V15 380 €)
    "dyson v15": (330, 400), "dyson v12": (230, 290), "dyson v11": (220, 280),
    "dyson v10": (130, 180), "dyson v8": (90, 130), "dyson v7": (60, 90),
    # --- imprimantes 3D (leboncoin : V3 SE 110-130 €, V2 70-150 €, Ender 3 50-80 €)
    "ender 3 s1": (110, 150), "ender 3 s1 pro": (110, 150),
    "ender 3 v3": (110, 140), "ender 3 v3 se": (110, 140), "ender 3 v3 ke": (110, 140),
    "ender 3 v2": (80, 120),
    "ender 3": (50, 80), "ender 3 pro": (50, 80),
}

Row = tuple[tuple[str, ...], tuple[str, ...], int, int]  # (mots tous présents, mots exclus, bas €, haut €)


def _custom_rows(config: dict[str, Any] | None) -> tuple[Row, ...]:
    """Repères ajoutés dans config.yaml (`analyzer.reference_prices`), prioritaires sur la table intégrée."""
    extra = []
    for row in ((config or {}).get("analyzer") or {}).get("reference_prices") or []:
        try:
            words = tuple(w for w in normalize(str(row["match"])).split(" ") if w)
            sauf = tuple(normalize(str(w)) for w in row.get("sauf") or [])
            extra.append((words, sauf, int(row["low"]), int(row["high"])))
        except (KeyError, TypeError, ValueError):
            continue  # ligne mal écrite : ignorée
    return tuple(extra)


def reference_price(title: str, config: dict[str, Any] | None = None) -> tuple[int, int] | None:
    """Fourchette (bas, haut) en € du modèle cité dans le titre ; None pour un jeu, un accessoire, une pièce
    ou un modèle absent de la table."""
    return _lookup(title, _custom_rows(config))


@lru_cache(maxsize=8192)  # l'interface redemande sans cesse les mêmes titres
def _lookup(title: str, custom: tuple[Row, ...]) -> tuple[int, int] | None:
    if accessory_kind(title):
        return None
    model = known_model(title) or ""
    if custom:
        # Le modèle reconnu s'ajoute au titre : « Lenovo T480 i5 » (sans « thinkpad ») répond aussi à « thinkpad t480 ».
        text = re.sub(r"(\d)(go|gb|to|tb)\b", r"\1 \2", f"{normalize(title)} {model}")  # « 512GB » → « 512 gb »
        for words, excluded, low, high in custom:
            if all(first_keyword(text, [w]) for w in words) and not (excluded and first_keyword(text, list(excluded))):
                return low, high
    return MODELS.get(model)
