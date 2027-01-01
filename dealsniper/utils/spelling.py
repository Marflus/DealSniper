"""Noms d'appareils remis au propre : « Mac boock Air13 », « HP Elite Book », « IPhone13pro », « Thinpad », « Play 4 ».

Une annonce mal écrite est une bonne affaire de plus : peu d'acheteurs la trouvent. Sans ce module, elle était écartée
« hors catégorie » ou estimée sans la cote de son modèle.

Une seule faute de frappe est tolérée, sur des noms longs, jamais sur la première lettre : « altitude » n'est pas une
Latitude, ni une montre « Swatch » une Switch.
"""

from __future__ import annotations

import re
from functools import lru_cache

# Aucun mot courant (français, anglais, espagnol, italien, allemand, néerlandais) n'en est à une faute près, sauf
# NOT_A_TYPO : vérifié sur 1,3 million de mots.
_LONG_NAMES = """thinkpad thinkcentre thinkstation lenovo ideapad latitude optiplex alienware elitebook elitedesk
probook prodesk vivobook zenbook chromebook macbook iphone airpods playstation nintendo samsung xiaomi huawei raspberry
dyson airwrap roborock thermomix dewalt milwaukee marshall soundlink soundtouch quietcomfort sennheiser panasonic"""
_NAMES = _LONG_NAMES.split()
NOT_A_TYPO = {"dylon", "dealt", "procook"}  # teinture textile, mot anglais, casseroles
# Trop courts pour tolérer une faute : seulement recollés (« X Box », « Go Pro », « I Phone »).
_SHORT = {"xbox", "ipad", "ipod", "imac", "zbook", "gopro"}
_MISSPELT = {
    **dict.fromkeys(("swich", "swicth", "swtich", "swith", "switsh", "swhitch", "suitch", "switche"), "switch"),
    **dict.fromkeys(("makitta", "maquita", "mackita", "makyta", "makitha"), "makita"),
    **dict.fromkeys(("whatch", "wacth", "wathc"), "watch"),
}
# Nom coupé en deux : « Think Pad », « Mac boock », « I-Phone ».
_CUT = re.compile(r"(?<![a-z0-9])(think|mac|elite|pro|opti|play|air|sound|quiet|idea|vivo|zen|chrome|alien|de|go|[xiz])"
                  r"[ -]([a-z]{3,})")
_LONG_WORD = re.compile(r"[a-z]{5,}")
# « iphone13 », « surface pro7 » : espace avant le numéro ; « 13pro », « s21ultra », « ps5slim » : après.
_STUCK = re.compile(
    r"(?<=\d)(?=(?:pro|max|mini|plus|ultra|slim|lite|fe|tiny|micro|oled|digitale?)(?![a-z]))"
    r"|(?<![a-z0-9])(iphone|ipad|macbook|imac|airpods|thinkpad|thinkcentre|elitebook|probook|elitedesk|prodesk|zbook|"
    r"latitude|optiplex|precision|surface|laptop|pixel|switch|series?|watch|hero|air|pro|mini|max|plus|play|era|go)(?=\d)"
    r"|(?<=iphone)(?=(?:x[rs]?|se)(?![a-z]))|(?<=\bpro)(?=max\b)")
# Façons de parler : (ce qu'il faut lire dans le texte, expression, écriture retenue).
_HABITS = tuple((clue, re.compile(pattern), right) for clue, pattern, right in (
    ("ps ", r"(?<![a-z0-9])ps (?=[1-5](?![\d.,]))", "ps"),                                    # « PS 4 »
    ("serie ", r"(?<=xbox )serie (?=[xs](?![a-z]))", "series "),                              # « Xbox Serie S »
    ("galaxie ", r"(?<![a-z])galaxie(?= (?:[samz] ?\d|z |note|tab|watch|buds))", "galaxy"),   # « Galaxie S21 »
    ("mac", r"(?<![a-z])mac ?air(?![a-z])", "macbook air"),                                   # « Mac Air 2017 »
    ("mac pro", r"(?<![a-z])mac pro(?=.*(?:pouces|retina|touch ?bar|clavier|ecran|\bm\d\b|\b1[356]\b(?! ?go)))",
     "macbook pro"),                                                                          # « Mac Pro 13 pouces »
))
# « AirPods Pro deuxième génération », « iPad Pro 1re génération » : le rang en chiffres, écrit d'une seule façon.
_RANKS = {word: f"{rank}e" for rank, words in enumerate((
    "premiere 1re 1ere", "deuxieme seconde 2nde 2de", "troisieme", "quatrieme", "cinquieme", "sixieme", "septieme",
    "huitieme", "neuvieme", "dixieme", "onzieme"), 1) for word in words.split()}
_RANK = re.compile(rf"(?<![a-z0-9])({'|'.join(_RANKS)})(?= gen)")
# « Vends Play 4 » : la console, sauf pour une enceinte Sonos Play:5.
_PLAY = re.compile(r"(?<![a-z0-9])play (?=[2-5](?![\d.,]))")
_SPEAKER = re.compile(r"sonos|enceinte|speaker|haut.parleur")


def one_edit(a: str, b: str) -> bool:
    """Vrai si une seule faute de frappe sépare deux mots : lettre en trop, oubliée, changée, ou deux inversées."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    i = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
    a, b = a[i:], b[i:]
    return a[1:] == b[1:] or a[1:] == b or a == b[1:] or (a[:2] == b[1::-1] and a[2:] == b[2:])


def misspelt(typed: str, word: str) -> bool:
    """« trotinette » pour « trottinette » : une faute, dans un mot assez long pour ne pas en être un autre."""
    return len(word) >= 7 and typed[:1] == word[0] and one_edit(typed, word)


class _Known(dict[str, str]):
    """Mot → nom d'appareil qu'il désigne, à une faute près ("" : aucun). Rempli au fil des mots rencontrés."""

    def __missing__(self, word: str) -> str:
        name = "" if len(word) < 5 or word in NOT_A_TYPO else \
            next((name for name in _NAMES if name[0] == word[0] and one_edit(word, name)), "")
        if len(self) < 200_000:
            self[word] = name
        return name


_KNOWN = _Known({**{name: name for name in (*_NAMES, *_SHORT)}, **_MISSPELT})


def _join(m: re.Match[str]) -> str:
    name = _KNOWN[m[1] + m[2]]
    storage = m[1] == "go" and m.string[max(0, m.start() - 2):m.start()].strip().isdigit()  # « iPhone 12 128 Go Pro »
    return name if name and name[len(m[1])] == m[2][0] and not storage else m.group()  # « Pro cook » reste tel quel


@lru_cache(maxsize=4096)  # le même titre passe par le filtre, la cote et le classement
def respell(text: str) -> str:
    """Texte déjà passé par `normalize`, noms d'appareils écrits d'une seule façon ; le reste est inchangé."""
    text = _CUT.sub(_join, text)
    for word in _LONG_WORD.findall(text):
        if (name := _KNOWN[word]) and name != word:
            text = re.sub(rf"(?<![a-z]){word}(?![a-z])", name, text)
    text = _STUCK.sub(lambda m: f"{m[1] or ''} ", text)
    for clue, pattern, right in _HABITS:
        if clue in text:
            text = pattern.sub(right, text)
    if " gen" in text:
        text = _RANK.sub(lambda m: _RANKS[m[1]], text)
    return _PLAY.sub("ps", text) if "play " in text and not _SPEAKER.search(text) else text
