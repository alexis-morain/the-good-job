"""The chain of « Trouver qui recrute » (contacts/chain.py, contacts/tasks.py), its storage and its caps (plan
2026-11-28, 4.2 and section 8). treg is the fake engine (treg/fake.py); the people are fictitious. The background
thread is replaced by a direct call, run when the transaction commits."""
from datetime import timedelta
from unittest import mock

from cryptography.fernet import Fernet
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts import deletion
from accounts.models import User
from contacts import caps, chain, tasks, validate
from contacts.models import Contact, ContactSearch, DailyUsage
from jobs.models import OFFER_DAYS, JobOffer
from jobs.testing import OfferMaker, make_source
from matching.models import Application
from treg import client, fake, keys

KEY = "treg_CANARY0123456789abcdefABCDEF"  # fictive
FERNET = Fernet.generate_key().decode()


def row(name, title, linkedin="", country="FR", department=""):
    return {"name": name, "title": title, "linkedin": linkedin, "location": {"country_code": country},
            "insight": {"department": department}}


def inline(target, *args):
    target(*args)


@override_settings(OPENROUTER_KEYS_FERNET=[FERNET])
class ChainCase(OfferMaker, TestCase):
    def setUp(self):
        fake.reset()
        self.addCleanup(fake.reset)
        self.now = timezone.now()
        self.source = make_source(name="Source fictive")
        self.user = User.objects.create_user("nora@example.fr")
        keys.store(self.user.pk, KEY)
        spawn = mock.patch("contacts.tasks.spawn", side_effect=inline)
        spawn.start()
        self.addCleanup(spawn.stop)

    def application(self, **fields):
        fields = {"title": "Chargée de marketing", "employer": "Atelier Lumière", "rome_code": "M1705",
                  "url": "https://www.hellowork.com/fr-fr/emplois/1.html", **fields}
        return Application.objects.create(user=self.user, offer=self.offer(**fields))

    def search(self, application, kind=ContactSearch.Kind.PEOPLE, contact=None):
        with self.captureOnCommitCallbacks(execute=True):
            found = tasks.begin(self.user, application, kind, contact)
        found.refresh_from_db()
        return found

    def endpoints(self):
        return [call[0] for call in fake.CALLS]


class DomainStepTests(ChainCase):
    def test_the_apply_page_of_the_employer_is_used_and_hunter_is_not_called(self):
        application = self.application(apply_url="https://recrutement.groupegca.com/offre/1", employer="Groupe GCA")
        self.assertEqual(chain.find_domain(self.user, application.offer).domain, "groupegca.com")
        self.assertNotIn(client.DOMAINS, self.endpoints())

    def test_otherwise_hunter_on_the_employer_name(self):
        fake.FAKE_DOMAINS["Soprema"] = [{"domain": "soprema.com", "company_name": "SOPREMA", "email_count": 900},
                                        {"domain": "soprema.fr", "company_name": "Soprema", "email_count": 40}]
        application = self.application(employer="Soprema")
        self.assertEqual(chain.find_domain(self.user, application.offer).domain, "soprema.fr")
        (call,) = fake.CALLS
        self.assertEqual((call[0], call[1]["company"]), (client.DOMAINS, "Soprema"))

    def test_the_slug_of_an_ats_page_names_the_employer_when_the_offer_does_not(self):
        fake.FAKE_DOMAINS["payplug"] = [{"domain": "payplug.com", "company_name": "Payplug", "email_count": 151}]
        application = self.application(employer="", apply_url="https://payplug.teamtailor.com/jobs/1")
        self.assertEqual(chain.find_domain(self.user, application.offer).domain, "payplug.com")
        (call,) = fake.CALLS
        self.assertEqual(call[1]["company"], "payplug")

    def test_no_domain_ends_the_search_without_a_paid_call(self):
        result = self.search(self.application(employer="Inconnu SA"))
        self.assertEqual((result.state, result.outcome), (ContactSearch.State.DONE, ContactSearch.Outcome.NO_DOMAIN))
        self.assertEqual(self.endpoints(), [client.DOMAINS])


