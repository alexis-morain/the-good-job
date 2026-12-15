"""purge_jeton_max: before the site opens to someone else, drop what the Max token wrote since a date (CLAUDE.md,
pièges : « bêta ouverte = purger résumés et notes »)."""
import datetime
from io import StringIO

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import User
from jobs.models import JobOffer
from jobs.testing import make_offer, make_source
from matching.models import Score

SINCE = "2026-11-29"


def at(day, hour=12):
    return timezone.make_aware(datetime.datetime(2026, 11, day, hour))


class PurgeJetonMaxTests(TestCase):
    def setUp(self):
        self.source = make_source()
        self.user = User.objects.create_user("nora@example.fr")
        self.count = 0

    def offer(self, collected_day, summary_day=None):
        self.count += 1
        offer = make_offer(self.source, external_id=str(self.count), collected_at=at(collected_day),
                           summary="Résumé" if summary_day else "",
                           summary_written_at=at(summary_day) if summary_day else None)
        return offer

    def score(self, offer, sent_on=None):
        return Score.objects.create(user=self.user, offer=offer, score=7, reason="Bon métier",
                                    category=Score.Category.TO_REVIEW, sent_on=sent_on)

    def run_command(self, *args):
        out = StringIO()
        call_command("purge_jeton_max", "--depuis", SINCE, *args, stdout=out)
        return out.getvalue()

    def test_summaries_written_since_the_date_are_cleared(self):
        recent = self.offer(30, summary_day=30)
        old = self.offer(27, summary_day=28)
        self.run_command()
        recent.refresh_from_db()
        old.refresh_from_db()
        self.assertEqual((recent.summary, recent.summary_written_at), ("", None))
        self.assertEqual(old.summary, "Résumé")

    def test_unsent_scores_of_recent_offers_are_deleted(self):
        recent = self.score(self.offer(29, summary_day=29))
        old = self.score(self.offer(27))
        self.run_command()
        self.assertFalse(Score.objects.filter(pk=recent.pk).exists())
        self.assertTrue(Score.objects.filter(pk=old.pk).exists())

    def test_sent_scores_keep_their_row_but_lose_their_reason(self):
        # Deleting a sent score would let the offer be scored and mailed a second time.
        sent = self.score(self.offer(30), sent_on=datetime.date(2026, 12, 1))
        self.run_command()
        sent.refresh_from_db()
        self.assertEqual((sent.reason, sent.score, sent.sent_on), ("", 7, datetime.date(2026, 12, 1)))

    def test_dry_run_writes_nothing_and_counts(self):
        offer = self.offer(30, summary_day=30)
        self.score(offer)
        self.score(self.offer(30), sent_on=datetime.date(2026, 12, 1))
        output = self.run_command("--dry-run")
        offer.refresh_from_db()
        self.assertEqual(offer.summary, "Résumé")
        self.assertEqual(Score.objects.count(), 2)
        self.assertIn("1 résumés effacés, 1 notes supprimées, 1 raisons effacées", output)

    @override_settings(CLAUDE_ENGINE="oauth")
    def test_refused_while_the_site_still_runs_on_the_max_token(self):
        with self.assertRaises(CommandError):
            self.run_command()

    @override_settings(CLAUDE_ENGINE="oauth")
    def test_dry_run_allowed_under_oauth(self):
        self.run_command("--dry-run")

    def test_bad_date_refused(self):
        with self.assertRaises(CommandError):
            call_command("purge_jeton_max", "--depuis", "29/11", stdout=StringIO())
