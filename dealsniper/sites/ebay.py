"""eBay via l'API officielle Browse (secrets EBAY_CLIENT_ID et EBAY_CLIENT_SECRET)."""

from __future__ import annotations

import base64
import re
import time
from datetime import UTC, datetime
from typing import Any

from ..config import env
from ..http import PoliteClient
from ..models import Ad
from ..utils.text import clean_html
from ..utils.urls import native_id
from .base import Site

TOKEN_URL = "https://api.ebay.com/identity/v1/oauth2/token"
SEARCH_URL = "https://api.ebay.com/buy/browse/v1/item_summary/search"
ITEM_URL = "https://api.ebay.com/buy/browse/v1/item/get_item_by_legacy_id"
CONDITIONS = {"parts": "7000", "used": "3000|4000|5000|6000"}  # pour pièces / occasion
USED_WORKING = "2750|3000|4000|5000"  # comme neuf → bon état : la référence de prix d'un appareil qui marche


def build_filter(search: dict[str, Any], country: str = "FR") -> str:
    """Filtre eBay : pays de l'objet, prix max, état."""
    parts = [f"itemLocationCountry:{country}", "priceCurrency:EUR"]
    if search.get("max_price") is not None:
        parts.append(f"price:[{search.get('min_price', 0)}..{search['max_price']}]")
    if search.get("condition") in CONDITIONS:
        parts.append(f"conditionIds:{{{CONDITIONS[search['condition']]}}}")
    return ",".join(parts)


def _euros(amount: dict[str, Any] | None) -> float | None:
    try:
        return float(amount["value"]) if amount and amount.get("currency", "EUR") == "EUR" else None
    except (KeyError, TypeError, ValueError):
        return None


def _seller(info: dict[str, Any]) -> dict[str, Any] | None:
    """Réputation du vendeur : pseudo, % d'avis positifs et nombre d'évaluations (≈ nombre de ventes)."""
    pct, count = info.get("feedbackPercentage"), info.get("feedbackScore")
    kind = {"BUSINESS": "pro", "INDIVIDUAL": "particulier"}.get(str(info.get("sellerAccountType") or "").upper())
    if pct is None and count is None and kind is None:
        return None
    return {
        "name": info.get("username"),
        "positive_pct": float(pct) if pct is not None else None,
        "reviews": int(count) if count is not None else None,
        "type": kind,
    }


def _place(location: dict[str, Any]) -> str | None:
    return " ".join(p for p in (location.get("city"), location.get("postalCode")) if p) or None


_SIZE_RE = re.compile(r"(?<=/s-l)\d+(?=\.\w+$)")  # « …/s-l225.jpg » : plus grand côté, en pixels


def _image(item: dict[str, Any]) -> str | None:
    """La plus grande photo donnée, ramenée à 960 px. La recherche eBay range la vignette de 225 px dans `image` et
    l'originale dans `thumbnailImages` : la première était floue sur les cartes, et illisible pour l'IA."""
    images = [item.get("image") or {}, *(item.get("thumbnailImages") or [])]
    urls = [str(image["imageUrl"]) for image in images if image.get("imageUrl")]

    def size(url: str) -> int:
        return int(found.group()) if (found := _SIZE_RE.search(url)) else 0

    return _SIZE_RE.sub(lambda m: str(min(int(m.group()), 960)), max(urls, key=size)) if urls else None


def is_available(item: dict[str, Any]) -> bool:
    """False si l'objet est épuisé ou si la vente est terminée."""
    statuses = {a.get("estimatedAvailabilityStatus") for a in item.get("estimatedAvailabilities") or []}
    if statuses and statuses <= {"OUT_OF_STOCK"}:
        return False
    end = item.get("itemEndDate")
    if end:
        try:
            return datetime.fromisoformat(end.replace("Z", "+00:00")) > datetime.now(UTC)
        except ValueError:
            pass
    return True


def _summary_description(item: dict[str, Any]) -> str:
    """État + court résumé (fieldgroup EXTENDED) : plus d'infos pour le filtre et l'IA, dès la liste."""
    state = f"État : {item['condition']}" if item.get("condition") else ""
    short = clean_html(item.get("shortDescription") or "")[:300]
    return " | ".join(p for p in (state, short) if p)


def item_to_ad(item: dict[str, Any]) -> Ad | None:
    """Une entrée de résultat de recherche eBay → Ad."""
    if not (item.get("itemWebUrl") and item.get("title")):
        return None
    options = item.get("buyingOptions") or []
    auction = "AUCTION" in options and "FIXED_PRICE" not in options
    price = _euros(item.get("currentBidPrice") if auction else item.get("price")) or _euros(item.get("price"))
    shipping = [_euros(o.get("shippingCost")) for o in item.get("shippingOptions") or []]
    shipping_costs = [c for c in shipping if c is not None]
    return Ad(
        title=item["title"][:200],
        url=item["itemWebUrl"].split("?")[0],
        source="ebay",
        price=price,
        shipping=min(shipping_costs) if shipping_costs else None,
        description=_summary_description(item),
        location=_place(item.get("itemLocation") or {}),
        price_mode="enchere" if auction else "fixe",
        ends_at=item.get("itemEndDate") if auction else None,
        seller=_seller(item.get("seller") or {}),
        image=_image(item),
    )


