"""The « Brancher treg » screen and its row in « Mes données » (plan 2026-11-28, contract 4.1). The fake engine
answers: a key starting with "refusee" is refused, "sanscredit" has no credit, "enpanne" gets no answer."""
from cryptography.fernet import Fernet
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts import journal
from accounts.models import User
from accounts.testing import JournalTestMixin
from config.testing import PLAIN_STATIC, assert_french_copy
from treg import client, keys
from treg.models import TregKey

KEY = "treg_CANARY0123456789abcdefABCDEF"  # fictive
FERNET = Fernet.generate_key().decode()


@override_settings(OPENROUTER_KEYS_FERNET=[FERNET], STORAGES=PLAIN_STATIC, CLAUDE_ENGINE="fake")
class ConnectTests(JournalTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user("nora@example.fr")
        self.client.force_login(self.user)
        self.url = reverse("treg:connect")

    def test_the_screen_explains_where_and_what_it_costs(self):
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        assert_french_copy(self, html)
        self.assertIn("https://treg.to", html)
        self.assertIn("0,01 $", html)
        self.assertIn("0,03 $", html)
        self.assertIn('name="key"', html)

    def test_signed_out_goes_home(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), reverse("accounts:home"), fetch_redirect_response=False)

    def test_a_good_key_is_checked_then_stored(self):
        answer = self.client.post(self.url, {"key": f"  {KEY} "})
        self.assertRedirects(answer, self.url, fetch_redirect_response=False)
        self.assertEqual(keys.read(self.user.pk).key, KEY)
        page = self.client.get(self.url).content.decode()
        self.assertIn("treg est branché", page)
        self.assertNotIn("CANARY", page)

    def test_the_way_back_to_the_offers_is_a_fixed_page(self):
        answer = self.client.post(self.url + "?retour=offres", {"key": KEY})
        self.assertRedirects(answer, reverse("matching:history"), fetch_redirect_response=False)
        answer = self.client.post(self.url + "?retour=https://evil.example", {"key": KEY})
        self.assertRedirects(answer, self.url, fetch_redirect_response=False)

    def test_refused_keys_are_not_stored_and_say_why(self):
        for key, words in (("refusee-0123456789abcdef", "treg refuse cette clé"),
                           ("sanscredit-0123456789abcdef", "pas de crédit"),
                           ("enpanne-0123456789abcdef", "treg ne répond pas"),
                           ("pas une clé", "ne ressemble pas à une clé")):
            with self.subTest(key=key):
                page = self.client.post(self.url, {"key": key})
                self.assertEqual(page.status_code, 200)
                html = page.content.decode()
                self.assertIn(words, html)
                self.assertNotIn(key, html)  # the field is never filled back
                self.assertFalse(TregKey.objects.exists())

    def test_the_key_never_reaches_the_logs(self):
        with self.assertLogs("treg", "DEBUG") as logs:
            import logging
            logging.getLogger("treg").debug("start")
            self.client.post(self.url, {"key": "refusee-CANARY0123456789"})
        self.assertNotIn("CANARY", "\n".join(logs.output))

    def test_a_refused_key_can_be_checked_again(self):
        keys.store(self.user.pk, KEY)
        TregKey.objects.update(refused_kind=client.CREDIT, refused_since="2026-11-01T00:00Z")
        page = self.client.get(self.url).content.decode()
        self.assertIn("plus de crédit", page)
        self.assertRedirects(self.client.post(reverse("treg:recheck")), self.url, fetch_redirect_response=False)
        self.assertEqual(keys.state(self.user).refused, "")

    def test_a_recheck_still_refused_stays_refused(self):
        keys.store(self.user.pk, "sanscredit-0123456789abcdef")
        TregKey.objects.update(refused_kind=client.CREDIT, refused_since="2026-11-01T00:00Z")
        self.client.post(reverse("treg:recheck"))
        self.assertEqual(keys.state(self.user).refused, client.CREDIT)

    def test_disconnect_erases_the_key_and_journals_it(self):
        keys.store(self.user.pk, KEY)
        self.assertEqual(self.client.get(reverse("treg:disconnect")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("treg:disconnect")), reverse("onboarding:my_data"),
                             fetch_redirect_response=False)
        self.assertFalse(TregKey.objects.exists())
        self.assertIn(f" {journal.TREG_DISCONNECTION} ", self.journal_lines()[0])


@override_settings(OPENROUTER_KEYS_FERNET=[FERNET], STORAGES=PLAIN_STATIC, CLAUDE_ENGINE="fake")
class MyDataTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("nora@example.fr")
        self.client.force_login(self.user)

    def test_without_a_key_the_row_offers_to_connect(self):
        html = self.client.get(reverse("onboarding:my_data")).content.decode()
        self.assertIn("treg", html)
        self.assertIn(reverse("treg:connect"), html)
        self.assertNotIn(reverse("treg:disconnect"), html)

    def test_with_a_key_the_row_says_connected_never_the_key(self):
        keys.store(self.user.pk, KEY)
        html = self.client.get(reverse("onboarding:my_data")).content.decode()
        assert_french_copy(self, html)
        self.assertIn("Branché depuis le", html)
        self.assertIn(reverse("treg:disconnect"), html)
        self.assertNotIn("CANARY", html)
        self.assertNotIn(TregKey.objects.get().encrypted_key, html)
