"""Ouvre l'interface dans un vrai navigateur et vérifie qu'aucune erreur JavaScript ne survient.

Ignoré si Playwright ou son navigateur ne sont pas installés (chemin du navigateur réglable avec
PLAYWRIGHT_CHROMIUM_EXECUTABLE).
"""

import os
import threading

import pytest
from conftest import no_browser
from werkzeug.serving import make_server

from dealsniper import awake, progress, startup
from dealsniper.config import data_dir, load_config
from dealsniper.db import Database
from dealsniper.web.app import create_app


@pytest.fixture
def server(client):
    app_server = make_server("127.0.0.1", 0, create_app())
    thread = threading.Thread(target=app_server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{app_server.server_port}"
    app_server.shutdown()


OFFLINE = ["--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"]  # icônes, photos…


def _browser(p):
    try:
        return p.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None, args=OFFLINE)
    except Exception as exc:
        return no_browser(exc)


def test_every_tab_loads_without_javascript_errors(server):
    sync_api = pytest.importorskip("playwright.sync_api")
    errors = []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(server)
        page.wait_for_selector("#ads .ad")  # les annonces de test s'affichent
        page.click("[data-info]")
        page.wait_for_selector("#details[open]")
        page.keyboard.press("Escape")
        for tab in ("purchases", "searches", "categories", "filters", "settings", "ads"):
            page.click(f".tab[data-tab={tab}]")
            page.wait_for_timeout(300)
        browser.close()
    assert errors == []


def test_main_interactions(server):
    """Parcours réel : filtres reliés recherche ↔ annonces, négociation, achat avec temps, aucune requête refusée."""
    sync_api = pytest.importorskip("playwright.sync_api")
    errors, refused, reloads = [], [], []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("response", lambda r: refused.append((r.status, r.url)) if r.status in (401, 403, 500) else None)
        page.on("request", lambda r: reloads.append(r.url) if "/api/ads?" in r.url else None)
        page.goto(server)
        page.wait_for_selector("#ads .ad")

        # Filtre restauré au rechargement → reflété dans la recherche ponctuelle, et rappelé en étiquette.
        page.click("#toggle-filters")
        category = page.locator("#f-category option").nth(1).inner_text()
        page.select_option("#f-category", category)
        page.select_option("#f-delivery", "ship")
        page.reload()
        page.wait_for_selector("#ads")
        assert page.input_value("#qs-delivery") == "ship"
        sync_api.expect(page.locator("#toggle-filters")).to_have_text("Filtres (2)")
        page.click("#active-filters [data-drop-filter=f-delivery]")
        assert page.input_value("#f-delivery") == page.input_value("#qs-delivery") == ""
        page.wait_for_selector("#ads .ad", timeout=5000)
        assert page.input_value("#f-category") == category  # liste des catégories remplie après la restauration
        page.click("#active-filters [data-drop-filter=f-category]")
        sync_api.expect(page.locator("#active-filters")).to_be_hidden()

        # Zone tapée lettre par lettre : un seul rechargement, une fois la saisie finie.
        page.wait_for_timeout(300)
        reloads.clear()
        page.type("#f-near", "Lyon", delay=40)
        page.wait_for_timeout(900)
        assert len(reloads) == 1 and "near=Lyon" in reloads[0]

        # Fiche : message de négociation prêt à copier (requête POST protégée par l'origine : acceptée).
        page.click("#reset-filters")
        page.wait_for_selector("#ads .ad")
        page.click("#ads [data-info]")
        page.click("#details [data-nego]")
        page.wait_for_selector("#details [data-nego-text]")
        assert page.input_value("#details [data-nego-text]").startswith("Bonjour")
        page.click("#details [data-fav]")
        page.keyboard.press("Escape")

        # Ce que l'IA a vu sur la photo est écrit dessous, en texte (jamais interprété comme du HTML).
        page.evaluate("""() => {
          allAds[0].analysis.photo = { objet: "catalogue", etat: "moyen", constat: "PC <b>allumé</b>",
                                       alertes: ["Écran fissuré"] };
          showDetails(allAds[0].uid);
        }""")
        seen = page.locator("#details .d-seen")
        assert seen.inner_text().split("\n") == ["Vu par l'IA : PC <b>allumé</b> (image de catalogue)", "Écran fissuré"]
        page.keyboard.press("Escape")

        # Achat ajouté à la main avec le temps passé, puis revendu : rentabilité horaire affichée.
        page.click(".tab[data-tab=purchases]")
        page.fill("#p-add [name=title]", "Test navigateur")
        page.fill("#p-add [name=buy_price]", "40")
        page.fill("#p-add [name=hours_spent]", "2")
        page.click("#p-add button.primary")
        page.wait_for_selector('#p-list [data-key="sold_price"]')
        sold = page.locator('#p-list [data-key="sold_price"]').first
        sold.fill("100")
        sold.dispatch_event("change")
        page.wait_for_function("document.querySelector('#p-summary').innerText.includes('€/h')")
        browser.close()
    assert errors == [] and refused == []


