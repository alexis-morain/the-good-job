"""importer_avis_v0: the history of an earlier tool's verdicts, imported for one account. The fixture is fictitious."""
import datetime
import json
import tempfile
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.models import User
from accounts.testing import make_finished_profile, make_profile
from config.testing import PLAIN_STATIC
from jobs import collect
from jobs.models import JobOffer, Source
from jobs.testing import make_offer
from matching import deck, scoring
from matching.models import Application, Feedback, Score
from matching.retention import purge_unmatched
from matching.selection import candidates, offers_to_summarize

FIXTURE = Path(__file__).parent / "fixtures" / "avis-v0.json"
EMAIL = "nora@example.fr"
PARIS = ZoneInfo("Europe/Paris")


def run(*args, path=FIXTURE, email=EMAIL):
    out = StringIO()
    call_command("importer_avis_v0", str(path), "--email", email, *args, stdout=out)
    return out.getvalue()


class ImportTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(EMAIL)


class CreationTests(ImportTestCase):
    def test_creates_offers_feedback_scores_and_application(self):
        profilculture = Source.objects.get(actor_source="profilculture")
        run()
        self.assertEqual(JobOffer.objects.count(), 3)
        offer = JobOffer.objects.get(external_id="v0:101")
        self.assertEqual(offer.source, profilculture)
        self.assertEqual((offer.title, offer.employer, offer.location, offer.country), (
            "Régisseuse de festival", "Festival des Arches", "Nantes", "FR"))
        self.assertEqual((offer.contract_type, offer.contract, offer.offer_type), ("CDI", "CDI", "job"))
        self.assertTrue(offer.title_folded)
        self.assertEqual(offer.insee, "44109")
        self.assertEqual(timezone.localtime(offer.collected_at, datetime.timezone.utc).date(),
                         datetime.date(2026, 12, 2))
        self.assertEqual(offer.published_at.date(), datetime.date(2026, 12, 1))
        self.assertEqual((offer.full_text, offer.summary), ("", ""))
        self.assertIsNotNone(offer.summary_written_at)
        self.assertEqual(Feedback.objects.current_verdict(self.user, offer), "yes")
        feedback = Feedback.objects.get(offer=offer)
        self.assertEqual(feedback.created_at, datetime.datetime(2026, 12, 3, 12, tzinfo=PARIS))
        self.assertEqual(Application.objects.get(user=self.user, offer=offer).status, Application.Status.APPLIED)

    def test_feedback_without_sent_on_uses_first_seen(self):
        run()
        feedback = Feedback.objects.get(offer__external_id="v0:102")
        self.assertEqual(feedback.created_at.date(), datetime.date(2026, 12, 4))
        self.assertEqual(feedback.verdict, "no")

    def test_unknown_source_goes_to_a_dedicated_source_that_collection_never_runs(self):
        run()
        offer = JobOffer.objects.get(external_id="v0:103")
        self.assertEqual(offer.source.name, "Ancien outil")
        self.assertEqual(offer.source.kind, Source.Kind.MODULE)
        self.assertEqual(offer.source.state, Source.State.DISABLED)
        self.assertEqual(offer.contract_type, "")
        self.assertEqual((offer.country, offer.insee), ("GB", ""))
        self.assertNotIn(offer.source, collect.requested_sources(collect.actor_sources()))

    def test_offers_of_a_known_source_use_it(self):
        civique = Source.objects.get(actor_source="service_civique")
        run()
        self.assertEqual(JobOffer.objects.get(external_id="v0:102").source, civique)

    def test_existing_offer_is_reused_by_exact_then_normalized_url(self):
        source = Source.objects.get(actor_source="profilculture")
        exact = make_offer(source, "a", url="https://example.fr/jobs/103", title="Autre titre")
        slashed = make_offer(source, "b", url="https://example.fr/missions/mediation")
        queried = make_offer(source, "c", url="https://example.fr/offres/regie-festival")
        output = run()
        self.assertEqual(JobOffer.objects.count(), 3)
        for offer in (exact, slashed, queried):
            self.assertEqual(Feedback.objects.filter(offer=offer, user=self.user).count(), 1)
            self.assertTrue(Score.objects.filter(offer=offer, user=self.user).exists())
        exact.refresh_from_db()
        self.assertEqual(exact.title, "Autre titre")
        self.assertIn("3 offres déjà en base", output)

    def test_the_fallback_url_never_joins_two_different_offers(self):
        source = Source.objects.get(actor_source="profilculture")
        make_offer(source, "a", url="https://example.fr/Offre?id=5")
        make_offer(source, "b", url="https://example.fr/offre?id=6")
        rows = [{**json.loads(FIXTURE.read_text())[2], "url": "https://example.fr/offre?id=5"}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "avis.json"
            path.write_text(json.dumps(rows))
            run(path=path)
        self.assertEqual(JobOffer.objects.count(), 3)  # a new offer: neither a different case nor another id matched
        self.assertEqual(Feedback.objects.filter(offer__external_id__in=["a", "b"]).count(), 0)

    def test_tracking_parameters_and_the_trailing_slash_are_ignored_by_the_fallback(self):
        source = Source.objects.get(actor_source="profilculture")
        offer = make_offer(source, "a", url="https://example.fr/offre?id=5")
        rows = [{**json.loads(FIXTURE.read_text())[2], "url": "https://example.fr/offre/?id=5&utm_source=mail"}]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "avis.json"
            path.write_text(json.dumps(rows))
            run(path=path)
        self.assertEqual(JobOffer.objects.count(), 1)
        self.assertTrue(Feedback.objects.filter(offer=offer).exists())

    def test_the_notes_it_writes_are_marked_imported(self):
        run()
        self.assertEqual(Score.objects.filter(imported=True).count(), 3)

    def test_unknown_account_is_an_error(self):
        with self.assertRaises(CommandError):
            run(email="absente@example.fr")
        self.assertEqual(JobOffer.objects.count(), 0)

    def test_unreadable_file_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "avis.json"
            path.write_text("pas du json")
            with self.assertRaises(CommandError):
                run(path=path)

    def test_nothing_is_written_when_a_row_breaks_the_transaction(self):
        rows = json.loads(FIXTURE.read_text())
        rows[2]["avis"] = "peut-être"  # ignored, not fatal
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "avis.json"
            path.write_text(json.dumps(rows))
            output = run(path=path)
        self.assertEqual(JobOffer.objects.count(), 2)
        self.assertIn("1 ligne ignorée", output)

    def test_another_account_gets_nothing(self):
        other = User.objects.create_user("paul@example.fr")
        run()
        self.assertFalse(Feedback.objects.filter(user=other).exists())
        self.assertFalse(Score.objects.filter(user=other).exists())


@override_settings(STORAGES=PLAIN_STATIC)
class MesOffresTests(TestCase):
    def test_mes_offres_lists_the_imported_offers_without_any_score(self):
        user = make_finished_profile(EMAIL).user
        run()
        self.client.force_login(user)
        response = self.client.get("/mes-offres/?avis=no")
        html = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("Médiation culturelle", html)
        self.assertNotIn("sur 10", html)
        self.assertNotIn("gauge", html)


class IdempotenceTests(ImportTestCase):
    def test_second_run_creates_nothing(self):
        run()
        counts = (JobOffer.objects.count(), Feedback.objects.count(), Score.objects.count(),
                  Application.objects.count())
        output = run()
        self.assertEqual(counts, (JobOffer.objects.count(), Feedback.objects.count(), Score.objects.count(),
                                  Application.objects.count()))
        self.assertIn("0 avis à créer", output)

    def test_feedback_given_in_the_site_is_never_overwritten(self):
        source = Source.objects.get(actor_source="profilculture")
        offer = make_offer(source, "a", url="https://example.fr/jobs/103")
        Feedback.objects.create(user=self.user, offer=offer, verdict="yes")
        run()
        self.assertEqual(list(Feedback.objects.filter(offer=offer).values_list("verdict", flat=True)), ["yes"])

    def test_a_cancelled_verdict_is_not_brought_back(self):
        source = Source.objects.get(actor_source="profilculture")
        offer = make_offer(source, "a", url="https://example.fr/jobs/103")
        Feedback.objects.create(user=self.user, offer=offer, verdict="no", cancelled=True)
        run()
        self.assertEqual(Feedback.objects.filter(offer=offer).count(), 1)
        self.assertIsNone(Feedback.objects.current_verdict(self.user, offer))

    def test_existing_application_is_kept(self):
        run()
        offer = JobOffer.objects.get(external_id="v0:101")
        Application.objects.filter(offer=offer).update(status="interview", note="Rappelée")
        run()
        application = Application.objects.get(offer=offer)
        self.assertEqual((application.status, application.note), ("interview", "Rappelée"))

    def test_same_url_twice_in_the_file_makes_one_offer(self):
        rows = json.loads(FIXTURE.read_text())
        rows.append({**rows[1], "v0_id": 999, "url": rows[1]["url"].rstrip("/")})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "avis.json"
            path.write_text(json.dumps(rows))
            run(path=path)
        self.assertEqual(JobOffer.objects.count(), 3)
        self.assertEqual(Feedback.objects.count(), 3)


class DryRunTests(ImportTestCase):
    def test_dry_run_writes_nothing_and_counts(self):
        Source.objects.get(actor_source="profilculture")
        make_offer(Source.objects.get(actor_source="profilculture"), "a", url="https://example.fr/jobs/103")
        before = Source.objects.count()
        output = run("--dry-run")
        self.assertEqual((JobOffer.objects.count(), Feedback.objects.count(), Score.objects.count(),
                          Application.objects.count(), Source.objects.count()), (1, 0, 0, 0, before))
        self.assertIn("--dry-run", output)
        self.assertIn("1 offre déjà en base", output)
        self.assertIn("2 offres à créer", output)
        self.assertIn("3 avis à créer", output)
        self.assertIn("1 candidature à créer", output)


class RetentionAndSelectionTests(ImportTestCase):
    """Rules 2 and 3 of the brief: imported offers reach nobody's selection and survive the purge."""

    def setUp(self):
        super().setUp()
        self.other = make_profile("paul@example.fr", domains=["E", "K", "L"])
        self.now = timezone.now()
        rows = json.loads(FIXTURE.read_text())
        rows[0]["first_seen"] = (self.now - datetime.timedelta(hours=3)).isoformat()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "avis.json"
        self.path.write_text(json.dumps(rows))
        run(path=self.path)

    def test_imported_offers_never_enter_the_selection_of_another_profile(self):
        window = datetime.timedelta(days=7)
        self.assertEqual(JobOffer.objects.filter(external_id="v0:101").count(), 1)
        self.assertEqual(list(candidates(self.other, self.now, window, 40)), [])
        self.assertEqual(list(offers_to_summarize(self.now, profiles=[self.other])), [])
        self.assertEqual(list(deck.deck(self.other.user, self.now)), [])
        # Control: only the expiry keeps the offer out.
        JobOffer.objects.filter(external_id="v0:101").update(expires_at=None)
        self.assertEqual([offer.external_id for offer in candidates(self.other, self.now, window, 40)], ["v0:101"])
        self.assertEqual([offer.external_id for offer in offers_to_summarize(self.now, profiles=[self.other])], [])

    def test_imported_offers_survive_the_purge_and_the_early_purge(self):
        later = self.now + datetime.timedelta(days=200)
        counts = JobOffer.objects.purge(later)
        self.assertEqual(counts.deleted, 0)
        self.assertEqual(counts.kept, 3)
        self.assertEqual(purge_unmatched(later), 0)
        self.assertEqual(JobOffer.objects.count(), 3)

    def test_the_account_sees_its_offers_in_mes_offres_but_not_in_its_deck_nor_its_mail(self):
        verdicts = {score.offer.external_id: score.verdict for score in deck.judged(self.user)}
        self.assertEqual(verdicts, {"v0:101": "yes", "v0:102": "no", "v0:103": "maybe"})
        self.assertEqual(list(deck.deck(self.user, self.now)), [])
        self.assertTrue(all(score.sent_on is not None for score in Score.objects.filter(user=self.user)))

    def test_the_scoring_examples_come_from_the_imported_verdicts(self):
        self.assertEqual({verdict for verdict, _ in scoring._examples(self.user)}, {"yes", "no", "maybe"})