class PeopleStepTests(ChainCase):
    def test_department_and_hr_first_then_the_domain_alone(self):
        fake.FAKE_PEOPLE["atelier-lumiere.fr"] = {"filtered": [], "open": [
            row("Camille Martin", "Chargée de recrutement", "camille-martin-fictif"),
            row("Paul Petit", "Technicien de maintenance")]}
        result = self.search(self.application())
        people_calls = [call for call in fake.CALLS if call[0] == client.PEOPLE]
        first, second = (call[2] for call in people_calls)
        self.assertEqual(first["where"]["company"], {"domain": "atelier-lumiere.fr"})
        self.assertEqual(first["where"]["person"]["department"], ["marketing", "hr"])
        self.assertEqual(first["where"]["person"]["country"], "fr")
        self.assertEqual(first["limit"], 5)
        self.assertEqual(second["where"], {"company": {"domain": "atelier-lumiere.fr"}})
        self.assertEqual((result.state, result.outcome), (ContactSearch.State.DONE, ContactSearch.Outcome.FOUND))
        (contact,) = result.application.contacts.all()  # the technician has no signal: not kept
        self.assertEqual((contact.name, contact.job_title, contact.reason, contact.source),
                         ("Camille Martin", "Chargée de recrutement", "hr", "crawl4ai"))
        self.assertEqual(contact.linkedin_url, "https://www.linkedin.com/in/camille-martin-fictif/")
        self.assertEqual(contact.domain, "atelier-lumiere.fr")
        self.assertEqual(result.cost_micro, 2 * fake.PERSON_COST)

    def test_a_small_structure_also_asks_for_its_head(self):
        self.search(self.application())  # the fake hunter row has 12 addresses
        body = next(call[2] for call in fake.CALLS if call[0] == client.PEOPLE)
        self.assertEqual(body["where"]["person"]["seniority"], ["manager", "director", "owner_founder", "c_level"])

    def test_a_large_one_does_not(self):
        fake.FAKE_DOMAINS["Accor"] = [{"domain": "accor.com", "company_name": "Accor", "email_count": 5000}]
        self.search(self.application(employer="Accor"))
        body = next(call[2] for call in fake.CALLS if call[0] == client.PEOPLE)
        self.assertEqual(body["where"]["person"]["seniority"], ["manager", "director"])

    def test_people_are_ranked_and_five_at_most(self):
        fake.FAKE_PEOPLE["atelier-lumiere.fr"] = {"open": [], "filtered": [
            row("Zoé Président", "Présidente")] + [row(f"Léa Num{n}", "Responsable marketing") for n in "ABCDEF"]}
        result = self.search(self.application())
        reasons = list(result.application.contacts.values_list("reason", flat=True))
        self.assertEqual(reasons, ["trade"] * 5)
        self.assertEqual(list(result.application.contacts.values_list("rank", flat=True)), [0, 1, 2, 3, 4])

    def payplug(self):
        fake.FAKE_DOMAINS["PAYPLUG"] = [{"domain": "payplug.com", "company_name": "Payplug", "email_count": 151},
                                        {"domain": "payplug.fr", "company_name": "PayPlug", "email_count": 2},
                                        {"domain": "payplug.eu", "company_name": "Payplug", "email_count": 0}]
        for domain in ("payplug.com", "payplug.fr", "payplug.eu"):
            fake.FAKE_PEOPLE[domain] = {"filtered": [], "open": []}
        return self.application(employer="PAYPLUG", rome_code="E1124", title="Content Manager")

    def test_nobody_on_the_first_domain_tries_the_next_one_before_any_paid_fallback(self):
        application = self.payplug()
        fake.FAKE_PEOPLE["payplug.fr"] = {"filtered": [row("Léa Num", "Responsable marketing")], "open": []}
        result = self.search(application)
        (contact,) = result.application.contacts.all()
        self.assertEqual((contact.name, contact.domain), ("Léa Num", "payplug.fr"))
        self.assertNotIn(client.DECISION_MAKERS, self.endpoints())
        self.assertEqual(result.trace, {"domains": ["payplug.com", "payplug.fr", "payplug.eu"], "people": [
            {"domain": "payplug.com", "rows": 0, "kept": 0}, {"domain": "payplug.fr", "rows": 1, "kept": 1}]})

    def test_rows_on_the_first_domain_that_are_not_kept_stop_the_domains_there(self):
        # The next domain is tried only when the first gave no row at all: an empty answer is free, rows are paid.
        application = self.payplug()
        fake.FAKE_PEOPLE["payplug.com"] = {"filtered": [], "open": [row("Paul Petit", "Développeur")]}
        fake.FAKE_PEOPLE["payplug.fr"] = {"filtered": [row("Léa Num", "Responsable marketing")], "open": []}
        result = self.search(application)
        people_domains = {call[2]["where"]["company"]["domain"] for call in fake.CALLS if call[0] == client.PEOPLE}
        self.assertEqual(people_domains, {"payplug.com"})
        self.assertEqual(result.application.contacts.get().source, "anymailfinder")

    def test_two_domains_at_most_then_the_fallback_on_the_first(self):
        result = self.search(self.payplug())
        people_domains = [call[2]["where"]["company"]["domain"] for call in fake.CALLS if call[0] == client.PEOPLE]
        self.assertEqual(people_domains, ["payplug.com"] * 2 + ["payplug.fr"] * 2)
        body = next(call[2] for call in fake.CALLS if call[0] == client.DECISION_MAKERS)
        self.assertEqual(body["domain"], "payplug.com")
        self.assertEqual(result.trace["decision_makers"], "found")
        self.assertEqual(result.application.contacts.get().domain, "payplug.com")

    def test_a_new_search_replaces_the_contacts_found_before(self):
        application = self.application()
        self.search(application)
        first = set(application.contacts.values_list("pk", flat=True))
        self.search(application)
        self.assertFalse(first & set(application.contacts.values_list("pk", flat=True)))
        self.assertEqual(application.contacts.count(), 2)


