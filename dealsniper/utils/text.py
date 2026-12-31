"""Outils texte : nettoyage HTML, normalisation sans accents, recherche de mots-clés."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

from bs4 import BeautifulSoup

from .spelling import respell

_WS_RE = re.compile(r"\s+")


def clean_html(raw: str | None) -> str:
    """Retire balises, scripts et styles ; compresse les espaces."""
    if not raw:
        return ""
    if "<" not in raw:
        return _WS_RE.sub(" ", raw).strip()
    try:
        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style", "head", "title", "meta"]):
            tag.decompose()
        text = soup.get_text(" ")
    except Exception:  # HTML très abîmé : on retire grossièrement les balises
        text = re.sub(r"<[^>]+>", " ", raw)
    return _WS_RE.sub(" ", text).strip()


class _CombiningMarks(dict):
    """Table pour str.translate : supprime les accents (signes combinants), garde le reste.
    Remplie au fil de l'eau (un calcul par caractère distinct) : la traduction se fait ensuite en C."""

    def __missing__(self, code: int) -> int | None:
        value = None if unicodedata.combining(chr(code)) else code
        self[code] = value
        return value


_STRIP_ACCENTS = _CombiningMarks()


def normalize(text: str | None) -> str:
    """Minuscules, sans accents, espaces compressés : "Carte Mère HS" → "carte mere hs"."""
    if not text:
        return ""
    if not text.isascii():  # texte ASCII : ni accents ni formes à décomposer
        text = unicodedata.normalize("NFKD", text).translate(_STRIP_ACCENTS)
    return " ".join(text.replace("’", "'").lower().split())  # split() : tout espace, insécable compris


def tidy(title: str | None) -> str:
    """`normalize`, noms d'appareils remis au propre : « Mac boock Air13 » → « macbook air 13 »."""
    return respell(normalize(title))


def contains_keyword(text_normalized: str, keyword: str) -> bool:
    """Recherche un mot-clé en mot entier, en tolérant les accords français.

    `text_normalized` doit déjà être passé par `normalize`.
    "oxyde" trouve "oxydee" / "oxydes" ; "hs" ne trouve pas "hstore".
    """
    pattern = _keyword_pattern(keyword)
    return pattern is not None and pattern.search(text_normalized) is not None


_BEFORE, _AFTER = r"(?<![a-z0-9])", r"(?![a-z0-9])"  # mot entier


@lru_cache(maxsize=8192)
def _keyword_core(keyword: str) -> str | None:
    """Cœur de l'expression d'un mot-clé (sans les bornes de mot) : accords tolérés après une lettre ; « mac book »
    trouve aussi « macbook », donc un titre remis au propre."""
    kw = normalize(keyword)
    if not kw:
        return None
    return "|".join(re.escape(form) + (r"(?:e|s|es|x)?" if form[-1].isalpha() else "")
                    for form in dict.fromkeys((kw, respell(kw))))


@lru_cache(maxsize=8192)
def _keyword_pattern(keyword: str) -> re.Pattern[str] | None:
    """Expression compilée d'un mot-clé, gardée en mémoire : les mêmes mots-clés sont testés sur chaque
    annonce (normaliser et compiler à chaque fois coûtait l'essentiel du temps du filtre)."""
    core = _keyword_core(keyword)
    return re.compile(f"{_BEFORE}(?:{core}){_AFTER}") if core else None


def first_keyword(text_normalized: str, keywords: list[str] | tuple[str, ...] | None) -> str | None:
    """Premier mot-clé de la liste présent dans le texte, ou None.

    Une seule recherche combinée d'abord (le cas courant : aucun mot présent) ; si elle trouve quelque
    chose, on parcourt la liste dans l'ordre pour renvoyer le PREMIER mot-clé de la liste qui correspond.
    """
    if not keywords:
        return None
    if len(keywords) == 1:
        return keywords[0] if contains_keyword(text_normalized, keywords[0]) else None
    combined = _combined_pattern(tuple(keywords))
    if combined is None or combined.search(text_normalized) is None:
        return None
    for kw in keywords:
        if contains_keyword(text_normalized, kw):
            return kw
    return None


@lru_cache(maxsize=512)
def _combined_pattern(keywords: tuple[str, ...]) -> re.Pattern[str] | None:
    """Tous les mots-clés d'une liste en une seule expression (mêmes règles que `_keyword_pattern`)."""
    cores = [c for c in map(_keyword_core, keywords) if c]
    return re.compile(_BEFORE + "(?:" + "|".join(f"(?:{c})" for c in cores) + ")" + _AFTER) if cores else None


def keyword_spans(text_normalized: str, keyword: str) -> list[tuple[int, int]]:
    """Positions (début, fin) de chaque occurrence d'un mot-clé dans un texte normalisé."""
    pattern = _keyword_pattern(keyword)
    return [m.span() for m in pattern.finditer(text_normalized)] if pattern else []


