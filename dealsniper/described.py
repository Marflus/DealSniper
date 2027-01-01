"""Modèle vendu quand le titre reste vague : la description, elle, le dit souvent.

« MacBook Air 13" (2020) » vaut 250 € en Intel et 400 € avec la puce M1 ; « PC portable Lenovo », de 60 à 400 €. Ces
annonces sont les moins disputées. Le modèle est cherché dans la description de trois façons :
- un champ : « Modèle : iPhone 12 Pro » (Vinted et leboncoin le donnent dès la liste) ;
- un nom complet : « il s'agit d'un ThinkPad T480 » ;
- le détail qui manque au titre : « puce M1 », « année 2017 », « 3e génération », « écran 16 pouces ».

Au moindre doute, le titre garde le dernier mot. Un nom doit être présenté comme l'objet vendu (« Vends… », « C'est
un… », début de phrase) : le vendeur parle aussi de l'appareil qu'il s'est acheté, de ceux qui sont compatibles, de ses
autres annonces. Deux modèles cités, ou une marque contraire au titre : rien n'est retenu.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from typing import NamedTuple

from .catalog import APPLE_NUMBERS, bare, flat, known_model, models_in
from .utils.products import accessory_kind
from .utils.text import tidy

READ = 600  # caractères lus : ensuite viennent les autres annonces du vendeur, les conditions de vente…


def _words(*choices: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{'|'.join(choices)})\b")


# ---------- Ce que le titre laisse possible ----------

_LAPTOPS = "thinkpad|thinkbook|latitude|precision|dell xps|elitebook|probook|zbook|macbook|surface"
_DESKTOPS = "thinkcentre|thinkstation|optiplex|precision|elitedesk|prodesk|hp z|imac|mac mini"
_PHONES = r"iphone|galaxy (?:s|a|m|note|z)|google pixel \d|redmi|oneplus"
_TOOLS = "makita|dewalt|hikoki|metabo|ryobi|milwaukee"
_CARDS = "rtx|gtx|rx"
_NONE = r"(?!)"  # aucun modèle du catalogue
# Mot du titre → modèles qu'il peut désigner. Un titre qui en contient plusieurs doit convenir à tous.
_CAN_BE = {
    r"(?:pc|ordinateurs?|ordi) portables?|laptop|notebook|ultrabook": _LAPTOPS,
    r"pc|ordinateurs?|ordi": f"{_LAPTOPS}|{_DESKTOPS}",
    r"mini pc|unite centrale|pc (?:de )?bureau|pc fixe|tour": _DESKTOPS,
    r"telephones?|smartphones?": _PHONES,
    r"tablettes?": "ipad|galaxy tab|surface",
    r"consoles?": "ps|xbox|nintendo|super nintendo|game boy|sega|steam deck|wii|rog ally|legion go",
    r"montres?": r"\w+ watch|google pixel watch|garmin",
    r"casques?|ecouteurs?": "bose (?:quietcomfort|700)|sony w|marshall|airpods|meta quest",
    r"enceintes?|barre de son": "bose sound|sonos|jbl|marshall|homepod",
    r"aspirateurs?": r"dyson (?:v|dc|360)|roborock|roomba",
    r"perceuses?|visseuses?|meuleuses?|perforateurs?|scies?|boulonneuses?|outils?|outillage": _TOOLS,
    r"trottinettes?": "trottinette", r"drones?": "dji", r"cartes? graphiques?": _CARDS, "nas": "synology",
    r"appareils? photos?|reflex|hybride": "canon|nikon|sony a", r"imprimantes?": "ender|bambu",
    r"robots? (?:cuisine|cuiseur|menager)s?": "thermomix",
    r"^ecrans?|moniteurs?|tele|television|televiseurs?|tv|radio|autoradio|gps": _NONE,
    # marques
    "lenovo": "think|legion go", "dell": "latitude|precision|optiplex|dell",
    "hp": "elite|pro(?:book|desk)|zbook|hp", "microsoft": "surface|xbox", "samsung": "galaxy", "google": "google",
    "apple|mac": "macbook|imac|mac mini|ipad|iphone|airpods|homepod|apple", "sony": "ps|sony",
    "nintendo": "nintendo|super nintendo|game boy|wii", "xiaomi": "redmi|trottinette xiaomi",
    "ninebot|segway": "trottinette ninebot", "thermomix|vorwerk": "thermomix",
    "asus|msi|gigabyte|sapphire|zotac|palit|evga": f"{_CARDS}|rog",
    r"acer|toshiba|fujitsu|medion|huawei|honor|oppo|motorola|nokia|wiko|lg|philips|panasonic|packard bell|rowenta|"
    r"bosch|parkside|einhell|beats|jabra|logitech|chromebook|ideapad|vivobook|zenbook|inspiron|vostro|pavilion": _NONE,
    # gammes
    "xps": "dell xps", "watch": r"\w+ watch|google pixel watch", "pixel": "google pixel", "playstation": "ps",
    "switch": "nintendo switch", "quest": "meta quest",
    **{name: name for name in (
        "thinkpad", "thinkbook", "thinkcentre", "thinkstation", "latitude", "precision", "optiplex", "elitebook",
        "probook", "zbook", "elitedesk", "prodesk", "macbook", "macbook air", "macbook pro", "imac", "mac mini",
        "ipad", "ipad air", "ipad pro", "ipad mini", "iphone", "airpods", "homepod", "surface", "surface pro",
        "surface laptop", "surface go", "surface book", "galaxy", "xbox", "steam deck", "sonos", "bose", "marshall",
        "jbl", "dyson", "roborock", "roomba", "garmin", "gopro", "dji", "synology", "raspberry", "canon", "nikon",
        *_TOOLS.split("|"))}}
_ALLOWED = tuple((_words(words), re.compile(f"(?:{models})")) for words, models in _CAN_BE.items())
_KNOWN_KIND = _words(*_CAN_BE)


def _fits(title: str, model: str) -> bool:
    """« PC portable Lenovo » peut être un ThinkPad T480, pas un EliteBook ; « Lot de câbles » n'est aucun modèle."""
    allowed = [models for words, models in _ALLOWED if words.search(title)]
    return bool(allowed) and all(models.match(model) for models in allowed)


