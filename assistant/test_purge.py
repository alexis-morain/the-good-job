"""The night purge of the connector (plan 2026-11-29, section 4): `manage.py purge_assistant`, a step of `nuit`."""
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from accounts.testing import make_finished_profile
from assistant import oauth
from assistant.models import Client, Grant, Token
from assistant.testing import connect, make_client
from supervision.slots import NIGHT


class PurgeTests(TestCase):
    def setUp(self):
        self.user = make_finished_profile("nora@example.fr").user

    def purge(self, *args):
        out = StringIO()
        call_command("purge_assistant", *args, stdout=out)
        return out.getvalue()

    def test_stale_connections_expired_tokens_and_unused_clients_go(self):
        live, _, _ = connect(self.user)
        stale, _, _ = connect(self.user)
        Grant.objects.filter(pk=stale.pk).update(refreshed_at=timezone.now() - oauth.REFRESH_TTL - timedelta(days=1))
        Token.objects.filter(grant=live, kind=Token.Kind.ACCESS).update(expires_at=timezone.now() - timedelta(1))
        unused = make_client("Jamais connecté")
        Client.objects.filter(pk=unused.pk).update(created_at=timezone.now() - oauth.CLIENT_UNUSED - timedelta(1))
        out = self.purge()
        self.assertIn("connexions : 1", out)
        self.assertEqual(list(Grant.objects.values_list("pk", flat=True)), [live.pk])
        self.assertEqual(Token.objects.filter(grant=live).count(), 1)
        self.assertFalse(Client.objects.filter(pk=unused.pk).exists())

    def test_dry_run_erases_nothing(self):
        stale, _, _ = connect(self.user)
        Grant.objects.filter(pk=stale.pk).update(refreshed_at=timezone.now() - oauth.REFRESH_TTL - timedelta(days=1))
        self.assertIn("--dry-run", self.purge("--dry-run"))
        self.assertTrue(Grant.objects.exists())

    def test_it_is_a_step_of_the_night(self):
        self.assertIn("purge_assistant", [step.name for step in NIGHT])