# ---------- Négations : « aucune trace d'oxydation » n'est pas une annonce oxydée ----------

_CLAUSE_RE = re.compile(r"[,.;!?|()\[\]\n]|\s[-–—•/]\s|(?<![a-z0-9])(?:mais|sauf|hormis|excepte|puis|car)(?![a-z0-9])")
_TOKEN_RE = re.compile(r"[a-z0-9]+'?")
_NEGATORS = {"aucun", "aucune", "aucuns", "aucunes", "jamais", "non", "sans", "ni", "rien", "zero", "0", "pas", "plus",
             "nul", "nulle"}
# Mots qui peuvent se glisser entre la négation et le mot-clé : « aucune trace visible d'oxydation »,
# « n'a jamais été volé », « pas de souci ni de panne ».
_FILLERS = {"de", "d'", "du", "des", "la", "le", "les", "l'", "un", "une", "a", "au", "aucun", "aucune", "moindre",
            "trace", "traces", "signe", "signes", "marque", "marques", "probleme", "problemes", "souci", "soucis",
            "presence", "risque", "ete", "est", "etait", "etre", "encore", "visible", "visibles", "autre", "autres",
            "petit", "petite", "gros", "grosse", "eu", "connu", "subi", "tombe", "tombee", "quelconque", "defaut",
            "defauts", "apparent", "apparente", "particulier", "code", "en", "et", "ou", "ni", "rien", "pas", "jamais"}
_AUXILIARIES = {"est", "etait", "a", "ai", "ont", "sont", "suis", "avait", "fut", "sera"}
# « Mot de passe BIOS supprimé », « Volé : non », « écran cassé remplacé » : corrigé ou nié juste après.
_UNDONE_AFTER = re.compile(
    r"^\s*[:=(-]?\s*(?:(?:non|aucune?|no)\s*(?=$|[,.;!?|)])|(?:a ete |ete |est |maintenant |deja |vient d'etre )?"
    r"(?:supprime|retire|enleve|efface|desactive|inactif|inactive|absent|off|leve|debloque|repare|change|remplace|"
    r"resolu|corrige)(?:e|s|es)?(?![a-z0-9]))")


def _negated(text: str, start: int, end: int) -> bool:
    """Vrai si l'occurrence text[start:end] est niée dans sa propre phrase (« pas de », « aucun », « jamais »…)."""
    if _UNDONE_AFTER.match(text[end:end + 40]):
        return True
    before = text[max(0, start - 90):start]
    cuts = [m.end() for m in _CLAUSE_RE.finditer(before)]
    tokens = _TOKEN_RE.findall(before[cuts[-1] if cuts else 0:])
    if tokens and tokens[-1] in ("le", "du", "son") and text.startswith(("mot de passe", "code"), start):
        return False  # « je n'ai pas LE mot de passe BIOS » : verrouillé ; « pas DE mot de passe » : libre
    linked = False  # « de / d' » entre la négation et le mot : « pas d'oxydation »
    for i in range(len(tokens) - 1, max(-1, len(tokens) - 9), -1):
        token = tokens[i]
        earlier = tokens[max(0, i - 3):i]
        if token == "plus":  # « n'est plus bloqué », mais « plus de 2 ans, écran cassé »
            return any(t in ("n'", "ne") for t in earlier)
        if token == "pas" and not linked and earlier and earlier[-1] not in _AUXILIARIES \
                and any(t in ("n'", "ne") for t in earlier):
            return False  # « ne s'allume pas oxydé » : « pas » porte sur le verbe, pas sur le mot-clé
        if token in _NEGATORS:
            return True
        if token not in _FILLERS:
            return False
        linked = linked or token in ("de", "d'", "du", "des")
    return False


def affirmed_keyword(text_normalized: str, keywords: list[str] | tuple[str, ...] | None) -> str | None:
    """Comme `first_keyword`, sans compter les mentions niées : « aucune trace d'oxydation », « non volé »,
    « fonctionne sans problème », « mot de passe BIOS supprimé ». Une seule mention affirmée suffit."""
    if first_keyword(text_normalized, keywords) is None:
        return None  # cas courant : aucun mot présent
    for kw in keywords or ():
        if any(not _negated(text_normalized, start, end) for start, end in keyword_spans(text_normalized, kw)):
            return kw
    return None


def affirmed_match(text_normalized: str, pattern: re.Pattern[str]) -> str | None:
    """Premier passage qui répond à l'expression sans être nié (mêmes règles qu'`affirmed_keyword`), ou None."""
    return next((m.group().strip() for m in pattern.finditer(text_normalized)
                 if not _negated(text_normalized, m.start(), m.end())), None)


def truncate(text: str, max_chars: int) -> str:
    """Tronque sur une frontière de mot et ajoute « … »."""
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rsplit(" ", 1)[0] + "…"
