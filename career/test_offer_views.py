"""« CV pour cette offre » and « Lettre pour cette offre », their pages and PDFs (plans/2026-11-29-cv-sur-mesure.md,
2.2, 2.3, D9, D10, 4.1). Claude is the fake engine. All fictitious."""
import copy
import html
import json
import re

from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.testing import make_finished_profile
from career import letter, tailor
from career.test_letter import GOOD as LETTER
from career.models import CareerProfile
from career.test_pdf import text_of
from career.test_profile import SAMPLE
from career.test_tailor import CHOICE
from config.testing import PLAIN_STATIC, assert_french_copy, assert_unique_ids
from jobs.testing import OfferMaker, make_source
from llm import fake
from matching.models import Feedback, Score

YES, NO = Feedback.Verdict.YES, Feedback.Verdict.NO


@override_settings(STORAGES=PLAIN_STATIC, CLAUDE_ENGINE="fake")
class OfferPageTestCase(OfferMaker, TestCase):
    def setUp(self):
        fake.reset()
        self.now = timezone.now()
        self.source = make_source(name="Source fictive")
        self.profile = make_finished_profile(summary_text="Vous cherchez une régie dans le spectacle vivant, à Lyon.")
        self.user = self.profile.user
        self.client.force_login(self.user)
        CareerProfile.objects.create(user=self.user, data=SAMPLE)
        self.offer_ = self.judged(title="Régisseur ou régisseuse", employer="Théâtre des Essais",
                                  location="Villeurbanne", contract="CDI", summary="Une régie pour la saison.",
                                  full_text="TEXTE COMPLET SECRET")

    def judged(self, verdict=YES, **fields):
        offer = self.offer(**fields)
        Score.objects.create(user=self.user, offer=offer, score=7, category=Score.Category.TO_REVIEW)
        Feedback.objects.create(user=self.user, offer=offer, verdict=verdict)
        return offer