def test_searches_tab_tells_what_each_search_brings(server):
    """Onglet Recherches : bonnes affaires de chaque recherche, et celles qui n'en donnent pas."""
    import asyncio

    from dealsniper.models import Ad

    sync_api = pytest.importorskip("playwright.sync_api")
    errors = []
    useful, useless, fresh = (search["query"] for search in load_config()["sites"]["ebay"]["searches"][:3])
    with Database(data_dir() / "dealsniper.db") as db:
        ad = Ad(title="Dell Latitude 7490", url="https://www.ebay.fr/itm/100000000003", source="ebay", price=60,
                query=f"{useful} (pour pièces)", analysis={"score_rentabilite": 8, "valeur_revente_estimee": 200,
                                                           "type_affaire": "revente_directe"})
        asyncio.run(db.remember(ad, "analyzed"))
        asyncio.run(db.note_searches("ebay", [f"{query} (pour pièces)" for query in (useful, useless, fresh)]))
        db._sql("UPDATE searches SET since = '2020-01-01T00:00:00+00:00' WHERE query NOT LIKE ?", (f"{fresh}%",))
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(server)
        page.click(".tab[data-tab=searches]")
        rows = page.locator('#sites [data-site=ebay] .search-list .search-row')

        def brought(query):
            row = next(r for r in rows.all() if r.locator(".q").input_value() == query)
            return row.locator(".yield").inner_text()

        sync_api.expect(page.locator("#search-idle")).to_have_text("Sans bonne affaire 1")
        assert brought(useful) == "1 bonne sur 1"
        assert brought(useless) == brought(fresh) == "aucune annonce"  # `fresh` : lancée depuis trop peu de temps
        page.click("#search-idle")
        assert [r.locator(".q").input_value() for r in rows.all() if r.is_visible()] == [useless]
        page.click("#search-idle")
        row = next(r for r in rows.all() if r.locator(".q").input_value() == useful)
        row.locator("[data-field=condition]").select_option("used")  # une autre recherche eBay, pas encore lancée
        sync_api.expect(row.locator(".yield")).to_have_text("")
        row.locator("[data-field=condition]").select_option("parts")
        sync_api.expect(row.locator(".yield")).to_have_text("1 bonne sur 1")
        sync_api.expect(page.locator("#save-status")).to_have_text("Tout est enregistré")  # rien n'a été modifié
        browser.close()
    assert errors == []


def test_saved_searches_tab(server):
    """Onglet Enregistrées : exemples affichés, nouvelle recherche créée, enregistrée, lancée."""
    sync_api = pytest.importorskip("playwright.sync_api")
    errors, posted = [], []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda r: posted.append(r.post_data_json) if r.url.endswith("/api/search-now") else None)
        page.goto(server)
        page.click(".tab[data-tab=saved]")
        page.wait_for_selector("#saved-list [data-saved]")
        assert page.locator("#saved-list [data-saved]").count() == 2  # exemples fournis
        page.click("#add-saved")
        card = page.locator("#saved-list [data-saved]").last
        card.locator('[data-s="name"]').fill("Consoles portables")
        tags = card.locator('[data-s="queries"] .tag-input')
        tags.fill("steam deck")
        tags.press("Enter")
        tags.fill("switch oled")
        tags.press("Enter")
        sync_api.expect(card.locator("[data-s-hint]")).to_contain_text("2 modèles")
        page.keyboard.press("Control+s")
        page.wait_for_function("document.querySelector('#save-status').innerText.includes('Tout est enregistré')")
        page.reload()
        page.click(".tab[data-tab=saved]")
        page.wait_for_selector("#saved-list [data-saved]:nth-child(3)")
        page.locator("#saved-list [data-saved]").last.locator("[data-run-saved]").click()
        page.wait_for_timeout(500)
        browser.close()
    assert errors == []
    assert posted and posted[-1]["queries"] == ["steam deck", "switch oled"]
    assert posted[-1]["name"] == "Consoles portables"