def _sharper(before: str, after: str) -> bool:
    """« iphone 12 pro » précise « iphone 12 » ; « macbook air m1 », « macbook air 2020 » (sorti avec deux puces)."""
    return set(before.split()) < set(after.split()) or bool(
        before.startswith("macbook") and before.endswith(" 2020") and after == before.replace("2020", "m1"))


# ---------- Ce qu'il sous-entend dans la description ----------

# Nom à placer devant un numéro donné à part : « iPhone », puis « Modèle : 12 Pro ». La gamme passe avant la marque.
_LINE = _words(r"macbook(?: (?:air|pro))?", "imac", "mac mini", r"ipad(?: (?:air|pro|mini))?", "iphone", "apple watch",
               r"airpods(?: pro)?", r"surface(?: (?:pro|laptop|go|book))?", "thinkpad", "thinkbook", "thinkcentre",
               "thinkstation", "latitude", "precision", "optiplex", "elitebook", "probook", "zbook", "elitedesk",
               "prodesk", "galaxy", "pixel", "playstation", "xbox", "switch", "steam deck")
_BRAND = _words("lenovo", "dell", "hp", "samsung", "sony", "sonos", "marshall", "jbl", "dyson", "roborock", "roomba",
                "garmin", "gopro", "dji", "thermomix", _TOOLS)
# Sans ces mots, un numéro ne veut rien dire : « T480 i5 » chez Lenovo, « Mi Pro 2 » pour une trottinette.
_CONTEXT = _words("lenovo", "dell", "hp", "samsung", "sony", "nintendo", "marshall", "trottinette", "xiaomi", "ninebot",
                  "nas", "synology", "casque", "vr")