class EbaySite(Site):
    name = "ebay"
    label = "eBay"
    uses_condition = True

    def __init__(self, cfg: dict[str, Any], config: dict[str, Any]):
        super().__init__(cfg, config)
        self._token: str | None = None
        self._token_expiry = 0.0

    def is_configured(self) -> bool:
        return bool(env("EBAY_CLIENT_ID") and env("EBAY_CLIENT_SECRET") and self.cfg.get("searches"))

    async def _headers(self, http: PoliteClient) -> dict[str, str]:
        """Jeton d'application (valable ~2 h, renouvelé automatiquement)."""
        if not self._token or time.time() > self._token_expiry - 60:
            credentials = base64.b64encode(f"{env('EBAY_CLIENT_ID')}:{env('EBAY_CLIENT_SECRET')}".encode()).decode()
            resp = await http.post(TOKEN_URL, headers={"Authorization": f"Basic {credentials}"},
                                   data={"grant_type": "client_credentials",
                                         "scope": "https://api.ebay.com/oauth/api_scope"})
            resp.raise_for_status()
            self._token = resp.json()["access_token"]
            self._token_expiry = time.time() + float(resp.json().get("expires_in", 7200))
        return {"Authorization": f"Bearer {self._token}", "X-EBAY-C-MARKETPLACE-ID": self.cfg["marketplace"]}

    async def list_recent(self, http: PoliteClient) -> list[Ad]:
        """ÉTAPE 1 : une recherche par entrée de `searches`, les plus récentes d'abord.

        Pagination (jusqu'à `limit`, par pages de 200) pour mieux couvrir, dédoublonnage des
        annonces revenant dans plusieurs recherches, et champs enrichis (shortDescription).
        """
        headers, ads, seen = await self._headers(http), [], set()
        for search in self.cfg["searches"]:
            flt = build_filter(search, self.cfg["country"])
            want = min(int(search.get("limit", self.cfg["limit"])), 500)
            count = 0
            for offset in range(0, want, 200):
                params = {"q": search["query"], "filter": flt, "sort": "newlyListed",
                          "limit": min(200, want - offset), "offset": offset, "fieldgroups": "EXTENDED"}
                resp = await http.get(SEARCH_URL, headers=headers, params=params)
                resp.raise_for_status()
                items = resp.json().get("itemSummaries") or []
                for ad in map(item_to_ad, items):
                    if ad and ad.uid not in seen:  # même annonce vue via une autre recherche : ignorée
                        seen.add(ad.uid)
                        ads.append(ad)
                        count += 1
                if len(items) < 200:
                    break  # dernière page atteinte
            self.report(search["query"], count)
        return ads

    async def sample_prices(self, http: PoliteClient, query: str) -> list[tuple[str, float]]:
        """Cote : (titre, prix port compris) d'occasions fonctionnelles à prix fixe, sans plafond de prix."""
        flt = (f"itemLocationCountry:{self.cfg['country']},priceCurrency:EUR,buyingOptions:{{FIXED_PRICE}},"
               f"conditionIds:{{{USED_WORKING}}}")
        params = {"q": query, "filter": flt, "limit": 50}
        resp = await http.get(SEARCH_URL, headers=await self._headers(http), params=params)
        resp.raise_for_status()
        ads = map(item_to_ad, resp.json().get("itemSummaries") or [])
        return [(ad.title, ad.total_price) for ad in ads if ad and ad.total_price is not None]

    async def fetch_detail(self, http: PoliteClient, ad: Ad) -> Ad:
        """ÉTAPE 2 : fiche complète (description du vendeur, état détaillé, ville, réputation)."""
        nid = native_id(ad.url)
        if not nid:
            return ad
        item_id = nid.split(":", 1)[1]
        resp = await http.get(ITEM_URL, headers=await self._headers(http), params={"legacy_item_id": item_id})
        resp.raise_for_status()
        item = resp.json()
        condition = " — ".join(p for p in (item.get("condition"), item.get("conditionDescription")) if p)
        description = clean_html(item.get("description") or item.get("shortDescription") or "")[:2000]
        ad.description = " | ".join(p for p in (f"État : {condition}" if condition else "", description) if p)
        ad.location = ad.location or _place(item.get("itemLocation") or {})
        ad.seller = _seller(item.get("seller") or {}) or ad.seller
        ad.image = _image(item) or ad.image
        ad.available = is_available(item)
        return ad
