"""Ouvre l'interface dans un vrai navigateur et vérifie qu'aucune erreur JavaScript ne survient.

Ignoré si Playwright ou son navigateur ne sont pas installés (chemin du navigateur réglable avec
PLAYWRIGHT_CHROMIUM_EXECUTABLE).
"""

import os
import threading

import pytest
from werkzeug.serving import make_server

from dealsniper.web.app import create_app


@pytest.fixture
def server(client):
    app_server = make_server("127.0.0.1", 0, create_app())
    thread = threading.Thread(target=app_server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{app_server.server_port}"
    app_server.shutdown()


def test_every_tab_loads_without_javascript_errors(server):
    sync_api = pytest.importorskip("playwright.sync_api")
    errors = []
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
        except Exception as exc:  # navigateur absent
            pytest.skip(f"navigateur indisponible : {exc}")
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


def _browser(p):
    try:
        return p.chromium.launch(executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_EXECUTABLE") or None)
    except Exception as exc:  # navigateur absent
        pytest.skip(f"navigateur indisponible : {exc}")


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


def test_phone_layout_and_swipe(server):
    """Téléphone : rien ne dépasse de l'écran, et une fiche glissée à gauche est masquée."""
    sync_api = pytest.importorskip("playwright.sync_api")
    expect = sync_api.expect
    _one_of_each()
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

        def overflow():
            return page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")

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
