"""A person's treg key (plan 2026-11-28, contract 4.1): sealed storage, refusals remembered, the disconnection and its
replay, the call on the key. treg is never reached: the fake engine answers."""
import hashlib
import io
from datetime import timedelta
from unittest import mock

from cryptography.fernet import Fernet, InvalidToken
from django.contrib import admin
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts import deletion, journal
from accounts.models import User
from accounts.testing import JournalTestMixin
from treg import client, keys
from treg.models import TregKey

KEY = "treg_CANARY0123456789abcdefABCDEF"  # fictive
OTHER_KEY = "treg_OTHER0123456789abcdefABCDEF"  # fictive
FERNET_A, FERNET_B = (Fernet.generate_key().decode() for _ in range(2))


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


@override_settings(OPENROUTER_KEYS_FERNET=[FERNET_A])
class KeyCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("nora@example.fr")


class StorageTests(KeyCase):
    def test_the_column_holds_a_token_never_the_key(self):
        keys.store(self.user.pk, KEY)
        row = TregKey.objects.get(user=self.user)
        self.assertNotIn("CANARY", row.encrypted_key)
        self.assertNotIn("CANARY", str(row))
        self.assertEqual(row.fingerprint, sha(KEY))
        self.assertIsNone(row.refused_since)

    def test_read_gives_the_key_never_in_its_repr(self):
        keys.store(self.user.pk, KEY)
        credential = keys.read(self.user.pk)
        self.assertEqual((credential.key, credential.fingerprint), (KEY, sha(KEY)))
        self.assertNotIn("CANARY", repr(credential))

    def test_no_row_reads_none(self):
        self.assertIsNone(keys.read(self.user.pk))
        self.assertEqual(keys.state(self.user), keys.State(connected=False))

    def test_one_key_per_account_and_a_new_one_ends_a_refusal(self):
        keys.store(self.user.pk, KEY)
        TregKey.objects.update(refused_since=timezone.now(), refused_kind=client.CREDIT)
        keys.store(self.user.pk, OTHER_KEY)
        row = TregKey.objects.get()
        self.assertEqual((row.refused_since, row.refused_kind), (None, ""))
        self.assertEqual(keys.read(self.user.pk).key, OTHER_KEY)

    def test_rotated_fernet_keys_still_open_and_a_foreign_one_does_not(self):
        keys.store(self.user.pk, KEY)
        with override_settings(OPENROUTER_KEYS_FERNET=[FERNET_B, FERNET_A]):
            self.assertEqual(keys.read(self.user.pk).key, KEY)
        with override_settings(OPENROUTER_KEYS_FERNET=[FERNET_B]), self.assertRaises(InvalidToken):
            keys.read(self.user.pk)

    def test_a_row_copied_from_another_account_does_not_open(self):
        other = User.objects.create_user("paul@example.fr")
        keys.store(self.user.pk, KEY)
        keys.store(other.pk, OTHER_KEY)
        sealed = TregKey.objects.get(user=self.user).encrypted_key
        TregKey.objects.filter(user=other).update(encrypted_key=sealed)
        with self.assertRaises(InvalidToken):
            keys.read(other.pk)

    def test_the_shape_of_a_key_is_checked(self):
        self.assertTrue(keys.looks_like_a_key(KEY))
        for bad in ("", "short", "a" * 301, "treg key with spaces", "treg_é0123456789abcdef", "x\n" * 20):
            with self.subTest(bad=bad):
                self.assertFalse(keys.looks_like_a_key(bad))

    def test_the_model_is_never_in_the_admin(self):
        self.assertFalse(admin.site.is_registered(TregKey))
        self.assertFalse(TregKey._meta.get_field("encrypted_key").editable)

    def test_deleting_the_account_removes_the_key(self):
        keys.store(self.user.pk, KEY)
        deletion.delete_account(self.user)
        self.assertFalse(TregKey.objects.exists())