# Nom du titre → ses formes courtes : « C'est un 13 Pro », « Air 3 - 64 Go », « Hero 9 », « S21 ».
_SHORT = {words: (_words(words), re.compile(rf"(?<!{words.split('|')[-1]} )\b(?={short})")) for words, short in {
    "iphone": r"(?:1[1-7]|[678]|xr|xs|se) (?:pro|mini|plus|max|(?:64|128|256|512) ?g[ob])\b",
    "ipad": r"(?:air|mini|pro) \d",
    "samsung|galaxy": r"(?<!samsung )(?:s(?:[89]|[12]\d)|a[0-7]\ds?|note ?\d{1,2}|z (?:flip|fold))\b",
    "raspberry": r"pi ?\d", "gopro": r"hero ?\d", "thermomix": r"tm ?\d",
    "sonos": r"(?:one|five|beam|arc|ray|roam|move|play ?\d|playbar|playbase)\b",
    "jbl": r"(?:charge|flip|xtreme|clip|pulse|boombox) ?\d\b(?! ?h)", "dyson": r"(?:v ?(?:[6-8]|1[0-5])|sv\d\d)\b",
    "dji": r"(?<!mavic )(?:mavic|(?:mini|air|avata|action|pocket) \d)\b",
    "garmin": r"(?:fenix|forerunner|venu|epix|instinct|vivoactive|edge) \d",
    **{brand: r"[a-z]{2,4}\d{3}" for brand in ("makita", "dewalt", "hikoki", "metabo", "ryobi")}}.items()}


# ---------- Ce que la description dit de l'objet vendu ----------

# Mots-clés pour les moteurs de recherche : tous les modèles y passent.
_KEYWORDS = re.compile(r"#\w|\b(?:mots?[ -]cles?|tags?|hashtags?|recherches?) ?:")
_SENTENCE = re.compile(r"[!?;|•*…]+|\.(?!\d)|\s[-–—]\s")
_CLAUSE = re.compile(r",(?!\d)|:(?!\d)|[()\[\]]")
_TRADED = _words("en echange", "en reprise")  # « Galaxy S21 en échange »
# Le vendeur parle d'autre chose jusqu'à la fin de la phrase : « j'ai pris un modèle plus récent, puce M3 »…
_ANOTHER = "|".join((
    r"compatib\w*(?! (?:avec )?(?:windows|win ?1|w1[01]|linux|mac ?os|ubuntu|usb|bluetooth|wifi|office))",
    r"echang\w*", "troc", "cherche", "recherche(?= une?)", r"j ai(?: \w+)?(?= une?\b(?!.{0,60} vendre))",
    r"achet\w*(?= (?:une?|des|le|la|l)\b(?! (?:an|mois|peu|fois)))", "pass(?:e|er|ant|age) (?:a|au|sur|chez|vers)",
    r"remplac\w*(?= (?:par|mon|ma|le|la|l|une?|d)\b)", r"pour (?:\w+ )?(?:prendre|acheter|financer|passer|changer)",
    r"(?:suite|cause|apres)(?: \w+){0,3} (?:achat|passage|changement|upgrade)", r"vend\w* (?:aussi|egalement)",
    r"(?:aussi|egalement)(?: (?:en|a))? (?:vend\w*|vente|dispo\w*)",
    r"(?:autres?|mes|nos) (?:annonces?|articles?|ventes?|modeles?|produits?)"))
# … ou revient à ce qu'il vend.
_OURS = "vends?|vend|vendre|vente|cede|separe|propose|il s agit|c est|voici|mais"
_TURN = re.compile(rf"\b(?:(?P<another>{_ANOTHER})|(?P<ours>{_OURS}))\b")