def test_nothing_typed_is_lost_while_settings_load_or_save(server):
    """Réseau lent : ce qui est ajouté dès l'ouverture, ou tapé pendant l'enregistrement, n'est pas effacé."""
    sync_api = pytest.importorskip("playwright.sync_api")
    expect = sync_api.expect
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.add_init_script("""const real = window.fetch;
            window.fetch = async (url, options) => {
                if (url === "/api/settings") await new Promise((done) => setTimeout(done, 400));
                return real(url, options);
            };""")
        page.goto(server)
        page.click(".tab[data-tab=saved]")
        page.click("#add-saved")
        cards, status = page.locator("#saved-list [data-saved]"), page.locator("#save-status")
        expect(cards).to_have_count(3)
        cards.last.locator('[data-s="queries"] .tag-input').fill("ps5,")
        name = cards.last.locator('[data-s="name"]')
        name.fill("Consoles")
        name.press("Control+s")
        name.press_sequentially(" portables")
        expect(page.locator("#toast")).to_contain_text("Réglages enregistrés")
        expect(name).to_have_value("Consoles portables")
        expect(status).to_contain_text("Modifications non enregistrées")
        name.press("Control+s")
        expect(status).to_have_text("Tout est enregistré")
        expect(cards).to_have_count(3)
        browser.close()
    assert load_config()["saved_searches"][-1]["name"] == "Consoles portables"


def test_search_saved_from_the_search_tab(server):
    """« ☆ Enregistrer » : confirmé une fois fait ; un échec se voit, et un nouvel essai ne crée pas de double."""
    sync_api = pytest.importorskip("playwright.sync_api")
    refused = [True]
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.on("dialog", lambda dialog: dialog.accept("Portables du soir"))
        page.route("**/api/settings", lambda route: route.fulfill(status=400, json={"error": "disque plein"})
                   if route.request.method == "PUT" and refused[0] else route.continue_())
        page.goto(server)
        page.click(".tab[data-tab=search]")
        page.fill("#qs-query", "thinkpad t480")
        for refused[0], notice in ((True, "❌ disque plein"), (False, "☆ Recherche enregistrée (onglet Enregistrées)")):
            page.click("#qs-save")
            sync_api.expect(page.locator("#toast")).to_have_text(notice)
        browser.close()
    assert [s["name"] for s in load_config()["saved_searches"]].count("Portables du soir") == 1


def test_saved_search_loop_toggle(server):
    """« En boucle » : intervalle limité à 30 min, enregistré, puis état du prochain scan affiché."""
    sync_api = pytest.importorskip("playwright.sync_api")
    errors = []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        # Le serveur de test ne lance pas le planificateur : son état est simulé.
        page.route("**/api/saved-loops", lambda route: route.fulfill(json={
            "active": True, "running": None,
            "searches": {"Mini-PC home lab": {"last_s": 720, "next_s": 1080, "every": 30}}}))
        page.goto(server)
        page.click(".tab[data-tab=saved]")
        card = page.locator("#saved-list [data-saved]").first
        card.wait_for()
        card.locator('[data-s="loop"]').check(force=True)
        card.locator('[data-s="every"]').fill("45")  # pas encore enregistré
        sync_api.expect(card.locator("[data-loop-status]")).to_contain_text("Enregistrez")
        every = card.locator('[data-s="every"]')
        every.fill("5")
        every.dispatch_event("change")
        sync_api.expect(every).to_have_value("30")
        page.keyboard.press("Control+s")
        page.wait_for_function("document.querySelector('#save-status').innerText.includes('Tout est enregistré')")
        sync_api.expect(card.locator("[data-loop-status]")).to_contain_text(
            "Dernier scan il y a 12 min · prochain dans 18 min")
        browser.close()
    assert errors == []


