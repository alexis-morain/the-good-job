"""« Préparer un message » for one person found (plan 2026-11-28, 4.3): Claude reads their first name and job title,
never their mail nor their LinkedIn, and the mailto link carries the mail found. Fake engines, fictitious people."""
from cryptography.fernet import Fernet
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.testing import make_finished_profile
from config.testing import PLAIN_STATIC
from contacts.models import Contact
from jobs.testing import OfferMaker, make_source
from llm import fake
from matching import message
from matching.models import Application, Feedback, Score

GOOD = {"objet": "Candidature : chargée de marketing",
        "mail": "Bonjour Camille,\n\nVotre atelier cherche une chargée de marketing.\n\nBien cordialement",
        "linkedin": "Bonjour Camille, votre offre de chargée de marketing m’intéresse. Pouvons-nous en parler ?"}


@override_settings(STORAGES=PLAIN_STATIC, CLAUDE_ENGINE="fake", OPENROUTER_KEYS_FERNET=[Fernet.generate_key().decode()])
class ContactMessageTests(OfferMaker, TestCase):
    def setUp(self):
        fake.reset()
        self.addCleanup(fake.reset)
        fake.set_response(message.TASK, GOOD)
        self.now = timezone.now()
        self.source = make_source(name="Source fictive")
        self.user = make_finished_profile("nora@example.fr").user
        self.client.force_login(self.user)
        self.offer_ = self.offer(title="Chargée de marketing", employer="Atelier Lumière")
        Score.objects.create(user=self.user, offer=self.offer_, score=7, category=Score.Category.TO_REVIEW)
        Feedback.objects.create(user=self.user, offer=self.offer_, verdict=Feedback.Verdict.YES)
        application = Application.objects.create(user=self.user, offer=self.offer_)
        self.contact = Contact.objects.create(
            application=application, name="Camille Martin", job_title="Chargée de recrutement", reason="hr",
            source="crawl4ai", domain="atelier-lumiere.fr", email="camille.martin@atelier-lumiere.fr",
            mail_state=Contact.Mail.FOUND, linkedin_url="https://www.linkedin.com/in/camille-martin-fictif/")

    def post(self, person):
        return self.client.post(f"/mes-offres/{self.offer_.pk}/message/", {"personne": person})

    def test_claude_reads_the_first_name_and_the_job_title_only(self):
        response = self.post(self.contact.pk)
        self.assertEqual(response.status_code, 200)
        content = fake.calls[0].user_content
        self.assertIn("<recipient>", content)
        self.assertIn("Camille", content)
        self.assertIn("Chargée de recrutement", content)
        for secret in ("Martin", "camille.martin@", "linkedin"):
            self.assertNotIn(secret, content)
        self.assertIn("recipient", fake.calls[0].system)
        html = response.content.decode()
        self.assertIn('href="mailto:camille.martin@atelier-lumiere.fr?subject=', html)
        self.assertIn("Pour Camille Martin", html)

    def test_without_a_person_or_with_someone_else_s_the_message_is_for_no_one(self):
        other = make_finished_profile("paul@example.fr").user
        offer = self.offer(title="Autre")
        theirs = Contact.objects.create(application=Application.objects.create(user=other, offer=offer),
                                        name="Paul Petit", reason="hr", source="crawl4ai", domain="autre.fr")
        for person in ("", "abc", str(theirs.pk)):
            with self.subTest(person=person):
                fake.calls.clear()
                html = self.post(person).content.decode()
                self.assertNotIn("<recipient>", fake.calls[0].user_content)
                self.assertNotIn("Paul", fake.calls[0].user_content)
                self.assertIn('href="mailto:?subject=', html)

    def test_the_button_on_each_person(self):
        html = self.client.get("/mes-offres/?avis=yes").content.decode()
        self.assertIn(f'name="personne" value="{self.contact.pk}"', html)
        self.assertIn("Préparer un message pour Camille", html)

    def test_the_mailto_helper(self):
        texts = {"objet": "a", "mail": "b"}
        self.assertEqual(message.mailto(texts), "mailto:?subject=a&body=b")
        self.assertEqual(message.mailto(texts, "c@acme.fr"), "mailto:c@acme.fr?subject=a&body=b")
        self.assertEqual(message.mailto(texts, "c@acme.fr?cc=x@evil.example"), "mailto:?subject=a&body=b")