# Un nom doit être présenté comme l'objet vendu : « Vends iPhone 13 Pro », « C'est un 13 Pro », « Modèle : 13 Pro »,
# début de phrase ; pas « Testé avec un iPhone 13 Pro ». Devant lui, seulement des mots qui ne changent rien au sens.
_PLAIN = "|".join((
    r"bonjour|bonsoir|salut|hello|coucou|je|j|vends?|vend|vendre|vente|cede|propose|separe|voici|mais|mets?|a|en|mon|ma",
    r"mes|ce|cet|cette|ces|il|elle|s|agit|c|est|d|de|du|des|une?|les?|la|l|beau|bel|belle|magnifique|superbe|jolie?",
    r"petite?|grande?|super|excellente?|bon|bonne|tres|parfaite?|neuf|neuve|propre|impeccable|puissante?|robuste|fiable",
    r"reconditionnee?|grade|fonctionnement|fonctionnel(?:le)?",
    r"legere?|ultra|compacte?|rapide|performante?|professionnel|pro|gamer|gaming|etat|general|occasion|consoles?|jeux?",
    r"video|pc|ordinateurs?|ordi|portables?|laptop|ultrabook|mini|fixe|bureau|unite|centrale|station|travail|tour",
    r"telephones?|smartphones?|mobile|tablettes?|tactile|montres?|connectee|casques?|ecouteurs|enceintes?|bluetooth",
    r"aspirateurs?|balai|robots?|sans fil|perceuses?|visseuses?|meuleuses?|machine|outils?|trottinettes?|electrique",
    r"drones?|cartes?|graphiques?|nas|serveur|vr|modele|reference|ref|numero|version|exacte?|annonce|titre|nom|marque",
    r"appareil|produit|article|euros?|pouces?|go|gb|to|ram|ssd|core|intel|i[3579]|noire?|blanche?|gris|grise|\d+|mi|tiny",
    r"donc|apple|microsoft|nintendo|google|xiaomi|ninebot|asus|msi|synology|diskstation|bose|sm|cyclone",
    _BRAND.pattern, _LINE.pattern))
_PRESENTED = re.compile(rf"(?:^|, )(?:(?:{_PLAIN}) )*$")
_OR = re.compile(rf" (?:ou|et|\+|puis) (?:(?:{_PLAIN}) )*$")  # « T470 ou T480 »
# Un appareil est nommé : par sa gamme, ou par une référence (« T470 », « DHP484 »).
_DEVICE = re.compile(rf"{_LINE.pattern}|\b(?:ps\d|raspberry(?: pi)?|sonos \w+|x1 \w+|[a-z]{{1,4}}\d{{2,4}}[a-z]?)\b")
# Un détail est donné au fil du texte ; un de ces petits mots devant lui montre qu'il est celui d'un autre appareil :
# « j'ai pris la… », « remplacé par la… », « moins rapide que la… », « housse pour… ».
_ELSEWHERE = _words(
    "je|j|on|nous|me|m|vous|votre|vos|son|sa|ses|leurs?|qui", r"pas|ni|non|n|ne|jamais|aucune?|sans(?! fil| lecteur)",
    "que|qu|comme|moins|mieux|meilleure?|aussi|egalement|autres?|memes?|types?|genre|style",
    "pour|par|contre|vers|chez|sur|avant|apres|depuis|aux?|a (?:la|l|une?)",
    r"car|si|quand|suite|cause|achat|upgrade|attend\w*|garde|existe|equivalente?|compatib\w*",
    "nouveau|nouvel|nouvelle|derniere?|prochaine?|futur|ancien(?:ne)?",
    "fils|fille|femme|mari|copine|copain|pere|mere|frere|soeur",
    "chargeurs?|housses?|coques?|sacoches?|etuis?|docks?|manettes?|jeux?|bracelets?|supports?|batteries?|claviers?|"
    "stylets?|pencil|crayon")


