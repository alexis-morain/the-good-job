"""The `mixte` engine: a call for an account of DEV_EMAILS goes through the Max token (oauth), every other call (another
person, a shared call, no one) through OpenRouter (api). The legal rule: the Max token serves no one outside DEV_EMAILS.
No real network or `claude` call here."""
import os
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth.models import AnonymousUser
from django.core import mail as django_mail
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

import llm
import mail
from accounts import openrouter
from accounts.models import OpenRouterKey, User
from accounts.testing import make_finished_profile, make_profile
from config.testing import PLAIN_STATIC
from llm import fake
from llm.tests import GOOD, OAUTH_ENV, SCHEMA, SENTINEL, SYSTEM, api_message, completed

FERNET = Fernet.generate_key().decode()
SITE_KEY = "sk-or-v1-SITEKEY0000000000000000000"
PERSON_KEY = "sk-or-v1-PERSONKEY00000000000000000"
LOCMEM = "django.core.mail.backends.locmem.EmailBackend"
DEV_EMAIL = "dev@example.org"
MIXTE = dict(CLAUDE_ENGINE="mixte", DEV_EMAILS=[DEV_EMAIL], OPENROUTER_KEYS_FERNET=[FERNET], CLAUDE_BIN="claude")


class Calls:
    """Both transports mocked: what reached `claude -p` (oauth) and what reached the SDK client (api)."""

    def __init__(self, test):
        env = mock.patch.dict(os.environ, {**OAUTH_ENV, "OPENROUTER_API_KEY": SITE_KEY}, clear=True)
        run = mock.patch("llm.oauth.subprocess.run", return_value=completed({"structured_output": GOOD}))
        client = mock.patch("anthropic.Anthropic")
        env.start(), test.addCleanup(env.stop)
        self.oauth = run.start()
        test.addCleanup(run.stop)
        self.client_cls = client.start()
        test.addCleanup(client.stop)
        self.client_cls.return_value.beta.messages.create.return_value = api_message()

    def ask(self, user, **options):
        return llm.complete_json("cv_extract", SYSTEM, SENTINEL, SCHEMA, user, **options)

    def bearer(self):
        return self.client_cls.call_args.kwargs["auth_token"]


@override_settings(**MIXTE)
class EngineForTests(SimpleTestCase):
    def test_a_dev_goes_through_oauth_whatever_the_case_of_the_address(self):
        for email in (DEV_EMAIL, "Dev@Example.ORG"):
            self.assertEqual(llm.engine_for(SimpleNamespace(email=email)), "oauth")

    def test_anyone_else_goes_through_api(self):
        for user in (SimpleNamespace(email="nora@example.fr"), None, AnonymousUser(), SimpleNamespace(pk=1),
                     SimpleNamespace(email="")):
            with self.subTest(user=user):
                self.assertEqual(llm.engine_for(user), "api")

    def test_a_shared_call_goes_through_api(self):
        self.assertEqual(llm.engine_for(llm.SHARED), "api")

    @override_settings(DEV_EMAILS=[])
    def test_without_dev_emails_everything_goes_through_api(self):
        for user in (SimpleNamespace(email=DEV_EMAIL), llm.SHARED, None):
            self.assertEqual(llm.engine_for(user), "api")

    def test_the_other_engines_answer_for_themselves(self):
        for engine in ("fake", "oauth", "api", "", "gpt"):
            with self.subTest(engine=engine), override_settings(CLAUDE_ENGINE=engine):
                self.assertEqual(llm.engine_for(SimpleNamespace(email=DEV_EMAIL)), engine)
                self.assertEqual(llm.engine_for(llm.SHARED), engine)

    def test_a_key_is_needed_where_the_engine_is_api(self):
        self.assertFalse(llm.needs_openrouter_key(SimpleNamespace(email=DEV_EMAIL)))
        self.assertTrue(llm.needs_openrouter_key(SimpleNamespace(email="nora@example.fr")))
        for engine, expected in (("api", True), ("oauth", False), ("fake", False), ("", False)):
            with self.subTest(engine=engine), override_settings(CLAUDE_ENGINE=engine):
                self.assertIs(llm.needs_openrouter_key(SimpleNamespace(email=DEV_EMAIL)), expected)