def test_link_analysis_tab(server):
    """Onglet Analyse : lien collé → suivi animé → bilan affiché ; site qui refuse → saisie manuelle."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from test_link import BILAN

    from dealsniper.ranking import rank_item

    record = {"id": "1", "at": "2026-11-23T20:00:00+00:00",
              "ad": {"title": "ThinkCentre M920q i5 16 Go", "url": "https://www.vinted.fr/items/1", "source": "vinted",
                     "price": 95, "total_price": 95, "photos": [], "available": True},
              "result": {**BILAN, "arnaque": {"niveau": "faible", "raisons": []}, "prix_achat_max": 96,
                         "marge_visee": 48, "cost_usd": 0.21, "model": "claude-opus-5-5", "photos_analysees": 0}}
    record["rank"] = rank_item({**record["ad"], "price": 80, "market_deep": record["result"]})  # comme le vrai serveur
    errors, bodies = [], []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))

        def analysis(route):
            body = route.request.post_data_json
            bodies.append(body)
            if "leboncoin" in body["url"] and not body.get("title"):
                route.fulfill(status=422, json={"ok": False, "manual": True, "error": "leboncoin refuse : à la main"})
            else:
                route.fulfill(json={"ok": True, "item": record})

        page.route("**/api/link-analysis", analysis)
        page.goto(server)
        page.click(".tab[data-tab=analyze]")
        page.fill("#link-url", "https://www.leboncoin.fr/ad/x/1")
        page.click("#link-run")
        sync_api.expect(page.locator("#link-manual")).to_be_visible()
        page.fill("#lm-title", "ThinkCentre M920q")
        page.fill("#lm-price", "95")
        page.click("#link-run")
        report = page.locator("#link-result .link-report")
        sync_api.expect(report).to_contain_text("À acheter")
        sync_api.expect(report).to_contain_text("Points forts")
        sync_api.expect(report.locator(".note-ring")).to_contain_text("8,4")
        sync_api.expect(report).to_contain_text("Le BIOS est-il verrouillé ?")
        browser.close()
    assert errors == []
    assert bodies[-1]["title"] == "ThinkCentre M920q" and bodies[-1]["price"] == "95"


def test_analysis_survives_a_cut_connection(server, monkeypatch):
    """Téléphone verrouillé pendant l'analyse : son résultat s'affiche au retour, sans en payer une deuxième."""
    sync_api = pytest.importorskip("playwright.sync_api")
    paid, tries = [], []

    def analysis(ad, config):
        paid.append(ad.uid)
        return {"revente_basse": 170, "revente_typique": 195, "revente_haute": 220, "confiance": "élevée",
                "sources": [], "resume": "Modèle recherché.", "prix_achat_max": 120, "cost_usd": 0.02, "ventes": []}

    monkeypatch.setattr("dealsniper.deep.analyze_market", analysis)

    def cut(route):
        tries.append(route.request.headers["x-request-id"])
        if len(tries) == 1:
            route.fetch()  # reçue et faite par le serveur, mais la réponse n'arrive pas
            route.abort("connectionreset")
        else:
            route.continue_()

    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.route("**/market-analysis?*", cut)
        page.goto(server)
        page.click("#ads .ad [data-info]")
        page.click("#details [data-deep]")
        sync_api.expect(page.locator("#details")).to_contain_text("Modèle recherché.")
        browser.close()
    assert len(paid) == 1 and len(tries) == 2 and tries[0] == tries[1]


# Une annonce par verdict (voir le barème dans costs.py : achat max = 60 % d'une revente de 200 €, soit 120 €).
def _one_of_each():
    from test_web_tri import deal, store

    works = {"description": "Très bon état, fonctionne parfaitement"}
    unknown = deal(4, "Enceinte Marshall Stanmore noire", 60, description="Ne s'allume plus depuis hier")
    unknown.analysis.update(type_affaire="reparation", panne_probable="inconnue", facilite_reparation=6)
    store(deal(1, "Imprimante photo Canon Selphy", 90, **works), unknown,
          deal(2, "Télescope Celestron Astromaster", 130, **works),
          deal(3, "Aspirateur robot Roborock blanc", 190, **works))


def _titles(page, root="#ads"):
    return [t.strip() for t in page.locator(f"{root} .ad .title").all_inner_texts()]


def test_sort_filter_and_quick_triage(server):
    """Verdicts, tris, mots exclus, puis tri rapide au clavier : garder, masquer, annuler, tout est mémorisé."""
    sync_api = pytest.importorskip("playwright.sync_api")
    expect = sync_api.expect
    _one_of_each()
    printer, scope, robot, speaker = ("Imprimante photo Canon Selphy", "Télescope Celestron Astromaster",
                                      "Aspirateur robot Roborock blanc", "Enceinte Marshall Stanmore noire")
    errors = []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(server)
        page.wait_for_selector("#ads .ad")
        assert _titles(page)[-1] == robot  # trop cher : tout en bas
        assert _titles(page).index(printer) < _titles(page).index(scope)

        # Verdicts : comptés, cumulables, « Tout » remet à zéro.
        expect(page.locator("[data-verdict=negocier]")).to_have_text("À négocier 1")
        page.click("[data-verdict=negocier]")
        assert _titles(page) == [scope]
        expect(page.locator("#ads .advice")).to_have_text("Proposez 108 €")
        page.click("[data-verdict=passer]")
        assert _titles(page) == [scope, robot]
        page.click('[data-verdict=""]')
        assert len(_titles(page)) == 5

        # Tri par prix, dans les deux sens ; mots dans le désordre, sans accents, et mot exclu.
        page.select_option("#f-sort", "price")
        assert _titles(page)[0] == speaker and _titles(page)[-1] == robot
        page.click("#f-reverse")
        assert _titles(page)[0] == robot and _titles(page)[-1] == speaker
        page.fill("#f-text", "celestron telescope")
        assert _titles(page) == [scope]
        page.fill("#f-text", "-celestron -robot etat")
        assert _titles(page) == [printer]
        page.click("#reset-filters")
        page.wait_for_function("document.querySelectorAll('#ads .ad').length === 5")
        assert page.input_value("#f-sort") == "reco" and _titles(page)[-1] == robot

        # Tri rapide, de la meilleure à la moins bonne.
        order = _titles(page)
        page.click("#triage-open")
        title = page.locator("#triage h3")
        expect(title).to_have_text(order[0])
        expect(page.locator("#t-count")).to_have_text("1 / 5")
        page.keyboard.press("ArrowRight")  # gardée
        expect(title).to_have_text(order[1])
        page.keyboard.press("ArrowLeft")   # masquée…
        expect(title).to_have_text(order[2])
        page.keyboard.press("z")           # … annulé
        expect(title).to_have_text(order[1])
        page.keyboard.press("i")           # fiche par-dessus, puis retour au tri
        expect(page.locator("#details h3")).to_have_text(order[1])
        page.keyboard.press("Escape")
        expect(page.locator("#details")).to_be_hidden()
        page.keyboard.press("Space")       # laissée dans la liste
        page.keyboard.press("m")
        page.click("#triage [data-t=hide]")
        page.keyboard.press("Space")       # le bouton cliqué ne se redéclenche pas
        expect(page.locator(".t-end")).to_contain_text("1 gardée · 2 masquées · 2 laissées")
        page.click("#triage [data-t=close]")
        page.wait_for_function("document.querySelectorAll('#ads .ad').length === 3")
        assert _titles(page) == [order[0], order[1], order[4]]
        expect(page.locator("#triage-open")).to_have_text("Tri rapide")

        # Tout est enregistré : rien à retrier après rechargement, sauf demande.
        page.reload()
        page.wait_for_selector("#ads .ad")
        page.click("#triage-open")
        expect(page.locator(".t-end")).to_contain_text("Tout est déjà trié")
        page.click("#triage [data-t=again]")
        expect(page.locator("#t-count")).to_have_text("1 / 3")
        page.keyboard.press("Escape")
        page.click("#f-status [data-value=hidden]")
        page.wait_for_function("document.querySelectorAll('#ads .ad').length === 2")
        assert sorted(_titles(page)) == sorted([order[2], order[3]])
        browser.close()
    assert errors == []


def test_search_results_share_the_sorting(server):
    """Onglet Recherche : mêmes verdicts et tris, toutes les pages de résultats, affichage en liste mémorisé."""
    sync_api = pytest.importorskip("playwright.sync_api")
    from test_web_tri import deal, store

    expect = sync_api.expect
    store(*[deal(i, f"Imprimante photo Canon numéro {i}", 60 + i, description="Très bon état") for i in range(1, 46)])
    errors = []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        found = page.request.get(f"{server}/api/ads").json()["ads"]
        page.route("**/api/search-results*", lambda route: route.fulfill(json={
            "query": "canon", "queries": ["canon"], "running": False, "ads": found}))
        page.goto(server)
        page.click(".tab[data-tab=search]")
        page.wait_for_selector("#search-results .ad")
        expect(page.locator("#search-count")).to_contain_text("46 résultats sur 46 · 1–20 affichés")
        expect(page.locator("#f-status")).to_be_hidden()  # « Écartées », « Favoris » : onglet Annonces seulement
        page.select_option("#f-sort", "price")
        assert _titles(page, "#search-results")[0].endswith("numéro 1")
        page.click("#search-pager [data-page='3']")
        assert len(_titles(page, "#search-results")) == 6
        page.fill("#qs-exclude", "numéro 4")
        expect(page.locator("#search-count")).to_contain_text("masqué(s) par vos filtres")
        page.click("#f-view [data-view=list]")
        page.click(".tab[data-tab=ads]")
        expect(page.locator("#ads")).to_have_class("grid list")
        browser.close()
    assert errors == []


def test_phone_layout_and_swipe(server, monkeypatch):
    """Téléphone : rien ne dépasse de l'écran (suivi d'un passage compris), une fiche glissée à gauche est masquée."""
    sync_api = pytest.importorskip("playwright.sync_api")
    expect = sync_api.expect
    _one_of_each()
    last = progress.Progress()
    last.log_search("Vinted", "thinkpad (t480,t490,t14,x280,x390)", 25)
    last.add_cost("Vinted", 0.0123)
    last.done("Vinted", "312 annonces · 12 nouvelles · 3 analysées · 1 notifiées")
    last.done("Facebook", "Facebook demande de se connecter : mettez headless: false dans config.yaml", ok=False)
    monkeypatch.setattr(progress, "current", last)
    errors = []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("**/api/status", lambda route: route.fulfill(json={
            **route.fetch().json(), "restart_needed": True}))
        page.goto(server)
        page.wait_for_selector("#ads .ad")
        expect(page.locator("#setup")).to_contain_text("relancez start_ui.bat")
        expect(page.locator("#progress .prog-row.failed")).to_contain_text("dans config.yaml")
        expect(page.locator("#progress .prog-row .spin")).to_have_text(["✓", "⚠"])
        expect(page.locator("#progress .total .prog-cost")).to_have_text("0,0123 $")

        def overflow():
            """Ce qui élargit la page : l'élément le plus profond dont le retrait supprime le débordement."""
            return page.evaluate("""() => {
                const root = document.documentElement, extra = () => root.scrollWidth - root.clientWidth;
                const px = extra();
                if (px <= 0) return null;
                const guilty = (el) => {
                    el.style.setProperty("display", "none", "important");
                    const found = extra() < px;
                    el.style.removeProperty("display");
                    return found;
                };
                let el = document.body;
                for (let next = el; next; next = [...el.children].find(guilty)) el = next;
                return `${px} px : ${el.outerHTML.slice(0, 160)}`;
            }""")

        too_wide = {}
        page.click("#toggle-filters")
        for tab in ("ads", "search", "saved", "analyze", "stats", "purchases", "searches", "categories", "filters",
                    "settings", "ads"):
            page.click(f".tab[data-tab={tab}]")
            page.wait_for_timeout(120)
            too_wide[tab] = overflow()
        assert not any(too_wide.values()), too_wide

        order = _titles(page)
        page.click("#triage-open")
        expect(page.locator("#triage h3")).to_have_text(order[0])
        for block in (".stats", ".verdict", ".t-photo"):  # visibles, pas écrasés
            assert page.locator(f"#triage {block}").bounding_box()["height"] > 40
        touch = context.new_cdp_session(page)

        def swipe(start, end):
            touch.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": start, "y": 300}]})
            for step in range(1, 6):
                x = start + (end - start) * step / 5
                touch.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": 300}]})
            touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

        swipe(200, 160)  # trop court : rien ne change
        expect(page.locator("#triage h3")).to_have_text(order[0])
        swipe(300, 60)
        expect(page.locator("#triage h3")).to_have_text(order[1])
        page.click("#triage header [data-t=close]")
        page.wait_for_function("document.querySelectorAll('#ads .ad').length === 4")
        assert order[0] not in _titles(page)
        browser.close()
    assert errors == []


