"""End-to-end test of « Trouver qui recrute » and « Préparer un message » (plan 2026-11-28, lot 6), in a real browser,
at both widths.

Not part of `manage.py test` (e2e/ has no __init__.py). Run it with:

    .venv/bin/python manage.py test e2e.test_contacts

and, to save a full-page screenshot of every state at both widths for the design review:

    E2E_SCREENSHOTS=.impeccable/review/e2e .venv/bin/python manage.py test e2e.test_contacts

Needs requirements-dev.txt (Playwright). axe-core runs on every state: no serious or critical violation. The engines
are the fake ones (CLAUDE_ENGINE, TREG_ENGINE), the offer and the people are fictitious. The search thread is held on
an event so that the « en cours » state can be seen and polled by the page's script.
"""
import json
import os
import re
import threading
from datetime import datetime, timezone as utc
from pathlib import Path
from unittest import mock

# Playwright's sync API runs an event loop in this thread; the test still talks to the database synchronously.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

from cryptography.fernet import Fernet  # noqa: E402
from django.conf import settings  # noqa: E402
from django.contrib.staticfiles.testing import StaticLiveServerTestCase  # noqa: E402
from django.test import Client, override_settings  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from accounts.testing import make_finished_profile  # noqa: E402
from config.testing import PLAIN_STATIC  # noqa: E402
from contacts import tasks  # noqa: E402
from contacts.models import Contact  # noqa: E402
from jobs.testing import make_offer, make_source  # noqa: E402
from llm import fake as llm_fake  # noqa: E402
from matching import message  # noqa: E402
from matching.models import Application, Feedback, Score  # noqa: E402
from treg import fake, keys  # noqa: E402

AXE = Path(__file__).resolve().parent / "vendor" / "axe.min.js"
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}
BLOCKING = {"serious", "critical"}
KEY = "treg_CANARY0123456789abcdefABCDEF"  # fictive
NAMED = "Atelier Lumière"


@override_settings(STORAGES=PLAIN_STATIC, DEV_EMAILS=[], CLAUDE_ENGINE="fake", TREG_ENGINE="fake",
                   OPENROUTER_KEYS_FERNET=[Fernet.generate_key().decode()])