def about_it(description: str) -> list[str]:
    """Passages qui parlent de l'objet vendu, sans ponctuation, sauf « , » entre deux propositions."""
    text = tidy(description)
    if keywords := _KEYWORDS.search(text):
        text = text[:keywords.start()]
    passages = []
    for sentence in _SENTENCE.split(text):
        clauses = [clause for clause in map(bare, _CLAUSE.split(sentence)) if not _TRADED.search(clause)]
        sentence, ours, start = " , ".join(clauses), True, 0
        for turn in _TURN.finditer(sentence):
            if ours:
                passages.append(sentence[start:turn.start()])
            ours, start = turn.lastgroup == "ours", turn.start()
        if ours:
            passages.append(sentence[start:])
    return [text for passage in passages if (text := " ".join(passage.split()).strip(" ,"))]


def _until_another(passage: str) -> str:
    """Le passage jusqu'à l'appareil cité sans être présenté : la suite parle de lui (« testé avec un MacBook M1 »)."""
    end = 0
    for device in _DEVICE.finditer(passage):
        if not _PRESENTED.search(passage[:device.start()]) and not _OR.search(passage[end:device.start()]):
            return passage[:device.start()]
        end = device.end()
    return passage


def _presented(passage: str) -> list[str]:
    """Modèles présentés comme l'objet vendu."""
    names: list[str] = []
    end = 0
    for start, name in models_in(passage):
        if _PRESENTED.search(passage[:start]) or (names and _OR.search(passage[end:start])):
            names.append(name)
            end = start
    return names


# ---------- Le détail qui manque au titre ----------

class _Detail(NamedTuple):
    pattern: re.Pattern[str]
    wording: str = "{}"                       # tel que le catalogue le comprend
    unless: re.Pattern[str] | None = None     # ce qui, avant lui, montre qu'il parle d'autre chose
    against: re.Pattern[str] | None = None    # ce qui le contredit, où que ce soit
    several: bool = False                     # plusieurs écritures d'une même information : la première suffit

    def found(self, texts: list[str]) -> list[str]:
        return [m[m.lastindex or 0] for text in texts for m in self.pattern.finditer(text)
                if not _ELSEWHERE.search(before := text[text.rfind(",", 0, m.start()) + 1:m.start()])
                and not (self.unless and self.unless.search(before))]


def _detail(pattern: str, wording: str = "{}", unless: str = "", against: str = "", several: bool = False) -> _Detail:
    return _Detail(re.compile(pattern), wording, re.compile(unless) if unless else None,
                   re.compile(against) if against else None, several)


_CHIP = _detail(r"\b(m[1-5](?: (?:pro|max|ultra))?)\b(?! ?(?:ssd|nvme|sata|2280))",
                unless=r"\b(?:ssd|nvme|slot|port|format|vis) $", against=r"\b(?:intel|i[357])\b")
# « Office 2019 », « acheté fin 2019 », « garantie jusqu'à fin 2026 », « 12/03/2021 » : pas l'année du modèle.
_MADE = _detail(r"\b(20[012]\d)\b(?! ?(?:euros?|mhz|mah|go))",
                unless=r"\b(?:office|windows|word|excel|adobe|photoshop|autocad|achete\w*|facture|garantie?|jusqu\w*|"
                       r"changee?|remplacee?|revisee?|repare\w*|reconditionne\w*|neuf|neuve)\b"
                       r"(?:(?!\b(?:modele|annee|de|20\d\d) ).)*(?:\bde )?$")
_RANK = _detail(r"\b(\d{1,2})(?:e|eme|ere|nd|rd|th|st) gen|\bgen(?:eration)? ?(\d{1,2})\b", "gen {}",
                unless=r"\b(?:i[3579]|intel|core|processeur|cpu|ryzen)(?: [\w.,]+){0,3} (?:de )?$")
_INCHES = _detail(r"\b(1[1-7]|2[0-7])(?:[., ]\d)? ?(?:pouces?|inch)", "{} pouces",
                  unless=r"\b(?:moniteur|externe|sac|second)\b")
_NUMBER = _detail(rf"\b({'|'.join(APPLE_NUMBERS)})\b")
_CPU = _detail(r"\b(i[3579] ?1?\d{4}\w{0,2}|ryzen \d (?:pro )?\d{4}\w?|i[3579] (?:de )?\d{1,2}(?:e|eme|th) gen|"
               r"i[3579] gen(?:eration)? ?\d{1,2})", several=True)