SEARCH_URLS = [
    ("https://www.leboncoin.fr/recherche?category=15&text=thinkpad%20t480&locations=Lyon_69003__45.76_4.85_5000_20000"
     "&price=50-200&owner_type=private&shippable=1",
     {"site": "leboncoin", "query": "thinkpad t480", "min_price": "50", "max_price": "200", "delivery": "ship",
      "seller": "particulier", "near": "69003", "km": "20"}),
    ("https://www.leboncoin.fr/recherche?text=ps5&price=min-150&locations=Paris__48.86_2.33_9256",
     {"query": "ps5", "min_price": "", "max_price": "150", "near": "Paris", "km": "10"}),
    ("https://www.leboncoin.fr/recherche?text=ps5&locations=d_69&price=80-max",
     {"query": "ps5", "min_price": "80", "max_price": "", "near": "", "km": ""}),
    ("https://www.vinted.fr/catalog?search_text=steam+deck&price_from=100&price_to=260&order=newest_first",
     {"site": "vinted", "query": "steam deck", "min_price": "100", "max_price": "260"}),
    ("https://www.ebay.fr/sch/139971/i.html?_nkw=ps5+-boite+-manette&_udlo=20&_udhi=150,50&LH_ItemCondition=7000",
     {"site": "ebay", "query": "ps5", "exclude": ["boite", "manette"], "min_price": "20", "condition": "parts"}),
    ("https://www.ebay.fr/sch/i.html?_nkw=dyson&LH_ItemCondition=3000%7C7000", {"condition": "any"}),
    ("https://www.facebook.com/marketplace/paris/search?query=dyson%20v11&minPrice=10&maxPrice=90",
     {"site": "facebook", "query": "dyson v11", "min_price": "10", "max_price": "90"}),
    ("https://www.vinted.fr/items/123-ps5?ref=/catalog", {"site": "vinted", "ad": True}),
    ("https://www.leboncoin.fr/ad/consoles/2345678901", {"ad": True}),
]


