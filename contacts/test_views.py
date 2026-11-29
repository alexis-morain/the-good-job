"""« Trouver qui recrute » and « Voir son mail » on the « Oui » tab of « Mes offres » (plan 2026-11-28, 4.3).
treg is the fake engine, the thread a direct call; people and offers are fictitious."""
import json
from unittest import mock

from cryptography.fernet import Fernet
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.testing import make_finished_profile
from config.testing import PLAIN_STATIC, assert_french_copy, assert_unique_ids
from contacts import caps
from contacts.models import Contact, ContactSearch
from jobs.testing import OfferMaker, make_source
from matching.models import Application, Feedback, Score
from treg import client, fake, keys

KEY = "treg_CANARY0123456789abcdefABCDEF"  # fictive
YES, NO = Feedback.Verdict.YES, Feedback.Verdict.NO


def inline(target, *args):
    target(*args)


@override_settings(STORAGES=PLAIN_STATIC, CLAUDE_ENGINE="fake", OPENROUTER_KEYS_FERNET=[Fernet.generate_key().decode()])
class ViewCase(OfferMaker, TestCase):
    def setUp(self):
        fake.reset()
        self.addCleanup(fake.reset)
        self.now = timezone.now()
        self.source = make_source(name="Source fictive")
        self.user = make_finished_profile("nora@example.fr").user
        self.client.force_login(self.user)
        keys.store(self.user.pk, KEY)
        spawn = mock.patch("contacts.tasks.spawn", side_effect=inline)
        spawn.start()
        self.addCleanup(spawn.stop)
        self.offer_ = self.judged()

    def judged(self, verdict=YES, user=None, **fields):
        fields = {"title": "Chargée de marketing", "employer": "Atelier Lumière", "rome_code": "M1705",
                  "url": "https://www.hellowork.com/fr-fr/emplois/1.html", **fields}
        offer = self.offer(**fields)
        user = user or self.user
        Score.objects.create(user=user, offer=offer, score=7, category=Score.Category.TO_REVIEW)
        Feedback.objects.create(user=user, offer=offer, verdict=verdict)
        return offer

    def page(self, tab="yes"):
        response = self.client.get(f"/mes-offres/?avis={tab}")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def find(self, offer=None, **options):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(f"/mes-offres/{(offer or self.offer_).pk}/qui-recrute/", **options)

    def mail(self, contact, **options):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(f"/mes-offres/{contact.application.offer_id}/qui-recrute/{contact.pk}/mail/",
                                    **options)


class ButtonTests(ViewCase):
    def test_the_button_sits_on_the_yes_tab_next_to_the_message(self):
        html = self.page()
        self.assertIn("Trouver qui recrute", html)
        self.assertIn("Préparer un message", html)
        self.assertIn(f'action="/mes-offres/{self.offer_.pk}/qui-recrute/"', html)
        self.assertIn("0,01", html)  # the cost of one search
        assert_french_copy(self, html)
        assert_unique_ids(self, html)
        self.judged(NO, title="Autre offre")
        self.assertNotIn("Trouver qui recrute", self.page("no"))

    def test_without_a_key_the_link_to_connect_treg(self):
        keys.disconnect(self.user)
        html = self.page()
        self.assertIn("Brancher treg pour trouver qui recrute", html)
        self.assertIn('href="/treg/?retour=offres"', html)
        self.assertNotIn(f'action="/mes-offres/{self.offer_.pk}/qui-recrute/"', html)

    def test_a_refused_key_also_sends_to_the_treg_page(self):
        keys.refuse(keys.read(self.user.pk), client.CREDIT)
        self.assertIn("Brancher treg pour trouver qui recrute", self.page())

    def test_an_offer_without_an_employer(self):
        self.offer_.employer = ""
        self.offer_.save()
        html = self.page()
        self.assertIn("L’employeur n’est pas nommé", html)
        self.assertNotIn("Trouver qui recrute", html)