_FORMAT = _detail(r"\b(?:format|version|modele|boitier|pc|ordinateur|unite) (micro|mini|tiny|mff|usff|dm)\b"
                  r"(?! ?(?:tour|tower))|\b(micro|mini)(?= (?:pc|ordinateur|format)\b)|\b(mff|usff)\b", several=True)
_WITH_BATTERY = _detail(
    r"\b(?:avec|et|\+|fournie?|livree?|comprend|\d|une|deux|ses) (?:avec |de )?(?:une |deux |ses |sa |\d )?"
    r"(batterie|accu)s?\b", "avec {}", several=True,
    against=r"\bsans (?:batterie|accu)|\b(?:batteries?|accus?) (?:non|pas|en option|a part)|\bnue?\b|"
            r"\bfonctionne avec")
_NO_CARD = r"\b(?:sd|cartes?)(?: \w+)?(?: de)? $"  # « + carte SD 512 Go »
_GB = r"(?:go|gb)\b(?! (?:micro|sd))"
# Modèle déjà trouvé → (ce que la description doit contenir pour être lue, détails qui le précisent). Un titre plus
# précis que ceux-ci n'est jamais complété.
_MISSING = tuple((re.compile(name), re.compile(clue), details) for name, (clue, details) in {
    r"macbook(?: air| pro)?$": (r"m ?[1-5]|20[012]\d|a\d{4}", (_CHIP, _MADE, _INCHES, _NUMBER)),
    r"macbook (?:air|pro) 2020$": (r"m1|a233[78]", (_CHIP, _NUMBER)),
    r"macbook pro (?:201\d|m[12])$": (r"1[456]|m[12] ", (_CHIP, _INCHES)),
    r"imac$|mac mini$": (r"m ?[1-5]|20[012]\d", (_CHIP, _INCHES, _MADE)),
    r"ipad(?: (?:air|mini))?$": (r"g[eé]n|20[012]\d|m ?[1-5]|a\d{4}", (_NUMBER, _RANK, _MADE, _CHIP)),
    r"ipad pro(?: 11| 12\.9| 20\d\d| m\d)?$": (r"g[eé]n|20[012]\d|m ?[1-5]|1[123]", (
        _detail(r"\b(11|12[ .]9|13)(?: ?(?:pouces?|inch)\b| 20\d\d| m\d)"), _CHIP, _RANK, _MADE)),
    r"iphone se$": (r"g[eé]n|20[12]\d", (_RANK._replace(wording="{}"), _MADE)),
    r"iphone 1[1-9]$": (r"pro|mini|plus|max", ()),
    r"galaxy s\d\d$": (r"ultra|plus|\+|fe", ()),
    r"apple watch$": (r"s[eé]rie|ultra|se\b", (
        _detail(r"\bseries? ?(\d{1,2})\b", "series {}"), _detail(r"\b(ultra(?: ?[23])?)\b", unless=" sim $"),
        _detail(r"\b(se(?: [23])?)(?:e|eme|nd|rd)?(?= gen| 4[0-4] ?mm| gps| 20\d\d|$)"))),
    r"airpods(?: pro)?$": (r"\d|pro|max", (_RANK,)),
    r"surface pro$": (r"\d", (_detail(r"\b(1631|1724|1796|1807|1866|1960|1961|1983)\b"),)),
    r"thinkpad x1$": (r"carbon|yoga|nano|extreme", ()),
    r"thinkpad (?:[tlpe]1[3-6][sv]?|x13s?|x1 \w+|p1)$": (r"g[eé]n|i[3579]|ryzen|20[12]\d", (_RANK, _CPU, _MADE)),
    r"(?:elitebook|probook|zbook)(?: \w+)? \d+$": (r"g\d", (_detail(r"\b(g\d{1,2})\b"),)),
    r"optiplex \d+$|(?:elitedesk|prodesk) \d+ g\d$": (r"micro|mini|tiny|mff|dm", (_FORMAT,)),
    r"steam deck(?: oled)?$": (r"oled|\d", (
        _detail(r"\b(oled)\b"),
        _detail(rf"\b(64|256|512) ?{_GB}", "{} go", unless=_NO_CARD),
        _detail(r"\b(1) ?t[ob]\b(?! (?:micro|sd))", "{} to", unless=_NO_CARD))),
    r"nintendo switch$": (r"oled|lite|switch 2", (_detail(r"\b(oled|lite)\b"),)),
    r"ps5$": (r"digi|num[eé]ri|sans lecteur|pro", (
        _detail(r"\b(?:version|edition|modele|console|ps5|slim) (digital|numerique)|\b(sans lecteur)\b(?! de carte)",
                unless=r"\bjeux?\b.{0,40}$", several=True),)),
    r"ps4$|xbox one$": (r"pro|one [sx]", ()),
    r"raspberry pi [45]$": (r"\d ?g", (_detail(rf"\b(1|2|4|8|16) ?{_GB}", "{} go", unless=_NO_CARD),)),
    r"sonos (?:beam|move|roam|play 5)$": (r"g[eé]n|2", (_RANK,)),
    rf"(?:{_TOOLS}) \S+$": (r"batterie|accu", (_WITH_BATTERY,)),
}.items())