@override_settings(**MIXTE)
class MaxTokenNeverServesAnotherPersonTests(TestCase):
    """The legal invariant: under mixte, nothing but a call for an account of DEV_EMAILS reaches llm.oauth."""

    def setUp(self):
        fake.reset()
        self.calls = Calls(self)
        self.dev = User.objects.create_user(DEV_EMAIL)
        self.person = User.objects.create_user("nora@example.fr")
        openrouter.store(self.person.pk, PERSON_KEY)

    def assert_api_only(self, bearer):
        self.calls.oauth.assert_not_called()
        self.assertEqual(self.calls.bearer(), bearer)

    def test_a_dev_call_uses_the_max_token_and_never_the_api(self):
        self.assertEqual(self.calls.ask(self.dev), GOOD)
        self.assertEqual(self.calls.oauth.call_count, 1)
        self.calls.client_cls.assert_not_called()

    def test_a_dev_without_an_openrouter_key_is_served(self):
        self.assertFalse(OpenRouterKey.objects.filter(user=self.dev).exists())
        self.assertEqual(self.calls.ask(self.dev), GOOD)

    def test_another_person_call_uses_their_own_key_and_never_the_max_token(self):
        self.assertEqual(self.calls.ask(self.person), GOOD)
        self.assert_api_only(PERSON_KEY)

    def test_a_shared_call_uses_the_site_key_and_never_the_max_token(self):
        self.assertEqual(self.calls.ask(llm.SHARED), GOOD)
        self.assert_api_only(SITE_KEY)

    def test_a_shared_call_stays_on_the_api_when_every_account_is_a_dev(self):
        User.objects.filter(pk=self.person.pk).delete()
        self.assertEqual(self.calls.ask(llm.SHARED), GOOD)
        self.assert_api_only(SITE_KEY)

    def test_a_person_without_a_key_is_unavailable_and_does_not_fall_back_to_the_max_token(self):
        OpenRouterKey.objects.all().delete()
        with self.assertRaises(llm.EngineUnavailable):
            self.calls.ask(self.person)
        self.calls.oauth.assert_not_called()
        self.calls.client_cls.assert_not_called()

    def test_no_account_and_anonymous_callers_never_reach_the_max_token(self):
        for user in (None, AnonymousUser(), SimpleNamespace(email=None), SimpleNamespace(email="")):
            with self.subTest(user=user), self.assertRaises(llm.EngineUnavailable):
                self.calls.ask(user)
        self.calls.oauth.assert_not_called()

    @override_settings(DEV_EMAILS=[])
    def test_without_dev_emails_nobody_reaches_the_max_token(self):
        for user in (self.dev, self.person, llm.SHARED):
            with self.subTest(user=getattr(user, "email", "shared")):
                try:
                    self.calls.ask(user)
                except llm.EngineUnavailable:
                    pass
        self.calls.oauth.assert_not_called()

    def test_a_dev_who_is_also_connected_to_openrouter_is_still_served_by_the_max_token(self):
        openrouter.store(self.dev.pk, PERSON_KEY)
        self.calls.ask(self.dev)
        self.assertEqual(self.calls.oauth.call_count, 1)
        self.calls.client_cls.assert_not_called()

    def test_the_oauth_guards_still_run_when_the_engine_is_oauth(self):
        # Belt and braces: even if engine_for answered oauth wrongly, check_dev_user and check_shared_call refuse.
        with mock.patch("llm.core.engine_for", return_value="oauth"):
            for user in (self.person, None, AnonymousUser()):
                with self.subTest(user=user), self.assertRaises(llm.EngineRefused):
                    self.calls.ask(user)
            with self.assertRaises(llm.EngineRefused):
                self.calls.ask(llm.SHARED)  # one account of the database is outside DEV_EMAILS
        self.calls.oauth.assert_not_called()

    def test_the_fake_engine_is_not_affected(self):
        fake.set_response("cv_extract", GOOD)
        with override_settings(CLAUDE_ENGINE="fake"):
            self.assertEqual(self.calls.ask(self.person), GOOD)
        self.calls.oauth.assert_not_called()


@override_settings(CLAUDE_ENGINE="mixte", DEV_EMAILS=[DEV_EMAIL], STORAGES=PLAIN_STATIC,
                   OPENROUTER_KEYS_FERNET=[FERNET])