class SearchTests(ViewCase):
    def test_the_search_runs_and_the_people_are_shown(self):
        response = self.find()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response["Location"], f"/mes-offres/?avis=yes#offre-{self.offer_.pk}")
        self.assertEqual(Application.objects.get().status, Application.Status.TO_APPLY)
        html = self.page()
        self.assertIn("Camille Martin", html)
        self.assertIn("Responsable des ressources humaines", html)
        self.assertIn('href="https://www.linkedin.com/in/camille-martin-fictif/"', html)
        self.assertIn("Recrutement ou ressources humaines", html)
        self.assertIn("Voir son mail", html)
        self.assertIn("0,03", html)
        assert_french_copy(self, html)
        assert_unique_ids(self, html)

    def test_the_status_of_an_application_is_kept(self):
        Application.objects.create(user=self.user, offer=self.offer_, status=Application.Status.INTERVIEW, note="x")
        self.find()
        self.assertEqual(Application.objects.get().status, Application.Status.INTERVIEW)

    def test_a_running_search_says_so_and_offers_to_reload(self):
        with mock.patch("contacts.tasks.spawn"):
            self.find()
        html = self.page()
        self.assertIn("Recherche en cours", html)
        self.assertIn("data-contacts-poll", html)
        self.assertNotIn(f'action="/mes-offres/{self.offer_.pk}/qui-recrute/"', html)
        # A second click while it runs starts nothing and counts nothing.
        with mock.patch("contacts.tasks.spawn"):
            self.find()
        self.assertEqual(ContactSearch.objects.count(), 1)
        self.assertEqual(caps.left(self.user)[caps.SEARCH], caps.SEARCHES_PER_DAY - 1)

    def test_the_state_for_the_script(self):
        with mock.patch("contacts.tasks.spawn"):
            self.find()
        url = f"/mes-offres/{self.offer_.pk}/qui-recrute/etat/"
        response = self.client.get(url, HTTP_ACCEPT="application/json")
        self.assertEqual(json.loads(response.content), {"running": True})
        self.assertIn("no-store", response["Cache-Control"])
        ContactSearch.objects.update(state=ContactSearch.State.DONE)
        self.assertEqual(json.loads(self.client.get(url).content), {"running": False})

    def test_outcomes_are_told_plainly(self):
        for employer, expected in (("Inconnu SA", "Nous n’avons pas trouvé le site de cet employeur"),
                                   ("Personne Fictive", "Personne de pertinent")):
            with self.subTest(employer=employer):
                offer = self.judged(employer=employer, title=employer)
                fake.FAKE_DECISION["personne-fictive.fr"] = {"email_status": "not_found"}
                self.find(offer)
                self.assertIn(expected, self.page())

    def test_a_refusal_of_treg_is_told_without_its_words(self):
        keys.store(self.user.pk, "enpanne-0123456789abcdef")
        self.find()
        html = self.page()
        self.assertIn("treg n’a pas répondu", html)
        keys.store(self.user.pk, "refusee-0123456789abcdef")
        self.find()
        self.assertIn("Brancher treg pour trouver qui recrute", self.page())

    def test_the_daily_cap(self):
        for _ in range(caps.SEARCHES_PER_DAY):
            caps.take(self.user, caps.SEARCH)
        self.assertIn("Vous avez fait vos 20 recherches du jour", self.page())
        self.assertEqual(self.find().status_code, 429)
        self.assertFalse(ContactSearch.objects.exists())

    def test_refusals(self):
        other = make_finished_profile("paul@example.fr").user
        theirs = self.judged(user=other, title="Leur offre")
        no = self.judged(NO, title="Non")
        unnamed = self.judged(employer="", title="Sans employeur")
        for offer in (theirs, no, unnamed):
            with self.subTest(offer=offer.title):
                self.assertEqual(self.find(offer).status_code, 404)
        self.assertEqual(self.client.get(f"/mes-offres/{self.offer_.pk}/qui-recrute/").status_code, 405)
        keys.disconnect(self.user)
        response = self.find()
        self.assertEqual((response.status_code, response["Location"]), (303, "/treg/?retour=offres"))
        self.assertFalse(ContactSearch.objects.exists())

    def test_signed_out(self):
        self.client.logout()
        self.assertEqual(self.find().status_code, 302)
        self.assertEqual(self.client.get(f"/mes-offres/{self.offer_.pk}/qui-recrute/etat/",
                                         HTTP_ACCEPT="application/json").status_code, 401)


class MailTests(ViewCase):
    def contact(self):
        self.find()
        return Contact.objects.get(name="Camille Martin")

    def test_the_mail_on_a_second_click(self):
        contact = self.contact()
        response = self.mail(contact)
        self.assertEqual(response.status_code, 303)
        html = self.page()
        self.assertIn('href="mailto:camille.martin@atelier-lumiere.fr"', html)
        self.assertEqual(caps.left(self.user)[caps.MAIL], caps.MAILS_PER_DAY - 1)

    def test_a_missing_mail(self):
        contact = self.contact()
        fake.FAKE_EMAILS["Camille Martin"] = {"output": {"email": None}}
        self.mail(contact)
        self.assertIn("Mail introuvable", self.page())

    def test_the_contact_of_another_account_or_a_found_mail(self):
        contact = self.contact()
        self.client.force_login(make_finished_profile("paul@example.fr").user)
        self.assertEqual(self.mail(contact).status_code, 404)
        self.client.force_login(self.user)
        Contact.objects.filter(pk=contact.pk).update(email="c@atelier-lumiere.fr", mail_state=Contact.Mail.FOUND)
        self.assertEqual(self.mail(contact).status_code, 404)

    def test_the_people_of_one_account_never_show_to_another(self):
        self.contact()
        other = make_finished_profile("paul@example.fr").user
        Score.objects.create(user=other, offer=self.offer_, score=7, category=Score.Category.TO_REVIEW)
        Feedback.objects.create(user=other, offer=self.offer_, verdict=YES)
        self.client.force_login(other)
        self.assertNotIn("Camille Martin", self.page())

    def test_the_cap_of_mails(self):
        contact = self.contact()
        for _ in range(caps.MAILS_PER_DAY):
            caps.take(self.user, caps.MAIL)
        self.assertEqual(self.mail(contact).status_code, 429)