def _only(values: Iterable[str]) -> str:
    """La seule valeur citée, ou la plus précise si les autres la commencent (« m1 », « m1 pro ») ; "" si on hésite."""
    found = set(values)
    longest = max(found, key=len, default="")
    return longest if all(re.match(rf"{re.escape(value)}(?!\d)", longest) for value in found) else ""


def _completed(name: str, title: str, passages: list[str]) -> list[str]:
    """Modèles possibles d'après ce nom et les détails donnés ailleurs : « macbook air 2020 » et « puce M1 »."""
    texts = [title, *passages]
    told = []
    for detail in next((details for pattern, _, details in _MISSING if pattern.match(name)), ()):
        if not (found := detail.found(texts)):
            continue
        value = found[0] if detail.several else _only(found)
        if not value or (detail.against and any(map(detail.against.search, texts))):
            return []  # deux puces, deux années… : laquelle est la sienne ?
        told.append(detail.wording.format(value))
    return [model for base in (title, name) if told
            for _, model in [next(models_in(f"{base} {' '.join(told)}"), (0, ""))] if model]


# ---------- Le modèle ----------

_VALUE = re.compile(r"\b(?:modele|reference|ref|version(?! \d\b))"
                    r"(?: (?:,|exacte?|est|le|la|l|du|de|une?|pc|ordinateur))* ([^,]{2,44})")


@lru_cache(maxsize=8192)  # relu à chaque affichage de la liste
def _described(title: str, description: str, model: str) -> str:
    """Modèle d'une annonce au titre vague (`title` : déjà passé par `flat` ; `model` : ce qu'il dit, ou ""), "" si la
    description n'apprend rien de sûr."""
    passages = [text for passage in about_it(description) if (text := _until_another(passage))]
    line = _LINE.search(title) or _BRAND.search(title)
    before, context = line.group() if line else "", " ".join(_CONTEXT.findall(title))
    short = [(form, words.split("|")[-1]) for words, (named, form) in _SHORT.items() if named.search(title)]

    def possible(names: Iterable[str]) -> set[str]:
        return {name for name in names if (_sharper(model, name) if model else _fits(title, name))}

    def field(value: str) -> str:
        """« Modèle : iPhone 12 Pro », ou « Modèle : 12 Pro » quand le titre dit « iPhone »."""
        texts = (value, *(f"{base} {value}" for base in (before, model) if base))
        return next((names[0] for text in texts if (names := _presented(text))), "")

    cited: list[str] = []
    for text in passages:
        for form, name in short:
            text = form.sub(f"{name} ", text)
        cited += _presented(f"{context} {text}".strip())
    fields = [field(m[1]) for text in passages for m in _VALUE.finditer(text) if _PRESENTED.search(text[:m.start()])]
    names = possible(cited) if model not in fields or not model else set()
    if any(model and name.split()[0] == model.split()[0] and name != model and not _sharper(model, name)
           and not _sharper(name, model) for name in cited) \
            or (len(names) > 2 and all(name.startswith(("iphone", "galaxy")) for name in names)):
        return _only(possible(fields))  # d'autres appareils de la même famille, ou une liste : « iPhone 13, 13 Pro… »
    found = _only({*possible(fields), *names}) or _only(possible(fields))
    if names and not found:
        return ""
    if not (name := found or model or before):
        name = next((m.group() for text in passages for m in _LINE.finditer(text)), "")
    better = [more for more in _completed(name, title, passages)
              if (_sharper(found or model, more) if found or model else _fits(title, more))]
    return max(better, key=len, default=found)