def test_search_taken_from_a_pasted_address(server):
    """Adresse d'une recherche leboncoin, Vinted, eBay ou Facebook collée : mots et critères repris."""
    sync_api = pytest.importorskip("playwright.sync_api")
    errors = []
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(server)
        page.wait_for_selector("#ads .ad")
        for url, expected in SEARCH_URLS:
            found = page.evaluate("(url) => searchFromUrl(url)", url)
            assert {key: found.get(key) for key in expected} == expected, url
        assert page.evaluate("[searchFromUrl('ps5'), searchFromUrl('https://exemple.fr/?q=ps5')]") == [None, None]

        page.click(".tab[data-tab=search]")
        page.fill("#qs-price", "999")
        page.fill("#qs-query", SEARCH_URLS[0][0])
        expected = {"query": "thinkpad t480", "min": "50", "price": "200", "delivery": "ship",
                    "seller": "particulier", "near": "69003", "km": "20"}
        assert {key: page.input_value(f"#qs-{key}") for key in expected} == expected
        assert page.input_value("#f-near") == "69003"  # les filtres de la liste suivent, comme à la main

        page.fill("#qs-query", "https://www.vinted.fr/catalog?catalog[]=2994")  # aucun mot : on le dit
        sync_api.expect(page.locator("#toast")).to_contain_text("Pas de mots recherchés")
        page.fill("#qs-query", SEARCH_URLS[7][0])  # lien d'une annonce : onglet Analyse
        sync_api.expect(page.locator("#tab-analyze")).to_be_visible()
        assert page.input_value("#link-url") == SEARCH_URLS[7][0]

        page.click(".tab[data-tab=saved]")  # recherche enregistrée : l'adresse ajoute un modèle et ses critères
        page.click("#add-saved")
        card = page.locator("#saved-list [data-saved]").last
        card.locator('[data-s="queries"] .tag-input').evaluate("""(input, text) => {
            const data = new DataTransfer();
            data.setData("text", text);
            input.dispatchEvent(new ClipboardEvent("paste", { clipboardData: data, bubbles: true, cancelable: true }));
        }""", SEARCH_URLS[4][0])
        sync_api.expect(card.locator('[data-s="queries"] .tag')).to_have_text(["ps5✕"])
        sync_api.expect(card.locator('[data-s="exclude"] .tag')).to_have_text(["boite✕", "manette✕"])
        assert card.locator('[data-s="condition"]').input_value() == "parts"
        browser.close()
    assert errors == []


