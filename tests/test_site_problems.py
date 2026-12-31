"""Site qui bloque, ne répond pas ou demande une connexion : on s'arrête vite, on garde ce qui a été lu, on le dit."""

import asyncio
import json
import os
from types import SimpleNamespace

import pytest
from conftest import no_browser

from dealsniper import engine
from dealsniper.analyzer import AnalysisResult
from dealsniper.config import data_dir
from dealsniper.db import Database
from dealsniper.http import AccessDenied, PoliteClient
from dealsniper.models import Ad
from dealsniper.sites.base import MAX_REFUSED, MAX_SILENT, Site, SiteProblem, snapshot_path


# --- moteur -----------------------------------------------------------------------
class ShakySite(Site):
    """Rend deux ThinkPad, puis s'arrête sur `after` ; `details` : fiches ouvertes."""

    name = "vinted"

    def __init__(self, config, after=None, ads=2, fetch_details=False, **cfg):
        searches = [{"query": f"thinkpad {i}"} for i in range(4)]
        super().__init__({"searches": searches, "fetch_details": fetch_details, **cfg}, config)
        self.after, self.ads, self.details = after, ads, []

    async def list_recent(self, http):
        self.problem = self.after
        return [Ad(title=f"ThinkPad T480 n°{i} sans SSD", url=f"https://www.vinted.fr/items/{i}", source="vinted",
                   price=80 + 20 * i) for i in range(self.ads)]

    async def fetch_detail(self, http, ad):
        self.details.append(ad.uid)
        raise AccessDenied("HTTP 403")


@pytest.fixture
def run(monkeypatch, config):
    def analyze(ads, cfg, budget, should_stop=None):
        for ad in ads:
            ad.analysis = {"type_affaire": "reparation", "score_rentabilite": 8, "marge_nette_estimee": 80}
        return AnalysisResult(analyzed=list(ads))

    monkeypatch.setattr(engine.analyzer, "analyze", analyze)

    def go(site, cfg=None):
        async def scenario():
            with Database(data_dir() / "dealsniper.db") as db:
                async with PoliteClient("test", 0) as http:
                    eng = engine.Engine(cfg or config, db, http)
                    await eng.process_safely(site)
                    line = eng.progress.snapshot()["sites"][-1]
                    return SimpleNamespace(text=line["text"], ok=line["ok"],
                                           health=db.site_health().get("vinted", {}),
                                           paused=await db.paused_until("vinted"),
                                           saved=len(db.search(status="analyzed")))

        return asyncio.run(scenario())

    return go


def test_ads_read_before_a_block_are_kept_and_no_page_is_opened_after(run, config):
    site = ShakySite(config, after=AccessDenied("HTTP 403"), fetch_details=True, max_details=5)
    result = run(site)
    assert result.saved == 2 and result.paused and site.details == []
    assert result.text == "2 annonces lues, puis accès refusé, en pause 6 h" and not result.ok
    assert run(ShakySite(config)).text.startswith("en pause jusqu'à")
    assert result.health["last_count"] == 2 and result.health["last_error"] == "HTTP 403"


def test_refused_detail_page_stops_reading_but_not_scoring(run, config):
    site = ShakySite(config, fetch_details=True, max_details=None)
    result = run(site)
    assert len(site.details) == 1 and result.saved == 2 and result.paused  # la suite est notée sans ouvrir de fiche


def test_site_without_answer_is_named_and_not_paused(run, config):
    down = SiteProblem("3 pages de suite sans réponse")
    result = run(ShakySite(config, after=down, ads=0))
    assert result.text == result.health["last_error"] == str(down) and not result.ok
    assert result.paused is None and result.health["last_ok"] is None  # rien récolté : pas de coche verte
    assert run(ShakySite(config)).health["last_error"] is None         # passage suivant réussi


