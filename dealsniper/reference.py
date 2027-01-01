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

from .described import model_of
from .utils.products import accessory_kind
from .utils.text import first_keyword, tidy

# Clé : nom du modèle dans catalog.py (known_model). Relevé du 25/12/2026, d'après :
# - FlipDeal : médiane des prix demandés sur Vinted et leboncoin (30 jours) = le haut, son seuil « bon prix » = le bas ;
# - reconditionné (Combak, Back Market, Dero, RefurbMe) : prix d'entrée « dès X € ». Un particulier vend moins cher
#   (ni garantie, ni retour) : 75 à 90 % pour un téléphone, une console ou un casque. Pour un PC, le prix d'entrée est
#   celui de la plus petite configuration : 80 à 115 % ;
# - ventes conclues sur eBay et annonces leboncoin quand elles sont citées ;
# - « lbc » : prix demandés sur leboncoin (pages « d'occasion », relevé du 31/12/2026), ramenés à la configuration
#   courante. Le haut = ce que demande un particulier pour un appareil en bon état, le bas = un quart de moins.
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
    "rog ally": (260, 340),                  # lbc 295-550 €
    "rog ally x": (470, 600),                # lbc 620 €
    "legion go": (340, 440),                 # lbc 380-650 €
    "meta quest 3": (320, 420),              # lbc 350-450 €
    "meta quest 3s": (195, 255),             # lbc 220-300 €
    "meta quest 2": (90, 125),               # lbc 100-250 €
    "ps3": (35, 50),                         # lbc 25-100 €
    "ps vita": (105, 145),                   # lbc 130-200 €
    "psp": (55, 80),                         # lbc 50-100 €
    "xbox one x": (90, 125),                 # lbc 90-230 €
    "xbox one s": (65, 90),                  # lbc 70-150 €
    "xbox 360": (35, 50),                    # lbc 35-150 €
    "nintendo new 3ds xl": (125, 170),       # lbc 100-330 €
    "nintendo 3ds xl": (95, 130),            # lbc 79-180 €
    "nintendo 2ds xl": (110, 150),           # lbc 140-250 €
    "nintendo 2ds": (55, 80),                # lbc 60-160 € avec jeux
    "nintendo ds lite": (40, 55),            # lbc 25-90 €
    "game boy advance sp": (80, 110),        # lbc 70-150 €
    "game boy color": (60, 85),              # lbc 60-130 €
    "nintendo 64": (60, 85),                 # lbc 70-130 €
    "nintendo gamecube": (55, 80),           # lbc 45-130 €
    "nintendo wii": (25, 40),                # lbc 20-65 €
    # --- cartes graphiques (FlipDeal, octobre à décembre 2026 : + 21 % en trois mois pour la RTX 3060)
    "gtx 1060": (55, 70), "gtx 1070": (75, 90), "gtx 1080": (105, 120),
    "gtx 1650": (65, 75), "gtx 1660": (85, 100), "gtx 1660 super": (85, 105),
    "rtx 2060": (120, 140),
    "rtx 3060": (255, 300), "rtx 3060 ti": (250, 290), "rtx 3070": (280, 325), "rtx 3080": (355, 410),
    "rtx 4060": (260, 300), "rtx 4060 ti": (330, 370), "rtx 4070": (510, 580),
    "rx 580": (65, 75), "rx 6600": (170, 190), "rx 6600 xt": (180, 205), "rx 6700 xt": (285, 330),
    # --- téléphones et tablettes, plus petit stockage (reconditionné dès…)
    "iphone 8": (45, 65),                    # lbc 35-150 €, reconditionné dès 101 €
    "iphone x": (65, 90),                    # lbc 80-90 €
    "iphone xr": (75, 100),                  # lbc 80-129 €
    "iphone xs": (85, 115),                  # lbc 130 € en excellent état
    "iphone se 2020": (70, 95),              # lbc 85-115 €
    "iphone se 2022": (85, 115),             # lbc 80-130 €, vendeur professionnel 149 €
    "iphone 11": (105, 130),                 # dès 129-146 €
    "iphone 11 pro": (120, 155),             # lbc 127-170 €
    "iphone 12": (125, 150),                 # dès 159 €
    "iphone 12 mini": (100, 130),            # dès 158 €, lbc 85-150 €
    "iphone 12 pro": (150, 190),             # dès 209 €, lbc 155-290 €
    "iphone 12 pro max": (215, 275),         # dès 314 €
    "iphone 13": (185, 220),                 # dès 233 €
    "iphone 13 mini": (190, 230),            # dès 250 €
    "iphone 13 pro": (265, 325),             # dès 389 €, lbc 260-350 €
    "iphone 13 pro max": (290, 360),         # dès 352-408 €
    "iphone 14": (235, 275),                 # dès 294 €
    "iphone 14 pro": (350, 420),             # dès 433-459 €
    "iphone 14 pro max": (370, 450),         # dès 440-499 €
    "iphone 15": (305, 360),                 # dès 389 €
    "iphone 15 plus": (335, 400),            # dès 441 €
    "iphone 15 pro": (420, 500),             # dès 494 €, lbc 520-550 €
    "iphone 16": (435, 510),                 # dès 555 €
    "iphone 16e": (335, 400),                # dès 430 €
    "iphone 16 pro": (480, 570),             # dès 599 €
    "galaxy a52s": (100, 135),               # dès 154-180 €, lbc 90-180 €
    "galaxy a53": (110, 145),                # dès 169-184 €
    "galaxy a54": (125, 165),                # dès 202-225 €, lbc 120-200 €
    "galaxy s20 fe": (105, 140),             # dès 152-199 €
    "galaxy s21": (145, 175),                # dès 189 €
    "galaxy s21 fe": (125, 160),             # dès 179-184 €
    "galaxy s22": (140, 175),                # dès 159-195 €
    "galaxy s22 ultra": (215, 285),          # lbc 200-350 €
    "galaxy s23": (200, 245),                # dès 250-269 €
    "galaxy s23 ultra": (285, 370),          # lbc 250-390 €
    "galaxy s24 ultra": (470, 560),          # dès 598 €
    "google pixel 6": (75, 105),             # lbc 65-150 €
    "google pixel 6a": (95, 125),            # lbc 110-150 €
    "google pixel 6 pro": (115, 155),        # lbc 120-170 €
    "google pixel 7": (130, 175),            # lbc 155-220 €
    "google pixel 7 pro": (170, 230),        # lbc 140-290 €
    "google pixel 7a": (110, 150),           # lbc 100 €, reconditionné 235 €
    "google pixel 8": (180, 230),            # lbc 180-300 €
    "ipad 7": (85, 115),                     # dès 117 €
    "ipad 8": (100, 130),                    # dès 120-145 €
    "ipad 9": (135, 160),                    # dès 169 €
    "ipad 10": (240, 285),                   # dès 310 €
    "ipad air 3": (130, 175),                # dès 165-261 €
    "ipad air 4": (240, 310),                # dès 341 €, vu à 211 € sur eBay
    "ipad mini 5": (125, 160),               # dès 157-164 €
    "ipad pro 11 2018": (220, 295),          # lbc 250-400 €
    "ipad pro 11 2020": (270, 350),          # lbc 390 €
    "ipad pro 11 m1": (320, 400),            # vendeur professionnel dès 410 €
    "ipad pro 12.9 2018": (225, 300),        # lbc 250-400 €
    "ipad pro 12.9 2020": (320, 420),        # lbc 320-600 €
    "ipad pro 12.9 m1": (400, 520),          # lbc 400-650 €
    "apple watch 8": (115, 155),             # lbc 130-250 €
    "apple watch 7": (95, 130),              # lbc 80-180 €
    "apple watch 6": (75, 105),              # lbc 60-160 €, reconditionnée dès 155 €
    "apple watch se": (70, 95),              # lbc 80-120 €
    # --- Mac
    "macbook air m3": (780, 880),
    "macbook air m2": (600, 680),            # dès 749-770 €
    "macbook air m1": (370, 440),            # dès 424-449 €
    "macbook pro m1": (470, 540),            # 13 pouces, dès 574 €
    "macbook pro m1 pro": (680, 800),        # 14 pouces, lbc 750-950 €
    "macbook air 2020": (225, 300),          # Intel (« M1 » n'est pas dit), lbc 250-400 €
    "macbook air 2019": (205, 280),          # lbc 250-400 €
    "macbook air 2018": (185, 250),          # lbc 210-380 €
    "macbook air 2017": (130, 190),          # annonces 115-225 €
    "macbook air 2015": (100, 140),
    "macbook air 2014": (85, 125),           # lbc 80-200 €
    "macbook air 2013": (75, 110),           # lbc 70-150 €
    "macbook pro 2020": (285, 380),          # 13 pouces, Intel, lbc 340-650 €
    "macbook pro 2019": (225, 305),          # lbc 195-500 €, i5 8/256 290 €
    "macbook pro 2018": (220, 300),          # lbc 299-470 €
    "macbook pro 2017": (150, 220),          # annonces 145-240 €
    "macbook pro 2016": (145, 205),          # lbc 199-400 €
    "macbook pro 2015": (130, 190),          # lbc 150-300 €
    "macbook pro 2014": (110, 155),          # lbc 100-190 €
    "macbook pro 2013": (100, 145),          # lbc 95-200 €
    "macbook pro 2012": (80, 125),           # lbc 100-330 €
    "macbook pro 2019 16": (380, 490),       # i7 16/512, lbc 450-599 €
    "macbook pro 2019 15": (300, 400),       # i7 16 Go d'office, lbc 349-550 €
    "macbook pro 2018 15": (270, 360),       # lbc 300-490 €
    "macbook pro 2017 15": (235, 315),       # lbc 270-500 €
    "macbook pro 2016 15": (210, 285),       # lbc 299-415 €
    "macbook pro 2015 15": (170, 235),       # lbc 125-350 €
    "macbook pro 2014 15": (130, 180),       # lbc 170-209 €
    "macbook pro 2013 15": (120, 170),       # lbc 150-300 €
    "macbook 2017": (160, 220),              # 12 pouces, lbc 170-300 €
    "macbook 2016": (125, 175),              # lbc 140-250 €
    "macbook 2015": (110, 155),              # lbc 100-320 €
    "mac mini m4": (500, 620),               # lbc 580-750 €
    "mac mini m2": (365, 440),               # lbc 420-450 €
    "mac mini m1": (340, 410),               # dès 415-454 €
    "mac mini 2018": (170, 225),             # lbc i5 8/256 220 €
    "mac mini 2014": (75, 110),              # lbc 70-150 €
    # --- ThinkPad (i5, 8 Go, SSD)
    "thinkpad t480": (165, 225),             # ventes eBay : médiane 171-175 € ; leboncoin 160-300 € ; dès 149-189 €
    "thinkpad t480s": (175, 235),
    "thinkpad t490": (190, 250),             # dès 209 €
    "thinkpad t490s": (215, 280),            # dès 259 €
    "thinkpad t14": (215, 280),              # dès 233 €
    "thinkpad t14 gen 2": (260, 340),        # dès 306-329 €
    "thinkpad t14 gen 3": (400, 500),        # dès 588 €
    "thinkpad t14s": (220, 290),             # lbc 240-350 €
    "thinkpad t495": (160, 215), "thinkpad t495s": (165, 220),       # reconditionné 229 €
    "thinkpad t470": (130, 175),             # dès 166 €
    "thinkpad t470s": (130, 180),            # lbc 125-249 €
    "thinkpad t460": (95, 130),
    "thinkpad t460s": (110, 150),            # lbc 120-150 €
    "thinkpad t450": (85, 120),              # lbc 160 €
    "thinkpad t450s": (100, 140),            # lbc 115-280 €
    "thinkpad t440": (75, 110), "thinkpad t440s": (75, 110),         # lbc 60-215 €
    "thinkpad t440p": (90, 130),             # lbc 100-280 €
    "thinkpad t430": (75, 115),              # lbc 100-250 €, i5 8/240 120 €
    "thinkpad t420": (65, 95),               # lbc 80-150 €
    "thinkpad t15": (230, 305),              # lbc 280 € avec 16 Go
    "thinkpad t15 gen 2": (300, 390),        # reconditionné 519-539 €
    "thinkpad t590": (200, 270),             # lbc 150-500 €
    "thinkpad t580": (165, 225),             # lbc 120-400 €
    "thinkpad x13": (195, 260),              # lbc 230-300 €
    "thinkpad x390": (165, 220),             # dès 169-199 €
    "thinkpad x280": (160, 215),             # dès 229 €
    "thinkpad x270": (130, 175),             # 193-239 €
    "thinkpad x260": (95, 130),
    "thinkpad x250": (85, 120),              # lbc 100-200 €
    "thinkpad x240": (70, 100),              # lbc 70-320 €, i5 8/128 vers 90 €
    "thinkpad x230": (70, 105),              # lbc 100 €, reconditionné 229 €
    "thinkpad x1 carbon gen 8": (275, 355),  # lbc 300-320 €, dès 409-447 €
    "thinkpad x1 carbon gen 7": (215, 280),  # dès 256-269 €
    "thinkpad x1 carbon gen 6": (190, 255),  # lbc 180-320 €
    "thinkpad x1 carbon gen 5": (170, 230),  # lbc 190-290 €
    "thinkpad x1 carbon gen 4": (130, 175),  # lbc 150-185 €
    "thinkpad l13": (165, 220),              # dès 249 €
    "thinkpad l13 gen 2": (190, 250),        # dès 272 €
    "thinkpad l14": (155, 205),              # lbc 140-260 €
    "thinkpad l14 gen 2": (170, 225),        # lbc 160-250 €, i5 8/256 185 €
    "thinkpad l15": (170, 225),              # lbc 290 € avec 16 Go
    "thinkpad l15 gen 2": (190, 250),        # lbc 190-330 €
    "thinkpad l490": (150, 200),             # lbc 145-210 €
    "thinkpad l480": (130, 180),             # lbc 115-260 €
    "thinkpad l470": (95, 135),              # lbc 90-250 €
    "thinkpad l390": (135, 185),             # dès 193-253 €, lbc 150-250 €
    "thinkpad e14": (170, 225),              # lbc i3 190 €
    "thinkpad e14 gen 2": (190, 250),        # lbc 170-329 €
    "thinkpad e14 gen 3": (210, 280),        # lbc 190-350 €
    "thinkpad e15": (170, 230),
    "thinkpad e15 gen 2": (215, 285),        # lbc 350 €
    "thinkpad e490": (140, 185),             # lbc 180-190 €
    "thinkpad e480": (100, 150),             # lbc 99 €
    "thinkpad p14s": (225, 300),             # lbc 299 € avec Ryzen 7 16/512
    "thinkpad p14s gen 2": (260, 350),       # lbc 330-545 €
    "thinkpad p15s": (225, 300),             # reconditionné 390 €
    "thinkpad p52": (280, 360),              # lbc 450-700 € avec 32 Go et 1 To
    "thinkpad p51": (220, 290),              # lbc 200-500 €
    "thinkpad p50": (180, 240),              # lbc 250-400 € avec 32 Go
    # --- Dell Latitude
    "latitude 7490": (210, 275),             # dès 261 €
    "latitude 7480": (165, 220),             # dès 211 €
    "latitude 7470": (130, 170),
    "latitude 7450": (100, 135),
    "latitude 7440": (75, 110),              # lbc 80-155 €
    "latitude 7420": (220, 290),             # lbc 200-300 €
    "latitude 7410": (190, 250),             # dès 199 €
    "latitude 7400": (185, 245),             # dès 199 €
    "latitude 7390": (175, 230),
    "latitude 7290": (150, 200),             # lbc 245 €
    "latitude 7280": (100, 145),             # lbc 100-200 €
    "latitude 7270": (95, 135),              # lbc 75-200 €
    "latitude 7250": (80, 115),              # lbc 80-160 €
    "latitude 5470": (100, 140),             # lbc 100-180 €
    "latitude 5480": (115, 160),             # lbc 100-190 €
    "latitude 5490": (165, 220),             # dès 198 €
    "latitude 5400": (185, 245),             # dès 218 €
    "latitude 5410": (195, 260),             # dès 219 €
    "latitude 5420": (210, 275),             # dès 229 €
    "latitude 5520": (215, 285),             # lbc 250-350 € avec 16 Go
    "latitude 5510": (185, 240),             # lbc jusqu'à 250 €
    "latitude 5500": (170, 225),             # lbc 130-285 €
    "latitude 5590": (145, 190),             # lbc 135-230 €
    "latitude 5580": (130, 180),             # lbc 150-230 €
    "latitude 3410": (130, 175),             # lbc 181 €
    "dell xps 9310": (380, 500),             # lbc i5 500 €, i7 500-700 €
    "dell xps 9380": (190, 260),             # lbc 180-430 €
    "dell xps 9370": (155, 210),             # lbc i5 8 Go 200 €
    "dell xps 9360": (130, 180),             # lbc 120-300 €
    # --- HP EliteBook et ProBook, Microsoft Surface
    "elitebook 840 g1": (75, 110),           # lbc 80-170 €
    "elitebook 840 g2": (85, 125),           # lbc 100-200 €
    "elitebook 840 g3": (110, 150),          # lbc 120-180 €
    "elitebook 840 g4": (125, 170),          # lbc 150-180 €
    "elitebook 840 g5": (170, 225),          # dès 212 €
    "elitebook 840 g6": (180, 240),          # dès 208 €
    "elitebook 840 g7": (220, 290),          # dès 269 €
    "elitebook 840 g8": (275, 355),          # dès 343 €
    "elitebook 850 g3": (120, 160),          # lbc 160-170 €
    "elitebook 850 g5": (175, 230),          # lbc 200-250 €
    "elitebook 850 g6": (175, 230),          # lbc 180-430 €, i5 8/256 200 €
    "elitebook 850 g7": (215, 280),          # lbc 300 € avec 16 Go
    "elitebook 850 g8": (265, 345),          # lbc 385-449 € en i7 16/512
    "elitebook 820 g3": (90, 130),           # lbc 85-180 €
    "elitebook 830 g5": (150, 200),          # lbc 160-260 €
    "elitebook 830 g6": (155, 210),          # dès 188 €
    "elitebook 830 g7": (180, 240),          # dès 208 €
    "elitebook 1040 g4": (115, 155),         # lbc 130 €
    "elitebook x360 1030 g2": (150, 195),    # lbc 170-350 €
    "elitebook x360 1030 g3": (200, 265),    # lbc 200-400 €
    "elitebook x360 1030 g4": (210, 280),    # lbc 200-300 €
    "elitebook x360 1040 g5": (220, 290),    # lbc 280-370 €
    "probook 640 g4": (115, 160),            # lbc 100-180 €
    "probook 450 g4": (90, 130),             # lbc 90-180 €
    "probook 450 g5": (140, 190),            # lbc 120-280 €
    "probook 450 g6": (140, 195),            # lbc 100-275 €
    "probook 450 g7": (190, 250),            # lbc 200-310 €
    "surface pro 3": (65, 100),              # lbc 60-160 €
    "surface pro 4": (80, 125),              # lbc 60-180 €
    "surface pro 5": (140, 185),             # dès 189 €
    "surface pro 6": (160, 215),             # lbc 160-270 €
    "surface pro 7": (250, 330),             # dès 340 €
    "surface pro 8": (380, 480),             # lbc 330-700 €
    "surface go 2": (100, 140),              # lbc 100-170 €
    "surface laptop 2": (180, 240),          # lbc 149-320 €
    "surface laptop 3": (200, 265),          # dès 249 €
    "surface laptop go 2": (200, 265),       # lbc 250-400 €
    # --- PC de bureau et mini PC (sans précision : grand ou petit boîtier)
    "thinkcentre m920q": (155, 210),         # lbc i3 8/256 150 €, i5 16 Go 270 € (vendu)
    "thinkcentre m720q": (125, 175),         # dès 138 €, leboncoin 100-200 €
    "thinkcentre m910q": (120, 165),         # dès 189 €
    "thinkcentre m710q": (85, 120),          # dès 80 €
    "thinkcentre m700": (60, 90),
    "thinkcentre m900": (70, 105),           # lbc i5 8 Go 80 €, reconditionné 199-231 €
    "thinkcentre m920s": (105, 150),         # lbc 130 €
    "thinkcentre m920t": (115, 165),         # reconditionné i7 229 €
    "thinkcentre m910s": (70, 100),          # lbc 80-100 €
    "thinkcentre m720s": (95, 135),          # lbc 80-180 €, i5 8/256 129 €
    "thinkcentre m720t": (100, 145),         # lbc i3 160 €
    "thinkcentre m710s": (65, 95),           # lbc 60-100 €
    "thinkcentre m710t": (70, 105),          # lbc 60-220 €
    "thinkcentre m715q": (85, 130),          # lbc 49-80 € (A10), 215 € (Ryzen 5, 16 Go)
    "thinkcentre m625q": (50, 75),           # lbc 75 €
    "thinkcentre m93p": (60, 90),            # lbc 69-100 €
    "thinkcentre m83": (45, 70),             # lbc 50 €
    "thinkcentre m73": (45, 70),             # lbc 70-130 €
    "thinkcentre m70q": (185, 245),          # dès 218 €
    "thinkcentre m90q": (275, 360),          # dès 339 €
    "thinkcentre m75q": (170, 225),          # dès 235 €
    "thinkcentre m75q gen 2": (250, 330),    # dès 309 €
    "thinkstation p330": (200, 280),         # lbc 150-600 €, i7 32 Go P2000 350 €
    "thinkstation p330 tiny": (230, 310),    # lbc i5 16/256 299 €
    "elitedesk 800 g5 mini": (175, 235),     # lbc 200-249 €
    "elitedesk 800 g4 mini": (150, 205),     # dès 189-196 €
    "elitedesk 800 g4": (120, 170),          # lbc i3 160 €, 200-320 €
    "elitedesk 800 g3 mini": (90, 130),      # lbc 100-150 €
    "elitedesk 800 g3": (65, 100),           # lbc 30-70 € (petite tour), 200 € avec 16 Go
    "elitedesk 800 g2 mini": (70, 100),      # lbc 65-100 €
    "elitedesk 800 g2": (60, 90),            # lbc 65 €, i7 120-145 €
    "prodesk 600 g4 mini": (115, 165),       # lbc 100-180 €, i3 135 €
    "prodesk 600 g3 mini": (85, 125),        # lbc 70-150 €
    "prodesk 400 g4 mini": (110, 155),       # lbc i3 80 €, 200 €
    "optiplex 3020": (38, 60),               # lbc 35-100 €
    "optiplex 3040": (45, 70), "optiplex 3040 micro": (65, 95),      # lbc 50 € ; 100 €
    "optiplex 3050": (65, 100), "optiplex 3050 micro": (75, 110),    # lbc 60-150 €
    "optiplex 3060": (100, 145), "optiplex 3060 micro": (115, 160),  # lbc 85-250 €
    "optiplex 3070 micro": (130, 180),       # lbc 130-220 €, i5 8/256 159 €
    "optiplex 5040": (65, 100),              # lbc 70-150 €
    "optiplex 5060": (110, 155),             # lbc 150 € avec 16 Go (vendu)
    "optiplex 5060 micro": (140, 190),       # dès 189-199 €
    "optiplex 5070": (125, 170), "optiplex 5070 micro": (130, 180),  # lbc 150 €
    "optiplex 7040": (75, 110), "optiplex 7040 micro": (80, 120),    # lbc 65-200 €
    "optiplex 7050": (90, 135), "optiplex 7050 micro": (105, 150),   # lbc 120-160 €
    "optiplex 7060": (130, 180),             # lbc 175-220 €
    "optiplex 7060 micro": (145, 200),       # dès 168-189 €
    "optiplex 7070": (160, 215),             # lbc 375-399 € en i7 ou 32 Go
    "optiplex 7070 micro": (180, 240),       # dès 248 €
    "optiplex 9020": (50, 80), "optiplex 9020 micro": (65, 100),     # lbc 60-90 € ; 90-120 €
    "precision 3630": (180, 250),            # lbc i7 24-32 Go 200-250 €
    # --- Raspberry Pi, NAS sans disque
    "raspberry pi 4 4go": (70, 95),          # lbc 80-130 €
    "raspberry pi 4 8go": (90, 125),         # lbc 90-190 €
    "raspberry pi 5 4go": (95, 130),         # lbc 115-150 €
    "raspberry pi 5 8go": (130, 175),        # lbc 150-250 €
    "synology ds218j": (65, 95),             # lbc 50-150 €
    "synology ds218play": (100, 135),        # lbc 100-210 €
    "synology ds218": (110, 150),            # lbc 100-250 €
    "synology ds218+": (150, 200),           # lbc 160-250 €
    "synology ds220+": (215, 290),           # lbc 290-330 €
    "synology ds920+": (370, 470),           # lbc 450-600 €
    # --- son
    "sony wh-1000xm4": (125, 155),           # dès 159-169 €
    "sony wh-1000xm5": (140, 175),           # dès 179-189 €
    "bose quietcomfort ultra": (140, 185),   # lbc 150-250 €
    "bose quietcomfort 45": (85, 110),       # dès 112 €
    "bose quietcomfort 35": (70, 100),       # lbc 50-160 €, reconditionné 129-134 €
    "bose quietcomfort 25": (35, 55),        # lbc 40-65 €
    "bose 700": (75, 105),                   # lbc 115 €
    "bose soundlink mini 2": (65, 90),       # lbc 70-100 €
    "bose soundlink revolve": (80, 115),     # lbc 80-160 €
    "bose soundlink revolve 2": (100, 140),  # neuve 190 € sur leboncoin
    "bose soundlink revolve +": (120, 165),  # lbc 140-280 €
    "bose soundlink flex": (65, 90),         # lbc 60-110 €
    "bose soundlink micro": (40, 60),        # lbc 40-90 €
    "bose soundtouch 10": (55, 85),          # lbc 65-180 € ; Bose a coupé ses services en 2026
    "bose soundtouch 20": (75, 115),         # lbc 76-230 €
    "bose soundtouch 30": (115, 165),        # lbc 150-300 €
    "marshall emberton": (45, 65),           # lbc 60 €
    "marshall emberton 2": (65, 90),         # lbc 75-95 €
    "marshall emberton 3": (80, 110),        # lbc 90-130 €
    "marshall acton 2": (100, 140),          # lbc 100-170 €
    "marshall acton 3": (115, 160),          # lbc 120-210 €
    "marshall stanmore 2": (135, 180),       # lbc 150-200 €
    "marshall stanmore 3": (155, 210),       # lbc 200 €
    "airpods pro 2": (80, 105),              # dès 113 €, annonces Vinted 80-95 €
    "airpods 2": (28, 40),                   # lbc 35-45 €
    "airpods 3": (50, 70),                   # lbc 55-95 €
    "airpods max": (170, 230),               # lbc 200-300 €
    "homepod mini": (65, 90),                # lbc 60-110 €
    "homepod": (140, 190),                   # lbc 399 € les deux
    "jbl charge 5": (65, 90),                # lbc 60-125 €
    "jbl flip 6": (55, 75),                  # lbc 70-120 €
    "jbl xtreme 3": (90, 125),               # lbc 100-180 €
    "jbl boombox 2": (130, 175),             # lbc 170-300 €
    "sonos era 100": (150, 190),             # annonces 140-200 €
    "sonos beam": (250, 320), "sonos beam 2": (250, 320),
    "sonos move": (250, 330),
    "sonos roam": (120, 160),
    "sonos one": (110, 140),
    "sonos play 1": (90, 130),               # annonces 110-180 €
    "sonos play 3": (65, 90),                # eBay 78 €
    "sonos play 5": (95, 135),               # 1re génération, lbc 90-150 €
    "sonos play 5 gen 2": (240, 320),        # lbc 350-400 €
    "sonos five": (320, 400),                # lbc 260-500 €
    "sonos arc": (320, 410),                 # lbc 260-600 €
    "sonos ray": (95, 130),                  # lbc 100-200 €
    "sonos sub": (270, 370),                 # lbc 210-400 €
    "sonos playbase": (140, 200),            # lbc 110-400 €
    # --- Dyson complet, avec batterie (annonces : V8 119-180 €, V10 140-310 €, V11 220-350 €, V15 380 €)
    "dyson v15": (330, 400), "dyson v12": (230, 290), "dyson v11": (220, 280),
    "dyson v10": (130, 180), "dyson v8": (90, 130), "dyson v7": (60, 90),
    "dyson v6": (50, 80),                    # lbc 50-85 €, 120 € avec batterie neuve
    "dyson dc62": (42, 65),                  # lbc 35-80 €
    "dyson supersonic": (140, 190),          # lbc 150-300 €
    "dyson airwrap": (170, 230),             # lbc 200-280 €
    "dyson am07": (120, 170),                # lbc 150-250 €
    # --- robots, trottinettes, photo
    "thermomix tm6": (480, 620),             # lbc 500-900 €
    "thermomix tm5": (290, 380),             # lbc 290-450 €
    "thermomix tm31": (130, 185),            # lbc 100-390 €
    "roborock s8": (165, 225),               # lbc 150-300 €
    "roborock s7": (95, 130),                # lbc 75-180 €
    "roborock s5 max": (45, 65),             # lbc 45-135 €
    "trottinette xiaomi pro 2": (130, 180),  # lbc 89-350 €, le plus souvent 150-200 €
    "trottinette xiaomi 3": (115, 155),      # lbc 90-220 €
    "trottinette xiaomi 1s": (110, 150),     # lbc 80-200 €
    "trottinette xiaomi essential": (95, 130),                       # lbc 110-180 €
    "trottinette ninebot g30": (175, 235),   # lbc 130-300 €
    "gopro hero 11": (170, 225),             # lbc 200-330 €
    "gopro hero 10": (155, 210),             # lbc 200-290 €
    "gopro hero 9": (110, 150),              # lbc 100-260 €
    "gopro hero 8": (75, 105),               # lbc 60-180 €
    "dji mini 3": (190, 255),                # lbc 190-350 €
    "dji mini 2": (150, 205),                # lbc 120-300 €
    "dji mavic mini": (120, 160),            # lbc 140-330 €
    # --- outils 18 V nus, sans batterie (lbc)
    "makita dhp484": (55, 75), "makita dhp482": (40, 55), "makita dhp453": (35, 50),  # 70-85 €, 40-65 €, 38-65 €
    "makita dtd152": (50, 75), "makita dhr202": (70, 100),                            # 60-95 €, 60-130 €
    "makita dga452": (50, 70), "makita dga504": (70, 100),                            # 60 €, neuve 129 €
    "makita dss610": (75, 105),                                                       # 110 €
    "dewalt dcd796": (50, 70), "dewalt dcd791": (45, 65),                             # 45 € ; 64 € avec batterie
    "dewalt dcf887": (60, 85), "dewalt dcg405": (60, 85),                             # 90 € ; 85 €
    # --- imprimantes 3D (leboncoin : V3 SE 110-130 €, V2 70-150 €, Ender 3 50-80 €)
    "ender 3 s1": (110, 150), "ender 3 s1 pro": (110, 150),
    "ender 3 v3": (110, 140), "ender 3 v3 se": (110, 140), "ender 3 v3 ke": (110, 140),
    "ender 3 v2": (80, 120),
    "ender 3": (50, 80), "ender 3 pro": (50, 80),
    "bambu lab a1 mini": (125, 165),         # lbc 110-170 €
    "bambu lab a1": (185, 245),              # lbc 190-300 €
    "bambu lab p1s": (260, 340),             # lbc 325 €, 450 € avec AMS
}