class DecisionMakersTests(ChainCase):
    def test_without_anyone_relevant_anymailfinder_is_asked_for_hr_then_the_trade(self):
        fake.FAKE_PEOPLE["atelier-lumiere.fr"] = {"filtered": [], "open": [row("Paul Petit", "Chirurgien")]}
        result = self.search(self.application())
        body = next(call[2] for call in fake.CALLS if call[0] == client.DECISION_MAKERS)
        self.assertEqual(body, {"domain": "atelier-lumiere.fr", "decision_maker_category": ["hr", "marketing", "ceo"]})
        (contact,) = result.application.contacts.all()
        self.assertEqual((contact.name, contact.email, contact.mail_state, contact.source, contact.reason),
                         ("Alice Durand", "alice.durand@atelier-lumiere.fr", Contact.Mail.FOUND, "anymailfinder", "hr"))
        self.assertEqual(result.cost_micro, fake.PERSON_COST + 40_000)

    def test_a_large_employer_does_not_ask_for_its_head(self):
        fake.FAKE_DOMAINS["Accor"] = [{"domain": "accor.com", "company_name": "Accor", "email_count": 5000}]
        fake.FAKE_PEOPLE["accor.com"] = {"filtered": [], "open": []}
        self.search(self.application(employer="Accor", rome_code="M1503"))
        body = next(call[2] for call in fake.CALLS if call[0] == client.DECISION_MAKERS)
        self.assertEqual(body["decision_maker_category"], ["hr"])

    def ellouz(self, mail):
        fake.FAKE_DOMAINS["Alain Ellouz Paris"] = [
            {"domain": "alain-ellouz-paris.fr", "company_name": "Alain Ellouz Paris", "email_count": 0}]
        fake.FAKE_PEOPLE["alain-ellouz-paris.fr"] = {"filtered": [], "open": []}
        fake.FAKE_DECISION["alain-ellouz-paris.fr"] = {
            "email_status": "valid", "valid_email": mail, "email": mail, "person_full_name": "Alain Ellouz",
            "person_job_title": "Fondateur", "decision_maker_category": "ceo"}
        return self.search(self.application(employer="Alain Ellouz Paris"))

    def test_a_mail_on_another_domain_of_the_employer_is_kept(self):
        result = self.ellouz("aellouz@atelieralainellouz.com")
        (contact,) = result.application.contacts.all()
        self.assertEqual((contact.name, contact.email, contact.mail_state, contact.reason, contact.domain),
                         ("Alain Ellouz", "aellouz@atelieralainellouz.com", Contact.Mail.FOUND, "head",
                          "alain-ellouz-paris.fr"))
        self.assertEqual(result.trace["decision_makers"], "found")

    def test_a_mail_elsewhere_drops_the_mail_but_keeps_the_person(self):
        result = self.ellouz("alain@gmail.com")
        (contact,) = result.application.contacts.all()
        self.assertEqual((contact.name, contact.email, contact.mail_state), ("Alain Ellouz", "", Contact.Mail.UNKNOWN))
        self.assertEqual(result.outcome, ContactSearch.Outcome.FOUND)
        self.assertEqual(result.trace["decision_makers"], "off_domain")

    def test_nothing_found_anywhere(self):
        fake.FAKE_PEOPLE["atelier-lumiere.fr"] = {"filtered": [], "open": []}
        fake.FAKE_DECISION["atelier-lumiere.fr"] = {"email_status": "not_found"}
        result = self.search(self.application())
        self.assertEqual((result.state, result.outcome), (ContactSearch.State.DONE, ContactSearch.Outcome.NONE))
        self.assertFalse(Contact.objects.exists())

    def test_an_answer_without_a_valid_mail_or_a_name_is_not_kept(self):
        fake.FAKE_PEOPLE["atelier-lumiere.fr"] = {"filtered": [], "open": []}
        for answer in ({"email_status": "risky", "email": "a@atelier-lumiere.fr", "person_full_name": "A B"},
                       {"email_status": "valid", "valid_email": "a@atelier-lumiere.fr", "person_full_name": ""}):
            with self.subTest(answer=answer):
                fake.FAKE_DECISION["atelier-lumiere.fr"] = answer
                self.assertEqual(self.search(self.application()).outcome, ContactSearch.Outcome.NONE)