class ContactsEndToEnd(StaticLiveServerTestCase):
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
        fake.reset()
        self.addCleanup(fake.reset)
        llm_fake.reset()
        self.addCleanup(llm_fake.reset)
        llm_fake.set_response(message.TASK, {
            "objet": "Candidature : chargée de médiation culturelle",
            "mail": "Bonjour Camille,\n\nVotre atelier cherche une chargée de médiation à Lyon. Mon parcours auprès "
                    "des publics répond à cette demande.\n\nBien cordialement",
            "linkedin": "Bonjour Camille, votre offre de médiation à Lyon retient mon attention. Pouvons-nous en "
                        "parler ?"})
        self.shots = Path(os.environ["E2E_SCREENSHOTS"]) if os.environ.get("E2E_SCREENSHOTS") else None
        if self.shots:
            self.shots.mkdir(parents=True, exist_ok=True)
        self.user = make_finished_profile("nora@example.fr").user
        source = make_source(name="Source fictive", domains=[])
        self.offer = make_offer(
            source, external_id="1", title="Chargée de médiation culturelle", employer=NAMED, location="Lyon",
            contract="CDI", summary="Accueil des groupes scolaires et conception d’ateliers.",
            url="https://example.fr/offre/1", source_license="Données Source fictive, licence ouverte",
            published_at=datetime(2026, 10, 14, 9, tzinfo=utc.utc))
        Score.objects.create(user=self.user, offer=self.offer, score=9, category=Score.Category.TO_REVIEW,
                             reason="Vous voulez parler aux publics.")
        Feedback.objects.create(user=self.user, offer=self.offer, verdict=Feedback.Verdict.YES)
        # The search thread waits for the test: the page can show « en cours » and its script poll the state.
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        real = tasks.spawn

        def held(target, *args):
            real(lambda *a: (self.release.wait(20), target(*a)), *args)

        patch = mock.patch("contacts.tasks.spawn", side_effect=held)
        patch.start()
        self.addCleanup(patch.stop)

    def open(self, viewport):
        context = self.browser.new_context(viewport=viewport, locale="fr-FR", java_script_enabled=True)
        context.set_default_timeout(15000)
        self.addCleanup(context.close)
        client = Client()
        client.force_login(self.user)
        cookie = client.cookies[settings.SESSION_COOKIE_NAME]
        context.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": cookie.value,
                              "url": self.live_server_url}])
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.live_server_url)
        self.page = context.new_page()
        self.width = viewport["width"]
        self.shot_number = 0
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
        self.page.screenshot(path=str(self.shots / f"contacts-{self.width}-{self.shot_number:02d}-{name}.png"),
                             full_page=True)

    def walk(self, viewport):
        page = self.page = self.open(viewport)
        card = page.locator(".history__item", has_text="Chargée de médiation culturelle")

        # Without a treg key: a link to « Brancher treg », no search button.
        page.goto(f"{self.live_server_url}/mes-offres/?avis=yes")
        expect(card.get_by_role("button", name="Trouver qui recrute")).to_have_count(0)
        self.check("oui-sans-cle")
        card.get_by_role("link", name="Brancher treg pour trouver qui recrute").click()
        expect(page.get_by_role("heading", name="Brancher treg")).to_be_visible()
        self.check("brancher-treg")

        # The key goes back to the tab, which now offers the search.
        page.get_by_label("Votre clé treg").fill(KEY)
        page.get_by_role("button", name="Brancher treg").click()
        expect(page).to_have_url(re.compile(r"/mes-offres/"))
        expect(card.get_by_role("button", name="Trouver qui recrute")).to_be_visible()
        self.check("oui-avec-cle")

        # The search runs in the background: the page says so and its script polls the state, then reloads.
        card.get_by_role("button", name="Trouver qui recrute").click()
        expect(card.get_by_text("Recherche en cours")).to_be_visible()
        self.check("recherche-en-cours")
        self.release.set()
        expect(card.get_by_text("Camille Martin")).to_be_visible(timeout=20000)
        expect(card.get_by_text("Hugo Bernard")).to_be_visible()
        expect(card.get_by_text("Recherche en cours")).to_have_count(0)
        self.check("personnes-trouvees")

        # « Voir son mail » for the first person.
        camille = card.locator(".contacts__person", has_text="Camille Martin")
        camille.get_by_role("button", name="Voir son mail").click()
        expect(camille.get_by_role("link", name="@example.fr")).to_be_visible(timeout=20000)
        self.assertEqual(Contact.objects.get(name="Camille Martin").email, "camille.martin@example.fr")
        self.check("mail-trouve")

        # « Préparer un message pour Camille »: the texts, « Copier » and the follow-up.
        camille.get_by_role("button", name="Préparer un message pour Camille").click()
        expect(page.get_by_role("heading", name="Préparer un message")).to_be_visible()
        expect(page.get_by_text("Pour Camille Martin")).to_be_visible()
        mail = page.locator("#msg-mail")
        self.assertTrue(mail.input_value().strip())
        self.assertIn("mailto:camille.martin@example.fr", page.get_by_role("link", name="Ouvrir dans ma messagerie")
                      .get_attribute("href"))
        self.check("message")
        copy = page.locator("[data-copy=msg-mail]")
        copy.click()
        expect(copy).to_have_text("Copié")
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), mail.input_value())
        self.capture("message-copie")
        page.get_by_role("button", name="Marquer comme envoyée").click()
        expect(page).to_have_url(re.compile(r"/mes-offres/"))
        application = Application.objects.get(user=self.user, offer=self.offer)
        self.assertEqual(application.status, Application.Status.APPLIED)
        expect(card.get_by_text("Camille Martin")).to_be_visible()
        self.check("oui-envoyee")

    def test_walk_on_a_phone(self):
        keys.disconnect(self.user)
        self.walk(PHONE)

    def test_walk_on_a_desktop(self):
        keys.disconnect(self.user)
        self.walk(DESKTOP)