def test_installation_status_and_automatic_pass(server):
    """Réglages : problème d'un site avec l'image de la page reçue, messages en attente, passage automatique."""
    import asyncio

    from dealsniper.config import config_file
    from dealsniper.sites.base import snapshot_path

    sync_api = pytest.importorskip("playwright.sync_api")
    snapshot_path("ebay").parent.mkdir(parents=True)
    snapshot_path("ebay").write_bytes(b"\x89PNG")
    with Database(data_dir() / "dealsniper.db") as db:
        asyncio.run(db.record_site_error("ebay", "aucune annonce sur 40 recherches"))
        db.set_meta("notif:telegram", "connexion impossible")
        db.keep_message("telegram", {"text": "é"})
    errors = []
    with sync_api.sync_playwright() as p, pytest.MonkeyPatch.context() as patch:
        for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "EBAY_CLIENT_ID", "EBAY_CLIENT_SECRET"):
            patch.setenv(key, "test")
        for module in (awake, startup):
            patch.setattr(module, "SUPPORTED", True)  # réglages propres à Windows, visibles aussi pendant ce test
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(server)
        page.click("#setup [data-goto-keys]")
        lines = page.locator("#status-list li")
        sync_api.expect(lines.filter(has_text="Telegram")).to_contain_text(
            "Telegram : connexion impossible · 1 message en attente, renvoyé automatiquement")
        site = lines.filter(has_text="eBay")
        sync_api.expect(site).to_contain_text("dernier passage : aucune annonce sur 40 recherches")
        assert site.locator("a").get_attribute("href") == "/api/sites/ebay/page"

        page.click("#set-nav [data-sec=set-run]")
        page.wait_for_function("settings !== null")  # réglages chargés
        assert page.input_value("#s-auto") == ""  # jamais, tant qu'on ne l'a pas demandé
        page.select_option("#s-auto", "120")
        assert page.is_checked("#s-awake") and not page.is_checked("#s-startup")
        page.locator(".setting", has_text="Garder le PC éveillé").locator(".switch").click()
        page.locator(".setting", has_text="Lancer avec Windows").locator(".switch").click()
        sync_api.expect(page.locator("#save-status")).to_contain_text("non enregistrées")
        page.keyboard.press("Control+s")
        page.wait_for_function("document.querySelector('#save-status').innerText.includes('Tout est enregistré')")
        assert load_config(config_file())["schedule"] == {"every_minutes": 120, "keep_awake": False}
        assert startup.enabled()
        page.reload()
        page.wait_for_function("document.querySelector('#s-auto').value === '120'")
        assert not page.is_checked("#s-awake") and page.is_checked("#s-startup")
        for module in (awake, startup):
            patch.setattr(module, "SUPPORTED", False)
        page.reload()
        page.wait_for_function("document.querySelector('#s-auto').value === '120'")
        for title in ("Garder le PC éveillé", "Lancer avec Windows"):
            sync_api.expect(page.locator(".setting", has_text=title)).to_be_hidden()
        browser.close()
    assert errors == []