class MailStepTests(ChainCase):
    def contact(self, **fields):
        application = self.application()
        self.search(application)
        contact = application.contacts.get(name="Camille Martin")
        Contact.objects.filter(pk=contact.pk).update(**fields)
        contact.refresh_from_db()
        return contact

    def test_the_mail_of_one_person_on_a_second_click(self):
        contact = self.contact()
        fake.CALLS.clear()
        result = self.search(contact.application, ContactSearch.Kind.MAIL, contact)
        ((endpoint, _, body, headers),) = fake.CALLS
        self.assertEqual(endpoint, client.EMAIL)
        self.assertEqual(body["domain"], "atelier-lumiere.fr")
        self.assertEqual(body["full_name"], "Camille Martin")
        self.assertEqual(headers, {"X-Treg-Route-Domain-Match": "strict"})
        contact.refresh_from_db()
        self.assertEqual((contact.email, contact.mail_state), ("camille.martin@atelier-lumiere.fr",
                                                              Contact.Mail.FOUND))
        self.assertEqual(result.outcome, ContactSearch.Outcome.FOUND)

    def test_a_miss_or_a_mail_off_the_domain_is_missing(self):
        for answer in ({"output": {"email": None}, "_treg": {}},
                       {"output": {"email": "camille@gmail.com"}, "_treg": {"domain_match": False}},
                       {"output": {"email": "camille@atelier-lumiere.fr"}, "_treg": {"domain_match": False}},
                       {"output": {"email": "pas un mail"}, "_treg": {"domain_match": True}},
                       {"output": "x"}):
            with self.subTest(answer=answer):
                contact = self.contact()
                fake.FAKE_EMAILS["Camille Martin"] = answer
                result = self.search(contact.application, ContactSearch.Kind.MAIL, contact)
                contact.refresh_from_db()
                self.assertEqual((contact.email, contact.mail_state), ("", Contact.Mail.MISSING))
                self.assertEqual(result.outcome, ContactSearch.Outcome.NONE)
                Application.objects.all().delete()


