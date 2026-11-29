"""Early purge of the offers no active profile wants (plan of 29/11, decision 4): UNMATCHED_DAYS instead of OFFER_DAYS."""
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import User
from accounts.testing import make_profile
from jobs.models import OFFER_DAYS, UNMATCHED_DAYS, JobOffer
from jobs.testing import OfferMaker, make_source
from matching import retention
from matching.models import Application, Feedback, Score

CDI_ONLY = {"version": 1, "contracts": {"values": ["cdi"], "strict": True}}
OLD = timedelta(days=UNMATCHED_DAYS, minutes=1)
RECENT = timedelta(days=UNMATCHED_DAYS - 1)


class EarlyPurgeCase(OfferMaker, TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.source = make_source(domains=["E", "K", "L"])
        self.profile = make_profile("nora@example.fr", hard_criteria=CDI_ONLY)

    def exists(self, offer):
        return JobOffer.objects.filter(pk=offer.pk).exists()

    def offer_of(self, age, contract=JobOffer.Contract.STAGE, **fields):
        return self.offer(ago=age, contract_type=contract, full_text="", **fields)


class UnmatchedPurgeTests(EarlyPurgeCase):
    def test_constants(self):
        self.assertEqual((UNMATCHED_DAYS, OFFER_DAYS), (15, 45))

    def test_an_old_offer_no_profile_wants_goes(self):
        stage = self.offer_of(OLD)
        self.assertEqual(retention.purge_unmatched(self.now), 1)
        self.assertFalse(self.exists(stage))

    def test_the_limit_is_included_and_a_recent_offer_stays(self):
        at_limit = self.offer_of(timedelta(days=UNMATCHED_DAYS))
        recent = self.offer_of(RECENT)
        self.assertEqual(retention.purge_unmatched(self.now), 0)
        self.assertTrue(self.exists(at_limit) and self.exists(recent))

    def test_an_offer_one_profile_wants_stays_until_the_common_limit(self):
        make_profile("paul@example.fr", hard_criteria={"version": 1, "contracts": {"values": ["stage"],
                                                                                  "strict": True}})
        cdi = self.offer_of(OLD, JobOffer.Contract.CDI)
        stage = self.offer_of(OLD, JobOffer.Contract.STAGE)  # wanted by the second profile
        alternance = self.offer_of(OLD, JobOffer.Contract.ALTERNANCE)  # by neither
        self.assertEqual(retention.purge_unmatched(self.now), 1)
        self.assertTrue(self.exists(cdi) and self.exists(stage))
        self.assertFalse(self.exists(alternance))

    def test_an_offer_of_unknown_contract_passes_every_profile(self):
        unknown = self.offer_of(OLD, contract="")
        self.assertEqual(retention.purge_unmatched(self.now), 0)
        self.assertTrue(self.exists(unknown))

    def test_an_offer_outside_the_domains_of_every_profile_goes(self):
        other = make_source(name="Autre", domains=["J"])
        far = self.offer_of(OLD, JobOffer.Contract.CDI, source=other)
        self.assertEqual(retention.purge_unmatched(self.now), 1)
        self.assertFalse(self.exists(far))

    def test_a_score_a_feedback_or_an_application_keeps_the_offer(self):
        scored, judged, followed, bare = (self.offer_of(OLD) for _ in range(4))
        Score.objects.create(user=self.profile.user, offer=scored, score=3, reason="Raison fictive.")
        Feedback.objects.create(user=self.profile.user, offer=judged, verdict=Feedback.Verdict.NO, cancelled=True)
        Application.objects.create(user=self.profile.user, offer=followed)
        self.assertEqual(retention.purge_unmatched(self.now), 1)
        self.assertTrue(all(self.exists(offer) for offer in (scored, judged, followed)))
        self.assertFalse(self.exists(bare))

    def test_the_score_of_another_person_keeps_it_too(self):
        other = make_profile("paul@example.fr")
        offer = self.offer_of(OLD)
        Score.objects.create(user=other.user, offer=offer, score=2, reason="Raison fictive.")
        self.assertEqual(retention.purge_unmatched(self.now), 0)

    def test_only_active_profiles_count(self):
        make_profile("lea@example.fr", onboarding_completed_at=None,
                     hard_criteria={"version": 1, "contracts": {"values": ["stage"], "strict": True}})
        stage = self.offer_of(OLD, JobOffer.Contract.STAGE)
        self.assertEqual(retention.purge_unmatched(self.now), 1)
        self.assertFalse(self.exists(stage))

    def test_a_paused_account_still_wants_its_offers(self):
        # Paused for the mail: the offers it will want again on return must not go tonight.
        paused = make_profile("paul@example.fr", hard_criteria={"version": 1, "contracts": {"values": ["stage"],
                                                                                           "strict": True}})
        User.objects.filter(pk=paused.user_id).update(status=User.Status.PAUSED)
        stage = self.offer_of(OLD, JobOffer.Contract.STAGE)
        self.assertEqual(retention.purge_unmatched(self.now), 0)
        self.assertTrue(self.exists(stage))

    @override_settings(CLAUDE_ENGINE="api")
    def test_an_account_without_a_working_key_still_wants_its_offers(self):
        # Under the api engine a refused or missing OpenRouter key leaves active_profiles(), not the purge.
        from accounts.models import Profile
        from matching.selection import active_profiles
        Profile.objects.update(hard_criteria={"version": 1, "contracts": {"values": ["stage"], "strict": True}})
        self.assertEqual(list(active_profiles()), [])
        stage = self.offer_of(OLD, JobOffer.Contract.STAGE)
        self.assertEqual(retention.purge_unmatched(self.now), 0)
        self.assertTrue(self.exists(stage))

    def test_unsubscribed_inactive_and_unfinished_accounts_do_not_count(self):
        for email, fields in (("a@example.fr", {"status": User.Status.UNSUBSCRIBED}),
                              ("b@example.fr", {"is_active": False})):
            other = make_profile(email, hard_criteria={"version": 1, "contracts": {"values": ["stage"],
                                                                                  "strict": True}})
            User.objects.filter(pk=other.user_id).update(**fields)
        make_profile("c@example.fr", onboarding_completed_at=None,
                     hard_criteria={"version": 1, "contracts": {"values": ["stage"], "strict": True}})
        stage = self.offer_of(OLD, JobOffer.Contract.STAGE)
        self.assertEqual(retention.purge_unmatched(self.now), 1)
        self.assertFalse(self.exists(stage))

    def test_nobody_active_nothing_goes(self):
        # A night without a single active profile (keys refused, accounts paused) must not empty the stock that
        # the first sort of a new account draws on.
        stage = self.offer_of(OLD)
        User.objects.update(status=User.Status.UNSUBSCRIBED)
        self.assertIsNone(retention.purge_unmatched(self.now))
        self.assertTrue(self.exists(stage))

    def test_a_profile_whose_criteria_do_not_read_stops_the_purge(self):
        make_profile("paul@example.fr", hard_criteria={"version": 99})
        stage = self.offer_of(OLD)
        self.assertIsNone(retention.purge_unmatched(self.now))
        self.assertTrue(self.exists(stage))

    def test_dry_run_counts_without_deleting(self):
        stage = self.offer_of(OLD)
        self.assertEqual(retention.purge_unmatched(self.now, dry_run=True), 1)
        self.assertTrue(self.exists(stage))

    def test_many_offers_in_chunks(self):
        for _ in range(retention.CHUNK + 3):
            self.offer_of(OLD)
        self.assertEqual(retention.purge_unmatched(self.now), retention.CHUNK + 3)
        self.assertFalse(JobOffer.objects.exists())

    def test_an_offer_scored_while_the_purge_ran_is_not_deleted(self):
        stage = self.offer_of(OLD)
        real_chunks = retention._chunks

        def scored_in_between(pks):
            Score.objects.create(user=self.profile.user, offer=stage, score=3, reason="Raison fictive.")
            return real_chunks(pks)

        retention._chunks = scored_in_between
        self.addCleanup(setattr, retention, "_chunks", real_chunks)
        retention.purge_unmatched(self.now)
        self.assertTrue(self.exists(stage))


class PurgeCommandUnmatchedTests(EarlyPurgeCase):
    def run_command(self, *args):
        out = StringIO()
        call_command("purge_offres", *args, stdout=out)
        return out.getvalue()

    def test_the_command_reports_the_early_purge(self):
        self.offer_of(OLD)
        self.assertIn(f"purge : 1 offres sans profil effacées ({UNMATCHED_DAYS} jours)", self.run_command())
        self.assertFalse(JobOffer.objects.exists())

    def test_the_command_dry_run_deletes_nothing(self):
        self.offer_of(OLD)
        output = self.run_command("--dry-run")
        self.assertIn("purge (--dry-run, rien d’écrit) : 1 offres sans profil effacées", output)
        self.assertEqual(JobOffer.objects.count(), 1)

    def test_the_standard_purge_still_holds_at_forty_five_days(self):
        wanted = self.offer_of(timedelta(days=OFFER_DAYS) + timedelta(minutes=1), JobOffer.Contract.CDI)
        kept = self.offer_of(RECENT, JobOffer.Contract.CDI)
        self.run_command()
        self.assertFalse(self.exists(wanted))
        self.assertTrue(self.exists(kept))

    def test_the_command_says_nothing_of_it_without_a_profile_to_keep_for(self):
        User.objects.update(status=User.Status.UNSUBSCRIBED)
        self.assertNotIn("sans profil", self.run_command())
