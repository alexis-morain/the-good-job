"""End-to-end test of the connector's screens (plan 2026-11-29): « Brancher votre assistant », the consent screen, the
connection in « Mes données » and its disconnection, in a real browser, at both widths.

Not part of `manage.py test` (e2e/ has no __init__.py). Run it with:

    .venv/bin/python manage.py test e2e.test_assistant

and, to save a full-page screenshot of every state at both widths for the design review:

    E2E_SCREENSHOTS=.impeccable/review/e2e .venv/bin/python manage.py test e2e.test_assistant

Needs requirements-dev.txt (Playwright). axe-core runs on every state: no serious or critical violation. The assistant
is a fictitious client registered with a loopback return address on the live server; its code is exchanged by the
test client, then the token calls the MCP endpoint.
"""
import json
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

# Playwright's sync API runs an event loop in this thread; the test still talks to the database synchronously.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

from django.conf import settings  # noqa: E402
from django.contrib.staticfiles.testing import StaticLiveServerTestCase  # noqa: E402
from django.test import Client, override_settings  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from accounts.testing import make_finished_profile, make_profile  # noqa: E402
from assistant.models import Grant  # noqa: E402
from assistant.testing import make_client, pkce_pair  # noqa: E402
from config.testing import PLAIN_STATIC  # noqa: E402

AXE = Path(__file__).resolve().parent / "vendor" / "axe.min.js"
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}
BLOCKING = {"serious", "critical"}


@override_settings(STORAGES=PLAIN_STATIC, DEV_EMAILS=[], CLAUDE_ENGINE="fake", TREG_ENGINE="fake")
class AssistantEndToEnd(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.shots = Path(os.environ["E2E_SCREENSHOTS"]) if os.environ.get("E2E_SCREENSHOTS") else None
        if self.shots:
            self.shots.mkdir(parents=True, exist_ok=True)
        self.user = make_finished_profile("nora@example.fr").user
        self.redirect = f"{self.live_server_url}/retour-assistant-fictif"
        self.assistant = make_client("Claude", redirect_uris=(self.redirect,))

    def open(self, viewport, user=None):
        context = self.browser.new_context(viewport=viewport, locale="fr-FR", java_script_enabled=True)
        context.set_default_timeout(15000)
        self.addCleanup(context.close)
        client = Client()
        client.force_login(user or self.user)
        cookie = client.cookies[settings.SESSION_COOKIE_NAME]
        context.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": cookie.value,
                              "url": self.live_server_url}])
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.live_server_url)
        self.page = context.new_page()
        self.width = viewport["width"]
        self.shot_number = getattr(self, "shot_number", 0)
        return self.page

    def check(self, name):
        """axe-core on the current state (no serious or critical violation), and its screenshot when asked."""
        page = self.page
        page.wait_for_load_state("networkidle")
        if not page.evaluate("typeof window.axe !== 'undefined'"):
            page.add_script_tag(path=str(AXE))
        result = page.evaluate("async () => await axe.run(document, {resultTypes: ['violations']})")
        blocking = [v for v in result["violations"] if v["impact"] in BLOCKING]
        self.assertEqual(blocking, [], f"{self.width}px {name}: " + json.dumps(
            [(v["id"], v["impact"], [n["target"] for n in v["nodes"]]) for v in blocking], ensure_ascii=False))
        self.capture(name)
        page.evaluate("window.scrollTo(0, 0)")
        overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        self.assertLessEqual(overflow, 0, f"{self.width}px {name}: the page scrolls sideways")

    def capture(self, name):
        if not self.shots:
            return
        self.shot_number += 1
        self.page.wait_for_timeout(400)
        self.page.screenshot(path=str(self.shots / f"assistant-{self.width}-{self.shot_number:02d}-{name}.png"),
                             full_page=True)

    def authorize_url(self, challenge):
        return f"{self.live_server_url}/oauth/authorize?" + urlencode({
            "response_type": "code", "client_id": self.assistant.client_id, "redirect_uri": self.redirect,
            "code_challenge": challenge, "code_challenge_method": "S256", "state": "etat-fictif",
            "scope": "candidatures offline_access"})

    def walk(self, viewport):
        page = self.open(viewport)

        # « Mes données » without a connection leads to « Brancher votre assistant ».
        page.goto(f"{self.live_server_url}/mes-donnees/")
        row = page.locator("#assistants")
        expect(row).to_contain_text("Aucun.")
        self.check("mes-donnees-aucun")
        row.get_by_role("link", name="Brancher votre assistant").click()
        expect(page.get_by_role("heading", name="Brancher votre assistant")).to_be_visible()
        address = page.get_by_label("Adresse du connecteur")
        self.assertTrue(address.input_value().endswith("/mcp"))
        copy = page.locator("[data-copy=connector-url]")
        expect(copy).to_have_text("Copier l’adresse")
        copy.click()
        expect(copy).to_have_text("Copié")
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), address.input_value())
        self.check("brancher")

        # The assistant sends the person to the consent screen, which names it and where it goes back.
        verifier, challenge = pkce_pair()
        page.goto(self.authorize_url(challenge))
        expect(page.get_by_role("heading", name="Connecter « Claude » à votre compte ?")).to_be_visible()
        expect(page.get_by_text("localhost")).to_be_visible()
        self.check("accord")
        page.get_by_role("button", name="Autoriser l’accès").click()
        page.wait_for_url(re.compile(r"/retour-assistant-fictif\?"))
        query = parse_qs(urlparse(page.url).query)
        self.assertEqual(query["state"], ["etat-fictif"])

        # The assistant exchanges the code and calls the endpoint with its token.
        tokens = Client().post("/oauth/token", {
            "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": self.redirect,
            "client_id": self.assistant.client_id, "code_verifier": verifier}).json()
        answer = Client().post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                   "params": {"name": "mon_profil", "arguments": {}}}),
                               content_type="application/json",
                               HTTP_AUTHORIZATION=f"Bearer {tokens['access_token']}").json()
        self.assertFalse(answer["result"]["isError"])

        # The connection shows in « Mes données »; « Déconnecter » ends it.
        page.goto(f"{self.live_server_url}/mes-donnees/")
        expect(row).to_contain_text("« Claude », connecté le")
        self.check("mes-donnees-connecte")
        row.get_by_role("button", name="Déconnecter Claude").click()
        expect(row).to_contain_text("Aucun.")
        self.assertFalse(Grant.objects.filter(user=self.user).exists())

        # A refusal goes back to the assistant with access_denied.
        page.goto(self.authorize_url(pkce_pair()[1]))
        page.get_by_role("button", name="Refuser").click()
        page.wait_for_url(re.compile(r"error=access_denied"))

    def test_walk_on_a_phone(self):
        self.walk(PHONE)

    def test_walk_on_a_desktop(self):
        self.walk(DESKTOP)

    def test_an_unfinished_questionnaire_is_asked_to_finish(self):
        for viewport in (PHONE, DESKTOP):
            page = self.open(viewport, make_profile(f"lea{viewport['width']}@example.fr").user)
            page.goto(self.authorize_url(pkce_pair()[1]))
            expect(page.get_by_role("heading", name="Terminez d’abord votre questionnaire")).to_be_visible()
            self.check("accord-questionnaire")
            page.goto(f"{self.live_server_url}/assistant/")
            expect(page.get_by_text("Terminez d’abord le questionnaire")).to_be_visible()
            self.check("brancher-questionnaire")