class FailureTests(ChainCase):
    def test_refusals_and_outages_fail_the_search_with_a_code(self):
        for key, code in (("refusee-0123456789abcdef", ContactSearch.Outcome.KEY),
                          ("enpanne-0123456789abcdef", ContactSearch.Outcome.UNAVAILABLE)):
            with self.subTest(code=code):
                keys.store(self.user.pk, key)
                result = self.search(self.application(apply_url="https://acme.fr/1"))
                self.assertEqual((result.state, result.outcome), (ContactSearch.State.FAILED, code))
                self.assertIsNotNone(result.finished_at)

    def test_a_key_disconnected_meanwhile(self):
        keys.disconnect(self.user)
        result = self.search(self.application())
        self.assertEqual((result.state, result.outcome), (ContactSearch.State.FAILED, ContactSearch.Outcome.KEY))

    def test_a_crash_fails_the_search_and_is_logged_by_its_type_only(self):
        with mock.patch("contacts.chain.find_domains", side_effect=RuntimeError("Camille Martin")), \
                self.assertLogs("contacts", "WARNING") as logs:
            result = self.search(self.application())
        self.assertEqual((result.state, result.outcome), (ContactSearch.State.FAILED, ContactSearch.Outcome.CRASH))
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn("Camille", logs.output[0])

    def test_an_application_deleted_during_the_search_makes_nothing_fall(self):
        application = self.application()
        with mock.patch("contacts.chain.find_domains",
                        side_effect=lambda *a: Application.objects.all().delete() and []):
            with self.captureOnCommitCallbacks(execute=True):
                tasks.begin(self.user, application, ContactSearch.Kind.PEOPLE)
        self.assertFalse(ContactSearch.objects.exists())

    def test_a_search_running_for_more_than_three_minutes_is_failed_as_stale(self):
        application = self.application()
        old = ContactSearch.objects.create(user=self.user, application=application, kind=ContactSearch.Kind.PEOPLE)
        ContactSearch.objects.filter(pk=old.pk).update(started_at=self.now - timedelta(minutes=4))
        young = ContactSearch.objects.create(user=self.user, application=self.application(),
                                             kind=ContactSearch.Kind.PEOPLE)
        self.assertEqual(ContactSearch.objects.fail_stale(timezone.now()), 1)
        old.refresh_from_db()
        young.refresh_from_db()
        self.assertEqual((old.state, old.outcome), (ContactSearch.State.FAILED, ContactSearch.Outcome.STALE))
        self.assertEqual(young.state, ContactSearch.State.RUNNING)

    def test_one_running_search_at_a_time_per_application(self):
        application = self.application()
        ContactSearch.objects.create(user=self.user, application=application, kind=ContactSearch.Kind.PEOPLE)
        with self.assertRaises(tasks.AlreadyRunning):
            tasks.begin(self.user, application, ContactSearch.Kind.PEOPLE)


class CapTests(ChainCase):
    def test_twenty_searches_and_ten_mails_a_day(self):
        self.assertEqual((caps.SEARCHES_PER_DAY, caps.MAILS_PER_DAY), (20, 10))
        for _ in range(20):
            self.assertTrue(caps.take(self.user, caps.SEARCH))
        self.assertFalse(caps.take(self.user, caps.SEARCH))
        for _ in range(10):
            self.assertTrue(caps.take(self.user, caps.MAIL))
        self.assertFalse(caps.take(self.user, caps.MAIL))
        self.assertEqual(caps.left(self.user), {caps.SEARCH: 0, caps.MAIL: 0})

    def test_the_count_is_per_account_and_per_day(self):
        other = User.objects.create_user("paul@example.fr")
        for _ in range(20):
            caps.take(self.user, caps.SEARCH)
        self.assertTrue(caps.take(other, caps.SEARCH))
        tomorrow = timezone.localdate() + timedelta(days=1)
        with mock.patch("contacts.caps.timezone.localdate", return_value=tomorrow):
            self.assertTrue(caps.take(self.user, caps.SEARCH))
            self.assertEqual(caps.left(self.user)[caps.SEARCH], 19)

    def test_older_days_are_dropped(self):
        DailyUsage.objects.create(user=self.user, date=timezone.localdate() - timedelta(days=3), searches=4)
        caps.take(self.user, caps.SEARCH)
        self.assertEqual(DailyUsage.objects.count(), 1)

    def test_the_count_outlives_the_application(self):
        application = self.application()
        caps.take(self.user, caps.SEARCH)
        application.delete()
        self.assertEqual(caps.left(self.user)[caps.SEARCH], 19)


