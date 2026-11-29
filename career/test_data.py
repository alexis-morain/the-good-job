"""The parcours in « Mes données », on /confidentialite/ and on account deletion (plans/2026-11-29-cv-sur-mesure.md,
4.2). All fictitious."""
from django.test import TestCase, override_settings

from accounts import deletion
from accounts.testing import make_finished_profile
from career.models import CareerProfile
from career.test_profile import SAMPLE
from config.testing import PLAIN_STATIC, assert_french_copy


@override_settings(STORAGES=PLAIN_STATIC)
class MyDataTests(TestCase):
    def setUp(self):
        self.user = make_finished_profile().user
        self.client.force_login(self.user)

    def test_without_parcours_a_link_to_start_one(self):
        page = self.client.get("/mes-donnees/").content.decode()
        self.assertIn("Mon parcours", page)
        self.assertIn('href="/mon-parcours/"', page)
        self.assertIn("Aucun parcours", page)

    def test_with_parcours_its_counts_and_its_consent(self):
        CareerProfile.objects.create(user=self.user, data=SAMPLE)
        page = self.client.get("/mes-donnees/").content.decode()
        self.assertIn("2 expériences", page)
        self.assertIn("Consentement donné le", page)
        self.assertIn('href="/mon-parcours/telecharger/"', page)
        self.assertNotIn("Budget de 300 000", page)  # counted, never listed
        assert_french_copy(self, page)


@override_settings(STORAGES=PLAIN_STATIC)
class PrivacyTests(TestCase):
    def test_the_section_on_the_parcours(self):
        html = self.client.get("/confidentialite/").content.decode()
        start = html.index('id="parcours"')
        section = html[start:html.index("<h2", start)]
        for words in ("Mon parcours", "consentement", "CV pour cette offre", "Lettre pour cette offre",
                      "jamais gardés", "texte complet", "Supprimer mon parcours", "Télécharger mon parcours"):
            with self.subTest(words=words):
                self.assertIn(words, section)
        self.assertIn("son parcours", html)  # listed among what deletion erases
        assert_french_copy(self, html)


class DeletionTests(TestCase):
    def test_the_parcours_goes_with_the_account(self):
        user = make_finished_profile().user
        CareerProfile.objects.create(user=user, data=SAMPLE)
        with self.captureOnCommitCallbacks(execute=False):
            deletion.delete_account(user)
        self.assertFalse(CareerProfile.objects.exists())