def test_empty_full_pass_is_a_problem_but_not_an_empty_search(run, config):
    assert run(ShakySite(config, ads=0)).health["last_error"] == "aucune annonce sur 4 recherches"
    config["filters"]["query_groups"] = [["m920q"]]  # recherche ponctuelle : ne rien trouver est normal
    result = run(ShakySite(config, ads=0))
    assert result.health["last_error"] is None and result.text.startswith("0 annonces") and result.ok


def test_known_failures_are_said_simply(config):
    import httpx

    assert "connexion" in engine.plain_reason(httpx.ConnectError("[Errno 11001] getaddrinfo failed"))
    assert "fermez-la" in engine.plain_reason(RuntimeError("[pid=1] Opening in existing browser session."))
    assert engine.plain_reason(ValueError("inattendu")) is None


def test_unexpected_error_is_shown_on_one_line(run, config):
    site = ShakySite(config)

    async def crash(http):
        raise ValueError("page illisible\n  at ligne 12\n  at ligne 13")

    site.list_recent = crash
    assert run(site).health["last_error"] == "erreur : page illisible"


def test_failed_notification_keeps_the_paid_scores(run, config, monkeypatch):
    monkeypatch.setattr(engine.notifier, "notify", lambda ads, cfg: 1 / 0)
    assert run(ShakySite(config)).saved == 2


def test_interface_shows_the_page_received(client):
    c, _ = client
    status = {s["name"]: s for s in c.get("/api/status").get_json()["sites"]}
    assert not status["vinted"]["snapshot"] and c.get("/api/sites/vinted/page").status_code == 404
    path = snapshot_path("vinted")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"\x89PNG image")
    with Database(data_dir() / "dealsniper.db") as db:
        asyncio.run(db.record_site_error("vinted", "aucune annonce sur 40 recherches"))
    status = {s["name"]: s for s in c.get("/api/status").get_json()["sites"]}
    assert status["vinted"]["snapshot"] and c.get("/api/sites/vinted/page").data == b"\x89PNG image"
    assert c.get("/api/sites/..%2Fui_token/page").status_code == 404  # rien d'autre que les images des sites