class AccountsUnderMixteTests(TestCase):
    def setUp(self):
        self.dev = make_finished_profile(DEV_EMAIL).user
        self.person = make_finished_profile("nora@example.fr").user

    def test_a_dev_is_mailable_without_a_key_another_person_only_with_a_working_key(self):
        self.assertEqual(set(User.objects.mailable()), {self.dev})
        OpenRouterKey.objects.create(user=self.person, encrypted_key="x", fingerprint="a" * 64)
        self.assertEqual(set(User.objects.mailable()), {self.dev, self.person})
        OpenRouterKey.objects.update(refused_since=timezone.now())
        self.assertEqual(set(User.objects.mailable()), {self.dev})

    def test_a_dev_with_a_refused_key_is_still_mailable(self):
        OpenRouterKey.objects.create(user=self.dev, encrypted_key="x", fingerprint="b" * 64,
                                     refused_since=timezone.now())
        self.assertIn(self.dev, User.objects.mailable())

    def test_mailable_still_leaves_out_the_unreachable(self):
        User.objects.filter(pk=self.dev.pk).update(status=User.Status.UNSUBSCRIBED)
        self.assertNotIn(self.dev, User.objects.mailable())

    @override_settings(DEV_EMAILS=[])
    def test_without_dev_emails_only_people_with_a_key_are_mailable(self):
        self.assertFalse(User.objects.mailable().exists())

    def test_a_dev_is_never_sent_to_the_connection_screen(self):
        self.assertFalse(openrouter.must_connect(self.dev))
        self.assertTrue(openrouter.must_connect(self.person))
        self.client.force_login(self.dev)
        self.assertEqual(self.client.get("/mes-offres/").status_code, 200)
        self.client.force_login(self.person)
        self.assertRedirects(self.client.get("/mes-offres/"), "/openrouter/", fetch_redirect_response=False)

    def test_mes_donnees_asks_for_a_key_from_the_person_only(self):
        from onboarding.views import _key_row
        self.assertFalse(_key_row(self.dev)["key_required"])
        self.assertTrue(_key_row(self.person)["key_required"])


@override_settings(CLAUDE_ENGINE="mixte", DEV_EMAILS=[DEV_EMAIL], STORAGES=PLAIN_STATIC)
class WritingsUnderMixteTests(TestCase):
    """« Préparer un message » and the tailored CV check the key of the person, not of a dev."""

    def setUp(self):
        fake.reset()
        self.dev = make_profile(DEV_EMAIL).user
        self.person = make_profile("nora@example.fr").user

    def test_the_message_checks_the_key_of_a_person_and_not_of_a_dev(self):
        from matching import message
        with self.assertRaises(message.Failed) as caught:
            message.prepare(self.person, mock.Mock())
        self.assertEqual(caught.exception.code, "key")
        with mock.patch("matching.message.llm.complete_json", side_effect=llm.EngineError("x")):
            with self.assertRaises(message.Failed) as caught:
                message.prepare(self.dev, mock.Mock(is_mission=False))
        self.assertNotEqual(caught.exception.code, "key")

    def test_the_tailoring_checks_the_key_of_a_person_and_not_of_a_dev(self):
        from career import tailor
        with self.assertRaises(tailor.Failed) as caught:
            tailor.check_key(self.person)
        self.assertEqual(caught.exception.code, "key")
        tailor.check_key(self.dev)


@override_settings(EMAIL_BACKEND=LOCMEM, CLAUDE_ENGINE="mixte", DEV_EMAILS=[DEV_EMAIL])
class MailUnderMixteTests(SimpleTestCase):
    """Only the oauth engine refuses recipients outside DEV_EMAILS: under mixte the others pay on their own key."""

    def test_mixte_mails_anyone(self):
        mail.send("login_code", "nora@example.fr",
                  {"code": "482 913", "link": "https://tri.example.fr/connexion/lien/abc/", "minutes": 15})
        self.assertEqual(len(django_mail.outbox), 1)


@override_settings(CLAUDE_ENGINE="mixte")
class PurgeUnderMixteTests(TestCase):
    def test_the_purge_is_allowed_under_mixte(self):
        out = StringIO()
        call_command("purge_jeton_max", "--depuis", "2026-11-29", stdout=out)
        self.assertIn("purge du jeton Max", out.getvalue())