# Même prix sous un autre nom : première génération, version à processeur AMD (EliteBook 845, ProBook 455).
_SAME_PRICE = ((re.compile(r"^(thinkpad \w+) gen 1$"), r"\1"),
               (re.compile(r"^elitebook 8([345])5 (g\d+)$"), r"elitebook 8\g<1>0 \2"),
               (re.compile(r"^probook 4([345])5 (g\d+)$"), r"probook 4\g<1>0 \2"))

Row = tuple[tuple[str, ...], tuple[str, ...], int, int]  # (mots tous présents, mots exclus, bas €, haut €)


def _custom_rows(config: dict[str, Any] | None) -> tuple[Row, ...]:
    """Repères ajoutés dans config.yaml (`analyzer.reference_prices`), prioritaires sur la table intégrée."""
    extra = []
    for row in ((config or {}).get("analyzer") or {}).get("reference_prices") or []:
        try:
            words = tuple(tidy(str(row["match"])).split())
            sauf = tuple(tidy(str(w)) for w in row.get("sauf") or [])
            extra.append((words, sauf, int(row["low"]), int(row["high"])))
        except (KeyError, TypeError, ValueError):
            continue  # ligne mal écrite : ignorée
    return tuple(extra)


def reference_price(title: str, config: dict[str, Any] | None = None, description: str = "") -> tuple[int, int] | None:
    """Fourchette (bas, haut) en € du modèle vendu ; None pour un jeu, un accessoire, une pièce ou un modèle absent de
    la table."""
    return _lookup(title, model_of(title, description) or "", _custom_rows(config))


@lru_cache(maxsize=8192)  # l'interface redemande sans cesse les mêmes titres
def _lookup(title: str, model: str, custom: tuple[Row, ...]) -> tuple[int, int] | None:
    if accessory_kind(title):
        return None
    if custom:
        # Le modèle reconnu s'ajoute au titre : « Lenovo T480 i5 » (sans « thinkpad ») répond aussi à « thinkpad t480 ».
        text = re.sub(r"(\d)(go|gb|to|tb)\b", r"\1 \2", f"{tidy(title)} {model}")  # « 512GB » → « 512 gb »
        for words, excluded, low, high in custom:
            if all(first_keyword(text, [w]) for w in words) and not (excluded and first_keyword(text, list(excluded))):
                return low, high
    if model in MODELS:
        return MODELS[model]
    return next((MODELS[other] for name, same in _SAME_PRICE
                 if (found := name.match(model)) and (other := found.expand(same)) in MODELS), None)