# --- connecteurs, dans un vrai navigateur ; aucune page ne vient d'Internet -----------
@pytest.fixture
def browser(monkeypatch):
    """Sert `answer(url)` à la place des sites : (code, page) ou None pour une connexion coupée."""
    fake = SimpleNamespace(answer=lambda url: (200, ""), opened=[])
    monkeypatch.setattr("random.uniform", lambda low, high: 0.3)

    async def serve(route):
        request = route.request
        if request.resource_type != "document":
            return await route.abort()
        fake.opened.append(request.url)
        answer = fake.answer(request.url)
        if answer is None:
            return await route.abort("internetdisconnected")
        return await route.fulfill(status=answer[0], body=answer[1], content_type="text/html; charset=utf-8")

    def install(module):
        api = pytest.importorskip(f"{module}.async_api")
        launch, text = api.BrowserType.launch_persistent_context, api.Locator.text_content

        async def start(self, **options):
            options.pop("channel", None)
            options["args"] = [*options.get("args", []), "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND"]
            try:
                context = await launch(self, **options, executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
            except Exception as exc:
                no_browser(exc)
            await context.route("**/*", serve)
            return context

        async def instant(self, timeout):
            return None

        monkeypatch.setattr(api.BrowserType, "launch_persistent_context", start)
        monkeypatch.setattr(api.Page, "wait_for_timeout", instant)
        monkeypatch.setattr(api.Locator, "text_content", lambda self, timeout=None: text(self, timeout=400))

    fake.install = install
    return fake


SEARCHES = [{"query": f"recherche{i}"} for i in range(5)]


def crawl(site):
    return asyncio.run(site.list_recent(None))


def vinted_page(url):
    number = url.split("recherche")[1][0]
    return 200, f'''<a href="https://www.vinted.fr/items/{number}-ps5?ref=x"
        title="PS5 n°{number}, marque: Sony, état: Bon état, 120,00 €">PS5</a>'''


def test_vinted_stops_after_two_refused_pages(browser, config):
    from dealsniper.sites.vinted import VintedSite

    browser.install("playwright")
    browser.answer = lambda url: vinted_page(url) if "recherche0" in url else (403, "Vérification en cours")
    site = VintedSite({"searches": SEARCHES}, config)
    ads = crawl(site)
    assert [ad.title for ad in ads] == ["PS5 n°0"] and ads[0].price == 120  # lue avant le blocage : gardée
    assert isinstance(site.problem, AccessDenied) and len(browser.opened) == 1 + MAX_REFUSED
    assert snapshot_path("vinted").read_bytes().startswith(b"\x89PNG")


@pytest.mark.parametrize("failure", [(403, ""), (403, "Vérification"), (503, ""), None])
def test_a_single_failed_page_does_not_stop_the_others(browser, config, failure):
    """Page vide ou coupée : Chrome affiche sa propre page d'erreur, qui faisait échouer les recherches suivantes."""
    from dealsniper.sites.vinted import VintedSite

    browser.install("playwright")
    browser.answer = lambda url: failure if "recherche1" in url else vinted_page(url)
    site = VintedSite({"searches": SEARCHES}, config)
    assert len(crawl(site)) == 4 and site.problem is None
    assert not snapshot_path("vinted").exists()


def test_empty_refused_pages_are_a_block_not_a_lost_connection(browser, config):
    from dealsniper.sites.vinted import VintedSite

    browser.install("playwright")
    browser.answer = lambda url: (403, "")
    site = VintedSite({"searches": SEARCHES}, config)
    assert crawl(site) == [] and isinstance(site.problem, AccessDenied) and "HTTP 403" in str(site.problem)


def test_lost_connection_does_not_wait_for_every_search(browser, config):
    from dealsniper.sites.facebook import FacebookMarketplaceSite
    from dealsniper.sites.vinted import VintedSite

    browser.install("playwright")
    browser.answer = lambda url: None
    for cls in (VintedSite, FacebookMarketplaceSite):
        browser.opened.clear()
        site = cls({"searches": SEARCHES}, config)
        assert crawl(site) == [] and len(browser.opened) == MAX_SILENT
        assert isinstance(site.problem, SiteProblem) and "connexion coupée" in str(site.problem)


def test_facebook_says_when_it_wants_a_login(browser, config):
    from dealsniper.sites.facebook import FacebookMarketplaceSite

    browser.install("playwright")
    card = '<a href="/marketplace/item/12{}/"><span>120 €</span><br><span>PS5 slim</span><br><span>Lyon</span></a>'
    login = '<form><input name="email"><input name="pass" type="password"></form>'
    browser.answer = lambda url: (200, card.format(url.split("recherche")[1][0]) + login)
    site = FacebookMarketplaceSite({"searches": SEARCHES}, config)
    assert len(crawl(site)) == 5 and site.problem is None  # annonces visibles malgré l'invitation à se connecter

    browser.answer = lambda url: (200, login)
    browser.opened.clear()
    site.start()
    assert crawl(site) == [] and len(browser.opened) == 1  # les autres recherches donneraient la même page
    assert "headless: false" in str(site.problem) and snapshot_path("facebook").exists()


def test_leboncoin_keeps_what_was_read_before_the_block(browser, config):
    from dealsniper.sites.leboncoin import LeboncoinSite

    browser.install("patchright")
    listing = {"props": {"pageProps": {"searchData": {"ads": [
        {"subject": "ThinkPad T480", "url": "https://www.leboncoin.fr/ad/ordinateurs/1", "price": [90]}]}}}}
    ok = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(listing)}</script>'
    browser.answer = lambda url: (200, ok) if "recherche0" in url else (403, "Vérification")
    site = LeboncoinSite({"searches": SEARCHES, "search_delay": [0, 0]}, config)
    ads = crawl(site)
    assert [ad.title for ad in ads] == ["ThinkPad T480"] and len(browser.opened) == 2  # arrêt au premier blocage
    assert isinstance(site.problem, AccessDenied) and snapshot_path("leboncoin").exists()