@lru_cache(maxsize=16384)
def _to_complete(title: str) -> tuple[str, re.Pattern[str] | None] | None:
    """(ce que dit le titre, ce que la description doit contenir pour le préciser) ; None si le titre se suffit."""
    model = known_model(title) or ""
    clue = next((clue for pattern, clue, _ in _MISSING if pattern.match(model)), None)
    if not clue and (model or not _KNOWN_KIND.search(flat(title))):
        return None  # modèle précis, ou objet d'un autre genre
    return None if accessory_kind(title) else (model, clue)  # « Housse MacBook Air » : rien à préciser


def model_of(title: str, description: str = "") -> str | None:
    """Clé du modèle vendu : celui du titre, précisé par la description quand il reste vague ; None s'il est inconnu."""
    missing = _to_complete(title) if description else None
    if missing is None:
        return known_model(title)
    model, clue = missing
    start = description[:READ]
    if clue and not clue.search(start.lower()):
        return model
    return _described(flat(title), start, model) or model or None


# Écriture des marques et des gammes ; les autres mots prennent une majuscule.
_WRITTEN = {
    "thinkpad": "ThinkPad", "thinkbook": "ThinkBook", "thinkcentre": "ThinkCentre", "thinkstation": "ThinkStation",
    "optiplex": "OptiPlex", "elitebook": "EliteBook", "elitedesk": "EliteDesk", "probook": "ProBook",
    "prodesk": "ProDesk", "zbook": "ZBook", "macbook": "MacBook", "imac": "iMac", "ipad": "iPad", "iphone": "iPhone",
    "airpods": "AirPods", "homepod": "HomePod", "gopro": "GoPro", "quietcomfort": "QuietComfort",
    "soundlink": "SoundLink", "soundtouch": "SoundTouch", "dewalt": "DeWalt", "x360": "x360", "batterie": "batterie",
    **{word.lower(): word for word in ("HP", "DJI", "JBL", "RTX", "GTX", "RX", "OLED", "PS", "PSP", "XPS", "ROG", "SP",
                                       "XL", "XR", "XS", "XT", "FE", "SE")}}
_STORAGE = re.compile(r"\b(\d+)(go|to)\b")


def _written(word: str) -> str:
    if word in _WRITTEN or word.isalpha():
        return _WRITTEN.get(word) or word.capitalize()
    if word[0].isdigit() and not word.endswith("ds"):  # iPhone 16e, Pixel 7a ; mais Nintendo 3DS
        return word
    return re.sub(r"(?<=\d)[SQT]$", lambda m: m[0].lower(), word.upper())  # ThinkPad T480s, ThinkCentre M920q


def told_model(title: str, description: str) -> str:
    """Modèle que seule la description donne, écrit au propre (« MacBook Air M1 ») ; "" si le titre le disait déjà."""
    model = model_of(title, description)
    if not model or model == known_model(title):
        return ""
    words = (_written(word) for word in _STORAGE.sub("", model).split())
    return " ".join((*words, *(f"{size} {unit.capitalize()}" for size, unit in _STORAGE.findall(model))))