class CallTests(KeyCase):
    def test_a_call_on_the_key_of_the_account(self):
        keys.store(self.user.pk, KEY)
        with mock.patch("treg.keys.client.call", wraps=client.call) as sent:
            answer = keys.call(self.user, client.DOMAINS, query={"company": "Acme"})
        self.assertEqual(sent.call_args.args[:2], (KEY, client.DOMAINS))
        self.assertEqual(answer.data["data"][0]["domain"], "acme.fr")

    def test_without_a_key_nothing_is_called(self):
        with mock.patch("treg.keys.client.call") as sent, self.assertRaises(keys.NotConnected):
            keys.call(self.user, client.DOMAINS, query={"company": "Acme"})
        sent.assert_not_called()

    def test_a_refused_key_is_never_tried_again_by_itself(self):
        keys.store(self.user.pk, KEY)
        TregKey.objects.update(refused_since=timezone.now(), refused_kind=client.REJECTED)
        with mock.patch("treg.keys.client.call") as sent, self.assertRaises(keys.NotConnected):
            keys.call(self.user, client.DOMAINS, query={"company": "Acme"})
        sent.assert_not_called()

    def test_a_401_or_402_is_remembered_on_the_row(self):
        for refused, kind in (("refusee-0123456789abcdef", client.REJECTED),
                              ("sanscredit-0123456789abcdef", client.CREDIT)):
            with self.subTest(kind=kind):
                keys.store(self.user.pk, refused)
                with self.assertRaises(client.KeyRefused):
                    keys.call(self.user, client.DOMAINS, query={"company": "Acme"})
                row = TregKey.objects.get()
                self.assertIsNotNone(row.refused_since)
                self.assertEqual(row.refused_kind, kind)
                self.assertEqual(keys.state(self.user).refused, kind)

    def test_a_refusal_of_an_older_key_leaves_the_new_one(self):
        keys.store(self.user.pk, KEY)
        credential = keys.read(self.user.pk)
        keys.store(self.user.pk, OTHER_KEY)
        keys.refuse(credential, client.REJECTED)
        self.assertIsNone(TregKey.objects.get().refused_since)

    def test_an_outage_leaves_the_key_as_it_was(self):
        keys.store(self.user.pk, "enpanne-0123456789abcdef")
        with self.assertRaises(client.Unavailable):
            keys.call(self.user, client.DOMAINS, query={"company": "Acme"})
        self.assertIsNone(TregKey.objects.get().refused_since)

    def test_check_tries_the_free_domain_finder(self):
        with mock.patch("treg.keys.client.call", wraps=client.call) as sent:
            keys.check(KEY)
        self.assertEqual(sent.call_args.args[:2], (KEY, client.DOMAINS))
        with self.assertRaises(client.KeyRefused):
            keys.check("refusee-0123456789abcdef")


@override_settings(OPENROUTER_KEYS_FERNET=[FERNET_A])
class DisconnectionTests(JournalTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user("nora@example.fr")

    def replay(self, *arguments):
        out = io.StringIO()
        call_command("rejouer_journal", "--depuis", "2000-01-01T00:00", *arguments, stdout=out)
        return out.getvalue()

    def test_disconnect_erases_the_key_and_writes_one_journal_line(self):
        keys.store(self.user.pk, KEY)
        self.assertTrue(keys.disconnect(self.user))
        self.assertFalse(TregKey.objects.exists())
        (line,) = self.journal_lines()
        self.assertIn(" deconnexion_treg ", line)
        self.assertNotIn("nora", line)

    def test_disconnect_without_a_key_writes_nothing(self):
        self.assertFalse(keys.disconnect(self.user))
        self.assertEqual(self.journal_lines(), [])

    def test_replay_erases_a_key_connected_before_the_line_only(self):
        keys.store(self.user.pk, KEY)
        journal.record(journal.TREG_DISCONNECTION, self.user.pk, self.user.email,
                       now=timezone.now() + timedelta(minutes=1))
        self.assertIn("à déconnecter de treg", self.replay("--dry-run"))
        self.assertTrue(TregKey.objects.exists())
        self.assertIn("1 ligne(s) rejouée(s)", self.replay())
        self.assertFalse(TregKey.objects.exists())
        self.assertEqual(len(self.journal_lines()), 1)

    def test_replay_keeps_a_key_connected_after_the_line(self):
        journal.record(journal.TREG_DISCONNECTION, self.user.pk, self.user.email,
                       now=timezone.now() - timedelta(hours=1))
        keys.store(self.user.pk, OTHER_KEY)
        self.assertIn("0 ligne(s) rejouée(s)", self.replay())
        self.assertEqual(keys.read(self.user.pk).key, OTHER_KEY)