def test_copy_from_an_open_ad_on_a_phone(server):
    """Téléphone sur le Wi-Fi (http) : « Copier » dans la fiche copie vraiment, et le message passe devant la fiche."""
    sync_api = pytest.importorskip("playwright.sync_api")
    text = "Vends PC en panne. " + "Écran parfait, clavier AZERTY. " * 60 + "\nVendu sans chargeur."
    with Database(data_dir() / "dealsniper.db") as db:
        ad = db.ad_data("ebay:100000000001")
        db._save_data([(ad["uid"], {**ad, "description": text})])
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        context.grant_permissions(["clipboard-read"])  # pour relire ce qui est copié
        page = context.new_page()
        page.set_default_timeout(8000)
        page.add_init_script("Object.defineProperty(window, 'isSecureContext', { value: false })")
        page.goto(server)
        page.click("#ads .ad [data-info]")
        toast, message = page.locator("#toast"), page.locator("#details [data-nego-text]")
        for button, notice in (("copy-desc", "Description copiée"), ("nego", "Message de négociation copié"),
                               ("copy-nego", "Message copié")):
            page.click(f"#details [data-{button}]")
            sync_api.expect(toast).to_contain_text(notice)
            copied = page.evaluate("navigator.clipboard.readText()").replace("\r\n", "\n")  # Windows
            assert copied == (text if button == "copy-desc" else message.input_value())
            box = toast.bounding_box()
            center = {"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2, "width": 8, "height": 8}
            seen = page.screenshot(clip=center)
            toast.evaluate("(el) => el.style.visibility = 'hidden'")
            assert page.screenshot(clip=center) != seen, "message caché derrière la fiche"
            toast.evaluate("(el) => el.style.visibility = ''")
            page.evaluate("copyText('autre chose')")
        browser.close()


def test_server_stopped_keeps_the_list_and_says_so(server):
    """Fenêtre noire fermée, Wi-Fi coupé : les annonces restent affichées, et chaque action ratée est expliquée."""
    sync_api = pytest.importorskip("playwright.sync_api")
    errors = []
    with Database(data_dir() / "dealsniper.db") as db:
        db.add_purchase({"title": "Dell Latitude", "buy_price": 50})
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("dialog", lambda dialog: dialog.accept())
        page.goto(server)
        page.click(".tab[data-tab=purchases]")
        page.wait_for_selector("#p-list [data-del]")
        page.route("**/api/**", lambda route: route.abort("connectionrefused"))

        def refused(action):
            page.evaluate("toast('')")
            action()
            sync_api.expect(page.locator("#toast")).to_contain_text("ne répond plus")

        refused(lambda: page.click("#p-list [data-del]"))
        assert page.locator("#p-list [data-del]").count() == 1
        page.click(".tab[data-tab=ads]")
        refused(lambda: page.evaluate("loadAds()"))
        refused(lambda: page.click("#ads .ad [data-fav]"))
        assert page.locator("#ads .ad").count() == 1
        browser.close()
    assert errors == []


def test_status_follows_the_passes_and_hidden_banner_stays_hidden(server):
    """Fin d'un passage : état des sites relu, sites cochés gardés ; bandeau masqué tant que le problème est le même."""
    sync_api = pytest.importorskip("playwright.sync_api")
    errors = []
    site = {"name": "leboncoin", "label": "leboncoin", "ok": True, "reason": "", "last_ok": "2020-01-01T10:00:00+00:00",
            "last_count": 3, "last_error": "HTTP 403", "paused_until": None, "snapshot": False}
    ebay = {**site, "name": "ebay", "label": "eBay", "last_error": None}
    facebook = {**ebay, "name": "facebook", "label": "Facebook", "ok": False, "off": True, "reason": "désactivé"}
    report = {"demo": False, "restart_needed": False, "anthropic": True, "ai_enabled": True, "error": None,
              "channels": ["telegram"], "channel_problems": {}, "waiting_messages": 0, "sites": [site, ebay, facebook]}
    with sync_api.sync_playwright() as p:
        browser = _browser(p)
        page = browser.new_page()
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.route("**/api/status", lambda route: route.fulfill(json=report))
        page.goto(server)
        banner = page.locator("#setup")
        sync_api.expect(banner).to_contain_text("leboncoin en erreur")
        assert "Facebook" not in banner.inner_text()  # coupé exprès : rien à régler
        sync_api.expect(page.locator("#status-list li").last).to_have_text("– Facebook : désactivé")
        page.click("#setup [data-hide-setup]")
        page.evaluate("document.querySelector('#qs-sites [data-site=ebay]').click()")

        site["last_ok"] = "2021-01-01T10:00:00+00:00"  # même problème, « il y a … » différent : toujours masqué
        page.evaluate("setRunning(true); setRunning(false)")
        sync_api.expect(page.locator("#status-list li").filter(has_text="leboncoin")).to_contain_text("HTTP 403")
        page.wait_for_timeout(300)
        sync_api.expect(banner).to_be_hidden()
        assert page.evaluate("quickSearchCriteria().sites") == ["ebay"]

        site.update(last_error="HTTP 429", paused_until="2099-01-01T10:00:00+00:00")  # autre problème : il revient
        page.evaluate("setRunning(true); setRunning(false)")
        sync_api.expect(banner).to_contain_text("leboncoin en pause")
        browser.close()
    assert errors == []
