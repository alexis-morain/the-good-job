"""End-to-end test of « Mon parcours », « CV pour cette offre » and « Lettre pour cette offre »
(plans/2026-11-29-cv-sur-mesure.md, lot 7), in a real browser, at both widths.

Not part of `manage.py test` (e2e/ has no __init__.py). Run it with:

    .venv/bin/python manage.py test e2e.test_career

and, to save a full-page screenshot of every state at both widths for the design review:

    E2E_SCREENSHOTS=.impeccable/review/e2e .venv/bin/python manage.py test e2e.test_career

Needs requirements-dev.txt (Playwright). axe-core runs on every state: no serious or critical violation. Claude is
the fake engine; the CV is a fictitious PDF made in memory and read by the real extractor.
"""
import io
import json
import os
import re
from pathlib import Path

# Playwright's sync API runs an event loop in this thread; the test still talks to the database synchronously.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

import pypdf  # noqa: E402
from django.conf import settings  # noqa: E402
from django.contrib.staticfiles.testing import StaticLiveServerTestCase  # noqa: E402
from django.test import Client, override_settings  # noqa: E402
from playwright.sync_api import expect, sync_playwright  # noqa: E402

from accounts.testing import make_finished_profile  # noqa: E402
from career import extract, letter, tailor  # noqa: E402
from career.models import CareerProfile  # noqa: E402
from config.testing import PLAIN_STATIC  # noqa: E402
from jobs.testing import make_offer, make_source  # noqa: E402
from llm import fake  # noqa: E402
from matching.models import Feedback, Score  # noqa: E402
from onboarding.testing import make_pdf  # noqa: E402

AXE = Path(__file__).resolve().parent / "vendor" / "axe.min.js"
PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}
BLOCKING = {"serious", "critical"}
LISTS = {
    "experiences": [
        {"title": "Chargée de médiation", "employer": "Musée fictif", "start": "2022", "end": "2025", "place": "Lyon",
         "achievements": ["Accueil de 120 groupes scolaires par an", "Conception de 8 ateliers pour les familles"]},
        {"title": "Médiatrice", "employer": "Centre d’art fictif", "start": "2019", "end": "2022", "place": "Grenoble",
         "achievements": ["Visites guidées en anglais"]}],
    "skills": ["Médiation culturelle", "Conception d’ateliers", "Accueil des publics"],
    "education": [{"title": "Master médiation culturelle", "school": "Université fictive", "year": "2019"}],
    "languages": ["Anglais courant"],
}
CHOICE = {"accroche": "Chargée de médiation, accueil des groupes scolaires et conception d’ateliers",
          "experiences": [{"id": "E1", "achievements": [
              {"id": "E1R1", "text": "Accueil de 120 groupes scolaires par an"},
              {"id": "E1R2", "text": "Conception de 8 ateliers pour les familles"}]}],
          "skills": ["C1", "C2", "C3"]}
LETTER = {
    "objet": "Candidature : chargée de médiation culturelle",
    "lettre": "Madame, Monsieur,\n\nVotre atelier accueille des groupes scolaires à Lyon. Au Musée fictif, j’ai "
              "accueilli 120 groupes scolaires par an.\n\nJ’y ai aussi conçu 8 ateliers pour les familles.\n\n"
              "Bien cordialement",
    "pourquoi_nous": "Votre atelier, à Lyon, met les groupes scolaires au cœur de son travail.",
    "pourquoi_poste": "La médiation culturelle est mon métier depuis le Musée fictif.",
}