class StorageTests(ChainCase):
    def found(self):
        application = self.application()
        self.search(application)
        return application

    def test_contacts_go_with_the_application(self):
        self.found().delete()
        self.assertFalse(Contact.objects.exists())
        self.assertFalse(ContactSearch.objects.exists())

    def test_contacts_go_with_the_account(self):
        self.found()
        deletion.delete_account(self.user)
        self.assertFalse(Contact.objects.exists())
        self.assertFalse(DailyUsage.objects.exists())

    def test_a_followed_offer_survives_the_offer_purge_and_its_contacts_go_on_their_own_clock(self):
        # Since the review of lot A an offer followed in « Mes offres » is never purged: the people found for it still
        # go OFFER_DAYS after the search, as the privacy page promises.
        application = self.found()
        JobOffer.objects.filter(pk=application.offer_id).update(
            collected_at=self.now - timedelta(days=OFFER_DAYS + 1))
        call_command("purge_offres", stdout=mock.MagicMock())
        self.assertTrue(JobOffer.objects.filter(pk=application.offer_id).exists())
        self.assertTrue(Contact.objects.exists())
        Contact.objects.update(found_at=self.now - timedelta(days=OFFER_DAYS + 1))
        call_command("purge_offres", stdout=mock.MagicMock())
        self.assertFalse(Contact.objects.exists())
        self.assertTrue(JobOffer.objects.filter(pk=application.offer_id).exists())

    def test_the_night_purge_drops_contacts_found_more_than_offer_days_ago(self):
        # An offer with a « Oui » is kept for the learning, its application with it: the people found are not.
        application = self.found()
        old = application.contacts.first()
        Contact.objects.filter(pk=old.pk).update(found_at=self.now - timedelta(days=OFFER_DAYS + 1))
        ContactSearch.objects.update(started_at=self.now - timedelta(days=OFFER_DAYS + 1))
        out = mock.MagicMock()
        call_command("purge_offres", stdout=out)
        self.assertFalse(Contact.objects.filter(pk=old.pk).exists())
        self.assertEqual(application.contacts.count(), 1)
        self.assertFalse(ContactSearch.objects.exists())
        self.assertTrue(Application.objects.filter(pk=application.pk).exists())

    def test_the_dry_run_drops_nothing(self):
        application = self.found()
        Contact.objects.update(found_at=self.now - timedelta(days=OFFER_DAYS + 1))
        call_command("purge_offres", "--dry-run", stdout=mock.MagicMock())
        self.assertEqual(application.contacts.count(), 2)

    def test_the_model_validates_what_it_stores(self):
        contact = self.found().contacts.first()
        contact.linkedin_url = "https://evil.example/in/x"
        with self.assertRaises(ValidationError):
            contact.full_clean()
        contact.linkedin_url, contact.email = "", "pas un mail"
        with self.assertRaises(ValidationError):
            contact.full_clean()


class TextValidationTests(TestCase):
    def test_names(self):
        self.assertEqual(validate.name("  Camille   Martin "), "Camille Martin")
        for bad in ("", "x", "[name 1]", "camille@acme.fr", "https://acme.fr", "acme.fr", "06 12 34 56 78",
                    None, 12, "a" * 121, "<b>Camille</b>"):
            with self.subTest(bad=bad):
                self.assertEqual(validate.name(bad), "")

    def test_job_titles_are_cut_and_checked(self):
        self.assertEqual(validate.job_title("Responsable RH"), "Responsable RH")
        self.assertLessEqual(len(validate.job_title("Responsable " * 40)), validate.JOB_TITLE_MAX)
        self.assertEqual(validate.job_title("Voir https://acme.fr"), "")
        self.assertEqual(validate.job_title(None), "")

    def test_linkedin_is_kept_only_as_a_public_profile(self):
        for given, expected in (("camille-martin-fictif", "https://www.linkedin.com/in/camille-martin-fictif/"),
                                ("https://fr.linkedin.com/in/camille-m/", "https://www.linkedin.com/in/camille-m/"),
                                ("http://linkedin.com/in/camille-m?trk=x", "https://www.linkedin.com/in/camille-m/"),
                                ("https://www.linkedin.com/in/camille-m", "https://www.linkedin.com/in/camille-m/"),
                                ("https://www.linkedin.com/company/acme", ""), ("[linkedin]", ""),
                                ("https://evil.example/in/camille", ""), ("javascript:alert(1)", ""),
                                ("https://www.linkedin.com.evil.example/in/x", ""), ("ab", ""), (None, ""),
                                ("https://www.linkedin.com/in/" + "a" * 120, "")):
            with self.subTest(given=given):
                self.assertEqual(validate.linkedin(given), expected)

    def test_mails(self):
        self.assertEqual(validate.email(" Camille.Martin@Acme.FR ", "acme.fr"), "camille.martin@acme.fr")
        self.assertEqual(validate.email("c@rh.acme.fr", "acme.fr"), "c@rh.acme.fr")
        for bad, domain in (("c@notacme.fr", "acme.fr"), ("c@acme.fr.evil.example", "acme.fr"), ("pas un mail", "acme.fr"),
                            ("[email]", "acme.fr"), (None, "acme.fr"), ("c@acme.fr", ""),
                            ('"a@evil.fr"@acme.fr', "acme.fr"), ('"camille martin"@acme.fr', "acme.fr")):
            with self.subTest(bad=bad):
                self.assertEqual(validate.email(bad, domain), "")
