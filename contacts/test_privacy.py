"""The privacy page tells about « Trouver qui recrute » (plan 2026-11-28, 4.2): the people found, where they come from,
the legal basis, how long they stay, and how those people object."""
from django.test import TestCase, override_settings

from config.testing import PLAIN_STATIC, assert_french_copy
from contacts import caps
from jobs.models import OFFER_DAYS


@override_settings(STORAGES=PLAIN_STATIC, LEGAL_EMAIL="contact@example.fr")
class PrivacyTests(TestCase):
    def setUp(self):
        self.html = self.client.get("/confidentialite/").content.decode()

    def section(self):
        start = self.html.index('id="qui-recrute"')
        return self.html[start:self.html.index("<h2", start)]

    def test_the_section_on_the_people_found(self):
        section = self.section()
        for words in ("Trouver qui recrute", "nom", "poste", "profil LinkedIn", "adresse mail", "treg",
                      "crawl4ai", "anymailfinder", "Hunter", "intérêt légitime", f"{OFFER_DAYS} jours",
                      "jamais montrées à un autre compte", 'href="mailto:contact@example.fr"', "opposer"):
            with self.subTest(words=words):
                self.assertIn(words, section)
        assert_french_copy(self, self.html)

    def test_the_treg_key_is_listed_with_what_is_kept(self):
        self.assertIn("Clé treg", self.html)
        self.assertIn(f"{caps.SEARCHES_PER_DAY} recherches", self.html)


@override_settings(STORAGES=PLAIN_STATIC)
class MyDataTests(TestCase):
    def test_the_people_found_are_counted_never_listed(self):
        from accounts.testing import make_finished_profile
        from contacts.models import Contact
        from jobs.testing import make_offer, make_source
        from matching.models import Application

        user = make_finished_profile("nora@example.fr").user
        self.client.force_login(user)
        self.assertIn("Aucune personne trouvée", self.client.get("/mes-donnees/").content.decode())
        application = Application.objects.create(user=user, offer=make_offer(make_source()))
        for name in ("Camille Martin", "Hugo Bernard"):
            Contact.objects.create(application=application, name=name, reason="hr", source="crawl4ai",
                                   domain="acme.fr")
        html = self.client.get("/mes-donnees/").content.decode()
        self.assertIn("2 personnes trouvées", html)
        self.assertNotIn("Camille", html)
        assert_french_copy(self, html)