@override_settings(STORAGES=PLAIN_STATIC, DEV_EMAILS=[], CLAUDE_ENGINE="fake", CV_DAILY_CAP=100)
class CareerEndToEnd(StaticLiveServerTestCase):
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
        fake.set_response(extract.TASK, LISTS)
        fake.set_response(tailor.TASK, CHOICE)
        fake.set_response(letter.TASK, LETTER)
        self.shots = Path(os.environ["E2E_SCREENSHOTS"]) if os.environ.get("E2E_SCREENSHOTS") else None
        if self.shots:
            self.shots.mkdir(parents=True, exist_ok=True)
        self.user = make_finished_profile("nora@example.fr").user
        source = make_source(name="Source fictive", domains=[])
        self.offer = make_offer(
            source, external_id="1", title="Chargée de médiation culturelle", employer="Atelier Lumière",
            location="Lyon", contract="CDI", summary="Accueil des groupes scolaires et conception d’ateliers.",
            url="https://example.fr/offre/1")
        Score.objects.create(user=self.user, offer=self.offer, score=9, category=Score.Category.TO_REVIEW)
        Feedback.objects.create(user=self.user, offer=self.offer, verdict=Feedback.Verdict.YES)

    def open(self, viewport):
        context = self.browser.new_context(viewport=viewport, locale="fr-FR", accept_downloads=True)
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
        if self.shots:
            self.shot_number += 1
            page.wait_for_timeout(300)
            page.screenshot(path=str(self.shots / f"career-{self.width}-{self.shot_number:02d}-{name}.png"),
                            full_page=True)
        page.evaluate("window.scrollTo(0, 0)")
        overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        self.assertLessEqual(overflow, 0, f"{self.width}px {name}: the page scrolls sideways")

    def pdf_text(self, download):
        data = Path(download.path()).read_bytes()
        return "\n".join(page.extract_text() for page in pypdf.PdfReader(io.BytesIO(data)).pages)

    def walk(self, viewport):
        page = self.open(viewport)
        base = self.live_server_url

        # « Mes données » leads to « Mon parcours », empty: two ways in.
        page.goto(f"{base}/mes-donnees/")
        page.get_by_role("link", name="Remplir mon parcours").click()
        expect(page.get_by_role("heading", name="Mon parcours", exact=True)).to_be_visible()
        self.check("parcours-vide")

        # Without consent, the CV is not read.
        page.locator("#id_cv").set_input_files({"name": "cv.pdf", "mimeType": "application/pdf",
                                                "buffer": make_pdf()})
        page.get_by_role("button", name="Lire mon CV").click()
        expect(page.get_by_text("Cochez la case").first).to_be_visible()
        self.assertFalse(CareerProfile.objects.exists())
        self.check("sans-consentement")

        # With it: the lists read, the identity prefilled with the account's address.
        page.locator("#consent-cv").check()
        page.locator("#id_cv").set_input_files({"name": "cv.pdf", "mimeType": "application/pdf",
                                                "buffer": make_pdf()})
        page.get_by_role("button", name="Lire mon CV").click()
        expect(page.get_by_label("Poste").first).to_have_value("Chargée de médiation")
        expect(page.get_by_label("Adresse mail")).to_have_value("nora@example.fr")
        self.check("parcours-lu")

        # Corrected and saved.
        page.get_by_label("Nom et prénom").fill("Nora Testard")
        page.get_by_label("Téléphone").fill("06 00 00 00 00")
        page.get_by_role("button", name="Enregistrer mon parcours").click()
        expect(page.get_by_text("Parcours enregistré.")).to_be_visible()
        self.assertEqual(CareerProfile.objects.get().data["identity"]["name"], "Nora Testard")
        self.check("parcours-enregistre")

        # « Mes offres », the « Oui »: the CV for the offer, previewed, then its PDF.
        page.goto(f"{base}/mes-offres/?avis=yes")
        self.check("oui-boutons")
        page.get_by_role("button", name="CV pour cette offre").click()
        expect(page.get_by_role("heading", name="CV pour cette offre")).to_be_visible()
        sheet = page.get_by_role("article", name="Aperçu du CV")
        expect(sheet.get_by_text("Accueil de 120 groupes scolaires par an")).to_be_visible()
        expect(sheet.get_by_text("Médiatrice")).to_have_count(0)
        self.check("cv-apercu")
        with page.expect_download() as caught:
            page.get_by_role("button", name="Télécharger le PDF").click()
        download = caught.value
        self.assertRegex(download.suggested_filename, r"^cv-.*\.pdf$")
        text = self.pdf_text(download)
        for part in ("Nora Testard", "Chargée de médiation culturelle", "Accueil de 120 groupes scolaires par an"):
            self.assertIn(part, text)

        # The letter: edited in the page, copied, then its PDF holds the edited text.
        page.get_by_role("link", name="Retour à Mes offres").click()
        page.get_by_role("button", name="Lettre pour cette offre").click()
        expect(page.get_by_role("heading", name="Lettre pour cette offre")).to_be_visible()
        expect(page.get_by_label("Pourquoi nous ?")).not_to_be_empty()
        self.check("lettre")
        copy = page.locator("[data-copy=pourquoi-nous]")
        copy.click()
        expect(copy).to_have_text("Copié")
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), page.locator("#pourquoi-nous").input_value())
        body = page.locator("#lettre-texte")
        body.fill(body.input_value().replace("Bien cordialement", "Disponible dès mars.\n\nBien cordialement"))
        with page.expect_download() as caught:
            page.get_by_role("button", name="Télécharger le PDF").click()
        text = self.pdf_text(caught.value)
        self.assertIn("Disponible dès mars.", text)
        self.assertIn("Objet : Candidature : chargée de médiation culturelle", text)
        self.assertRegex(caught.value.suggested_filename, r"^lettre-.*\.pdf$")

        # Back on « Mon parcours »: deleting it withdraws the consent.
        page.goto(f"{base}/mon-parcours/")
        page.get_by_role("button", name="Supprimer mon parcours").click()
        expect(page.get_by_role("button", name="Remplir à la main")).to_be_visible()
        self.assertFalse(CareerProfile.objects.exists())
        self.assertTrue(re.search(r"/mon-parcours/$", page.url))

    def test_walk_on_a_phone(self):
        self.walk(PHONE)

    def test_walk_on_a_desktop(self):
        self.walk(DESKTOP)