class CVPageTests(OfferPageTestCase):
    def url(self, offer=None, pdf=False):
        return f"/mes-offres/{(offer or self.offer_).pk}/cv/{'pdf/' if pdf else ''}"

    def test_the_preview_and_the_choice_to_send_back(self):
        fake.set_response(tailor.TASK, CHOICE)
        response = self.client.post(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        page = response.content.decode()
        for shown in ("Nora Testard", "Régisseur ou régisseuse", "Budget de 300 000 €", "Sécurité des spectacles",
                      "Licence arts du spectacle", "Télécharger le PDF"):
            self.assertIn(shown, page)
        self.assertNotIn("Régisseuse plateau", page)  # not chosen
        posted = re.search(r'name="choix" value="([^"]*)"', page).group(1)
        self.assertEqual(json.loads(html.unescape(posted)), CHOICE)
        assert_french_copy(self, page)
        assert_unique_ids(self, page)

    def test_only_a_yes_and_a_post(self):
        fake.set_response(tailor.TASK, CHOICE)
        refused = self.judged(verdict=NO, title="Autre")
        self.assertEqual(self.client.post(self.url(refused)).status_code, 404)
        self.assertEqual(self.client.post(self.url(refused, pdf=True), {"choix": json.dumps(CHOICE)}).status_code, 404)
        self.assertEqual(self.client.get(self.url()).status_code, 405)
        self.assertEqual(fake.calls, [])
        self.client.logout()
        self.assertEqual(self.client.post(self.url()).status_code, 302)

    def test_without_parcours_a_link_to_it_and_no_call(self):
        CareerProfile.objects.all().delete()
        response = self.client.post(self.url())
        self.assertContains(response, "remplissez-le d’abord")
        self.assertContains(response, 'href="/mon-parcours/"')
        self.assertEqual(fake.calls, [])

    def test_the_pdf(self):
        response = self.client.post(self.url(pdf=True), {"choix": json.dumps(CHOICE)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn(".pdf", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        text, _ = text_of(response.content)
        self.assertIn("Budget de 300 000 €", text)
        self.assertIn("Nora Testard", text)
        self.assertEqual(fake.calls, [])  # no second call (D9)

    def test_a_fact_posted_by_hand_never_reaches_the_pdf(self):
        forged = copy.deepcopy(CHOICE)
        forged["accroche"] = "Directrice technique chez Google depuis 15 ans"
        forged["experiences"][0]["achievements"][0]["text"] = "Budget de 9 millions chez Google"
        response = self.client.post(self.url(pdf=True), {"choix": json.dumps(forged)})
        text, _ = text_of(response.content)
        self.assertNotIn("Google", text)
        self.assertNotIn("millions", text)
        self.assertIn("Budget de 300 000 €", text)

    def test_a_broken_choice_is_refused(self):
        response = self.client.post(self.url(pdf=True), {"choix": "{pas du json"})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "plus valable", status_code=400)


class LetterPageTests(OfferPageTestCase):
    def setUp(self):
        super().setUp()
        CareerProfile.objects.filter(user=self.user).update(data={**SAMPLE, "experiences": [
            {**SAMPLE["experiences"][0], "achievements": ["Gestion de 40 techniciens sur 12 dates"]}]})

    def url(self, offer=None, pdf=False):
        return f"/mes-offres/{(offer or self.offer_).pk}/lettre/{'pdf/' if pdf else ''}"

    def test_the_texts_editable_and_copyable(self):
        fake.set_response(letter.TASK, LETTER)
        response = self.client.post(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        page = response.content.decode()
        for shown in ("encadré 40 techniciens", "Pourquoi nous ?", "Pourquoi ce poste ?", "Télécharger le PDF",
                      'data-copy="lettre-texte"', 'data-copy="pourquoi-nous"', 'data-copy="pourquoi-poste"',
                      'name="lettre"', 'name="objet"'):
            self.assertIn(shown, page)
        assert_french_copy(self, page)
        assert_unique_ids(self, page)

    def test_only_a_yes_and_a_post(self):
        refused = self.judged(verdict=NO, title="Autre")
        self.assertEqual(self.client.post(self.url(refused)).status_code, 404)
        self.assertEqual(self.client.post(self.url(refused, pdf=True),
                                          {"objet": "a", "lettre": "b"}).status_code, 404)
        self.assertEqual(self.client.get(self.url()).status_code, 405)
        self.assertEqual(fake.calls, [])

    def test_a_refused_letter_says_so(self):
        fake.set_response(letter.TASK, {**LETTER, "lettre": "J’ai dirigé l’Opéra de Paris."})
        with self.assertLogs("career.letter", "WARNING"):
            response = self.client.post(self.url())
        self.assertContains(response, "ne passe pas mes contrôles")
        self.assertContains(response, "Réessayer")

    def test_the_pdf_holds_the_text_the_person_left(self):
        body = "Madame, Monsieur,\n\nMa phrase à moi, joignable au 06 00 00 00 00.\n\nBien cordialement"
        response = self.client.post(self.url(pdf=True), {"objet": "Ma candidature", "lettre": body})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("no-store", response["Cache-Control"])
        text, _ = text_of(response.content)
        for part in ("Objet : Ma candidature", "Ma phrase à moi", "06 00 00 00 00", "Nora Testard"):
            self.assertIn(part, text)
        self.assertEqual(fake.calls, [])

    def test_a_pdf_too_long_or_empty_is_refused(self):
        for posted in ({"objet": "a", "lettre": "x" * (letter.PDF_LETTER_MAX + 1)}, {"objet": "a", "lettre": "  "}):
            response = self.client.post(self.url(pdf=True), posted)
            self.assertEqual(response.status_code, 400)


class MissionPageTests(OfferPageTestCase):
    def setUp(self):
        super().setUp()
        self.mission = self.judged(title="Régie de saison", employer="Théâtre des Essais", contract="Freelance",
                                   location="Villeurbanne", summary="Une régie pour la saison.", offer_type="mission", mission_duration="6 mois", intermediary="direct")

    def test_the_yes_tab_offers_a_proposal_for_a_mission(self):
        page = self.client.get("/mes-offres/?avis=yes").content.decode()
        self.assertIn("Proposition pour cette mission", page)
        self.assertEqual(page.count("Lettre pour cette offre"), 1)  # the job only

    def test_the_proposal_page_speaks_of_a_mission(self):
        from career.test_letter import MISSION
        fake.set_response(letter.TASK, MISSION)
        response = self.client.post(f"/mes-offres/{self.mission.pk}/lettre/")
        page = response.content.decode()
        for shown in ("Proposition pour cette mission", "Pourquoi cette mission ?", "votre TJM"):
            self.assertIn(shown, page)
        for absent in ("Lettre pour cette offre", "Pourquoi ce poste ?", "candidature", "prétentions"):
            self.assertNotIn(absent, page)
        assert_french_copy(self, page)
        assert_unique_ids(self, page)

    def test_the_proposal_pdf_is_named_for_it(self):
        response = self.client.post(f"/mes-offres/{self.mission.pk}/lettre/pdf/",
                                    {"objet": "Régie de saison", "lettre": "Madame, Monsieur,\n\nBien cordialement"})
        self.assertRegex(response["Content-Disposition"], r'filename="proposition-')


class HistoryButtonsTests(OfferPageTestCase):
    def test_the_yes_tab_offers_the_cv_and_the_letter(self):
        page = self.client.get("/mes-offres/?avis=yes").content.decode()
        self.assertIn(f'action="/mes-offres/{self.offer_.pk}/cv/"', page)
        self.assertIn(f'action="/mes-offres/{self.offer_.pk}/lettre/"', page)
        assert_unique_ids(self, page)
