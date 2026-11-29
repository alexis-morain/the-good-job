"""`manage.py collecte` (the design plan, the design plan), with the fake
actor run by the real subprocess: no network."""
import json
from collections import Counter
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from jobs import collect, scraper
from jobs.actor_sources import ACTOR_SOURCES
from jobs.models import JobOffer, Source
from jobs.test_scraper import FakeActorMixin, run_stats_record, stats_line
from jobs.testing import make_offer

FIXTURE = Path(__file__).parent / "fixtures" / "actor" / "dataset-sample.json"
ITEMS = json.loads(FIXTURE.read_text())
ABSENT = object()
# Not in the night's actor run: wttj has its own, la_bonne_alternance needs LBA_API_TOKEN (unset in the tests).
UNASKED = {"wttj", "la_bonne_alternance"}


def night_record():
    """The actor's record for the fixture: meteojob broken, taleez quiet (nothing new), the other empty sources
    blind (nothing seen at all)."""
    pushed = Counter(item["source"] for item in ITEMS)
    lines = {key: stats_line(pushed=pushed[key], filtered=0, dupes=0, cross_dupes=0, already_seen=0)
             for key in sorted(source.key for source in ACTOR_SOURCES)}
    lines["meteojob"] = stats_line(failed="HTTP 503", pushed=0, filtered=0, dupes=0, cross_dupes=0, already_seen=0)
    lines["taleez"]["already_seen"] = 12
    return run_stats_record(**lines)


# One actor run: the split of the big sources under a lower cap has its own tests (SplitPassesTests).
SINGLE_RUN = override_settings(SCRAPER_MAX_RESULTS_PER_SOURCE=1000, SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES=1000)


@SINGLE_RUN
class CollecteCommandTests(FakeActorMixin, TestCase):
    def setUp(self):
        super().setUp()
        # A list of ATS boards of the test's own: `ats` is asked for whatever jobs/data holds today.
        boards = self.storage / "ats-france.txt"
        boards.write_text("greenhouse:exemple\n")
        patcher = mock.patch.object(scraper, "ATS_BOARDS", boards)
        patcher.start()
        self.addCleanup(patcher.stop)

    def night(self, items=ITEMS, exit=0, args=(), run_stats=None, **behaviour):
        """Run the command on a night of the fake actor; (output, input the actor received, error or None).
        RUN_STATS is night_record() unless `run_stats` gives another record, raw text, or ABSENT."""
        run_stats = night_record() if run_stats is None else run_stats
        self.behave(items=items, exit=exit, **behaviour, **({} if run_stats is ABSENT else {"run_stats": run_stats}))
        out = StringIO()
        error = None
        try:
            call_command("collecte", *args, stdout=out)
        except CommandError as raised:
            error = raised
        actor_input = self.seen_by_actor("input") if (self.storage / "fake-input.json").exists() else None
        return out.getvalue(), actor_input, error

    def sources(self):
        return {source.actor_source: source for source in Source.objects.exclude(actor_source="")}

    def assertUntouched(self):
        self.assertFalse(Source.objects.filter(last_run_at__isnull=False).exists())
        self.assertFalse(Source.objects.exclude(empty_runs=0).exists())

    def test_night_run_imports_the_dataset(self):
        output, actor_input, error = self.night()
        self.assertIsNone(error)
        self.assertEqual(JobOffer.objects.count(), 19)
        # No LBA_API_TOKEN in the tests: la_bonne_alternance is left out, and not counted as requested.
        self.assertEqual(actor_input["sources"], sorted(source.key for source in ACTOR_SOURCES if source.key not in UNASKED))
        self.assertEqual((actor_input["mode"], actor_input["registryKey"]), ("new-only", "tri-offres"))
        self.assertNotIn("postedWithinDays", actor_input)
        self.assertIn(f"Actor lancé sur {len(ACTOR_SOURCES) - 2} sources, attente de sa fin.", output)

    def test_sources_tracked_from_the_actor_lines(self):
        self.night()
        sources = self.sources()
        # wttj has its own run (collecte_wttj); la_bonne_alternance is left out without its key.
        self.assertTrue(all(source.last_run_at for key, source in sources.items() if key not in UNASKED))
        self.assertIsNone(sources["wttj"].last_run_at)
        self.assertIsNone(sources["la_bonne_alternance"].last_run_at)
        runs = {key: source.empty_runs for key, source in sources.items()}
        # meteojob broke (HTTP 503); codeur and the like answered with nothing, which is not a breakage.
        self.assertEqual((runs["taleez"], runs["meteojob"], runs["codeur"]), (0, 1, 0))
        self.assertEqual(sources["codeur"].silent_runs, 1)
        self.assertEqual(sources["meteojob"].state, Source.State.ACTIVE)

    def test_second_empty_night_turns_failing_and_a_sound_night_brings_it_back(self):
        Source.objects.filter(actor_source="meteojob").update(empty_runs=1)
        Source.objects.filter(actor_source="taleez").update(empty_runs=3, state=Source.State.FAILING)
        output, _, _ = self.night()
        sources = self.sources()
        self.assertEqual((sources["meteojob"].empty_runs, sources["meteojob"].state), (2, Source.State.FAILING))
        self.assertEqual((sources["taleez"].empty_runs, sources["taleez"].state), (0, Source.State.ACTIVE))
        self.assertIn("Passent « En échec » (deux nuits en panne ou sans rien voir) : meteojob.", output)

    def test_disabled_source_neither_asked_nor_imported(self):
        Source.objects.filter(actor_source="hellowork").update(state=Source.State.DISABLED, empty_runs=4)
        output, actor_input, _ = self.night()
        self.assertNotIn("hellowork", actor_input["sources"])
        self.assertEqual(len(actor_input["sources"]), len(ACTOR_SOURCES) - 3)  # and wttj, la_bonne_alternance
        self.assertFalse(JobOffer.objects.filter(source__actor_source="hellowork").exists())
        self.assertEqual(JobOffer.objects.count(), 14)
        hellowork = self.sources()["hellowork"]
        self.assertEqual((hellowork.empty_runs, hellowork.last_run_at), (4, None))
        self.assertIn("hellowork (HelloWork) : 0 lue, 0 nouvelle, 0 déjà connue, 5 écartées "
                      "(source désactivée : 5)",
                      output)

    def test_no_active_source(self):
        Source.objects.update(state=Source.State.DISABLED)
        output, actor_input, error = self.night()
        self.assertIn("Aucune source de l’actor active", str(error))
        self.assertIsNone(actor_input)

    def test_dry_run_writes_nothing_but_runs_the_actor(self):
        Source.objects.filter(actor_source="meteojob").update(empty_runs=1)
        before = list(Source.objects.order_by("pk").values_list("empty_runs", "state", "last_run_at"))
        output, actor_input, error = self.night(args=["--dry-run"])
        self.assertIsNone(error)
        self.assertIsNotNone(actor_input)
        self.assertEqual(JobOffer.objects.count(), 0)
        self.assertEqual(list(Source.objects.order_by("pk").values_list("empty_runs", "state", "last_run_at")),
                         before)
        self.assertIn("essai à blanc, rien n’est écrit", output)
        self.assertIn("Passeraient « En échec »", output)
        self.assertIn("collecte : 19 lues, 19 nouvelles", output)
        self.assertNotIn("Aucune offre nouvelle", output)

    def test_second_night_on_the_same_offers(self):
        self.night()
        output, _, _ = self.night()
        self.assertEqual(JobOffer.objects.count(), 19)
        self.assertIn("collecte : 19 lues, 0 nouvelle, 19 déjà connues", output)

    def test_measurement_options(self):
        _, actor_input, _ = self.night(args=["--posted-within-days", "7", "--all-jobs"])
        self.assertEqual((actor_input["postedWithinDays"], actor_input["mode"]), (7, "all"))

    def test_failed_run_imports_exits_non_zero_and_tracks_nothing(self):
        output, _, error = self.night(exit=1)
        self.assertIn("l’actor a fini en FAILED", str(error))
        self.assertEqual(JobOffer.objects.count(), 19)
        self.assertUntouched()
        self.assertIn("Actor lancé en local : FAILED", output)
        self.assertRegex(output, r"code de sortie 1, pic mémoire \d+ Mo\.")
        self.assertIn("collecte : 19 lues", output)

    def test_killed_run_names_the_memory(self):
        output, _, error = self.night(kill=True)
        self.assertIn("l’actor a été tué par le système (SIGKILL : mémoire du conteneur", str(error))
        self.assertEqual(JobOffer.objects.count(), 19)
        self.assertRegex(output, r"code de sortie -9, pic mémoire \d+ Mo\.")

    @override_settings(SCRAPER_TIMEOUT_S=1)
    def test_timed_out_run_imports_what_was_pushed_and_tracks_nothing(self):
        output, _, error = self.night(sleep=30)
        self.assertIn("l’actor a fini en TIMED-OUT", str(error))
        self.assertEqual(JobOffer.objects.count(), 19)
        self.assertUntouched()
        self.assertRegex(output, r"Actor lancé en local : TIMED-OUT, 1 s, tué à son délai, pic mémoire \d+ Mo\.")

    def test_actor_that_cannot_start(self):
        broken = self.storage / "not-executable"
        broken.write_text("")  # present, so the actor counts as installed, but the system refuses to run it
        with override_settings(SCRAPER_PYTHON=str(broken)):
            _, _, error = self.night()
        self.assertIn("Actor impossible à lancer", str(error))
        self.assertEqual(JobOffer.objects.count(), 0)
        self.assertUntouched()

    def test_actor_not_installed_stops_before_any_work(self):
        message = ("Le collecteur d’offres (actor) n’est pas installé : lancez scripts/fetch_actor.sh puis "
                   "reconstruisez l’image.")
        for changes in ({"SCRAPER_PYTHON": str(self.storage / "no-python")},
                        {"SCRAPER_DIR": self.storage / "no-actor"}):
            with self.subTest(changes=changes), override_settings(**changes):
                output, actor_input, error = self.night()
                self.assertEqual(str(error), message)
                self.assertIsNone(actor_input)  # the actor never ran
                self.assertEqual(output, "")
                self.assertEqual(JobOffer.objects.count(), 0)
                self.assertUntouched()
                self.assertFalse((self.storage / "actor.log").exists())

    def test_succeeded_run_without_offer_exits_zero_with_a_warning(self):
        output, _, error = self.night(items=[])
        self.assertIsNone(error)
        self.assertIn("  Aucune offre nouvelle cette nuit.", output)
        self.assertIn("0 élément dans le dataset", output)

    def test_items_not_objects_or_unreadable_are_reported(self):
        output, _, error = self.night(items=ITEMS + ["texte", 12, {"__raw__": "{pas du json"}])
        self.assertIsNone(error)
        self.assertIn("23 éléments dans le dataset : 19 offres lues (19 nouvelles, 0 déjà connue), 4 écartées "
                      "(VIE ou VIA : 1, pas un objet : 2, illisible : 1).", output)

    def test_actor_log_stays_out_of_the_report(self):
        output, _, _ = self.night()
        self.assertNotIn("fake actor", output)
        self.assertIn("fake actor: started", (self.storage / "actor.log").read_text())

    def test_report_on_the_fixture(self):
        make_offer(Source.objects.get(actor_source="wttj"), "older", title="Comptable H/F",
                   employer="Cabinet Exemple", match_key="comptable h f|cabinet exemple|34172", rome_code="M1203")
        output, _, _ = self.night()
        for heading in ("1. Run", "2. Par source", "3. Codes ROME", "4. Doublons", "5. Sur 7 jours"):
            self.assertIn(f"\n{heading}", output)
        self.assertRegex(output, r"  Actor lancé en local : SUCCEEDED, \d+ s, code de sortie 0, pic mémoire \d+ Mo\.")
        self.assertIn("20 éléments dans le dataset : 19 offres lues (19 nouvelles, 0 déjà connue), 1 écartée "
                      "(VIE ou VIA : 1).", output)
        self.assertIn("  Lignes de l’actor : enregistrement RUN_STATS du run.", output)
        # Not asked for in this run: its items are imported, without a line of the actor.
        self.assertIn("wttj (Welcome to the Jungle) : 5 lues, 5 nouvelles, 0 déjà connue, 1 écartée "
                      "(VIE ou VIA : 1)\n", output)
        self.assertIn("meteojob (Meteojob) : 0 lue, 0 nouvelle, 0 déjà connue, 0 écartée ; actor : en panne : "
                      "HTTP 503", output)
        self.assertIn("taleez (Taleez) : 0 lue, 0 nouvelle, 0 déjà connue, 0 écartée ; actor : 0 poussée, "
                      "0 filtrée, 0 doublon, 0 doublon entre sources, 12 déjà vues", output)
        self.assertIn("Demandées sans offre lue : agences_livre, ats, beetween, breezy, choisir_service_public, "
                      "codeur, collective, digitalrecruiters, editis, emploi_territorial, fhf, flatchr, "
                      "freelance_informatique, join, livreshebdo, meteojob, softy, taleez, teamtailor.", output)
        self.assertIn("Ensemble : 7 sur 19 (37 %).", output)
        self.assertIn("hellowork : 3 sur 5 (60 %).", output)
        # The hellowork accountant was already on wttj.
        self.assertIn("dans le run ou sur 7 jours : 1 sur 19 (5 %).", output)
        self.assertIn("Welcome to the Jungle : 6", output)
        self.assertIn("ProfilCulture : 1", output)
        self.assertIn("Achats / Comptabilité / Gestion : 2", output)
        self.assertIn("Communication / Multimédia : 1", output)  # with K and L: the culture source of the pair
        self.assertIn("Spectacle : 1", output)
        self.assertIn("Informatique / Télécommunication : 3", output)  # Free-Work serves M18
        self.assertIn("Toutes les personnes : 10", output)
        self.assertTrue(output.rstrip().endswith(
            "collecte : 19 lues, 19 nouvelles, 0 déjà connue, 1 écartée, ROME 7 sur 19 (37 %), 1 doublon, "
            "run SUCCEEDED"))


@SINGLE_RUN
class RunStatsCommandTests(FakeActorMixin, TestCase):
    """The lines of the actor from its RUN_STATS record (spec 4.7); without it, no line and no counter moves."""

    night = CollecteCommandTests.night
    sources = CollecteCommandTests.sources

    def record(self):
        """Every source sound, but meteojob broken, profilculture stopped by its time budget, codeur with invalid
        offers only."""
        pushed = Counter(item["source"] for item in ITEMS)
        lines = {key: stats_line(pushed=pushed[key], filtered=0, dupes=0, cross_dupes=0, already_seen=3)
                 for key in sorted(source.key for source in ACTOR_SOURCES)}
        lines["meteojob"] = stats_line(failed="HTTP 503", pushed=0)
        lines["profilculture"] = stats_line(pushed=1, timed_out=True)
        lines["codeur"] = stats_line(pushed=0, filtered=0, dupes=0, cross_dupes=0, already_seen=0, invalid=2)
        return run_stats_record(**lines)

    def assertCountersUnchanged(self):
        sources = self.sources()
        self.assertTrue(all(source.last_run_at for key, source in sources.items() if key not in UNASKED))
        self.assertEqual((sources["meteojob"].empty_runs, sources["codeur"].empty_runs), (1, 0))

    def test_record_gives_the_lines(self):
        Source.objects.filter(actor_source="meteojob").update(empty_runs=1)
        output, _, error = self.night(run_stats=self.record())
        self.assertIsNone(error)
        sources = self.sources()
        self.assertEqual((sources["meteojob"].empty_runs, sources["meteojob"].state), (2, Source.State.FAILING))
        self.assertEqual(sources["profilculture"].empty_runs, 0)  # stopped by its budget, not empty
        self.assertEqual(sources["codeur"].empty_runs, 0)  # invalid offers are offers seen
        self.assertIn("\n2. Par source (offres, puis la ligne de l’actor)\n"
                      "  Lignes de l’actor : enregistrement RUN_STATS du run.\n", output)
        self.assertIn("profilculture (ProfilCulture) : 1 lue, 1 nouvelle, 0 déjà connue, 0 écartée ; actor : "
                      "1 poussée, 1 filtrée, 0 doublon, 2 doublons entre sources, 12 déjà vues, 0 invalide, "
                      "arrêtée par son budget de temps, 40 s", output)
        self.assertIn("codeur (Codeur.com) : 0 lue, 0 nouvelle, 0 déjà connue, 0 écartée ; actor : 0 poussée, "
                      "0 filtrée, 0 doublon, 0 doublon entre sources, 0 déjà vue, 2 invalides", output)
        self.assertIn("  Arrêtées par leur budget de temps : profilculture.", output)
        self.assertIn("Passent « En échec » (deux nuits en panne ou sans rien voir) : meteojob.", output)

    def test_absent_record_says_so_and_moves_no_counter(self):
        Source.objects.filter(actor_source="meteojob").update(empty_runs=1)
        output, _, error = self.night(run_stats=ABSENT)
        self.assertIsNone(error)  # the offers are in
        self.assertEqual(JobOffer.objects.count(), 19)
        self.assertIn("  Lignes de l’actor : aucune (RUN_STATS absent ou inutilisable), compteurs des sources "
                      "inchangés.", output)
        self.assertNotIn("; actor :", output)
        self.assertCountersUnchanged()

    def test_unreadable_record_says_why(self):
        Source.objects.filter(actor_source="meteojob").update(empty_runs=1)
        output, _, error = self.night(run_stats="<html>")
        self.assertIsNone(error)
        self.assertIn("  Lignes de l’actor : aucune (RUN_STATS illisible : RUN_STATS n’est pas du JSON), compteurs "
                      "des sources inchangés.", output)
        self.assertCountersUnchanged()

    def test_malformed_record_moves_no_counter(self):
        Source.objects.filter(actor_source="meteojob").update(empty_runs=1)
        for record in ({"version": 1, "sources": {"../meteojob": stats_line()}},
                       run_stats_record(wttj=stats_line(seconds=10 ** 400)),
                       run_stats_record(wttj=stats_line(pushed=10 ** 400)),
                       run_stats_record(wttj=stats_line(seconds=1e308))):
            with self.subTest(record=str(record)[:60]):
                output, _, error = self.night(run_stats=record)
                self.assertIsNone(error)
                self.assertIn("(RUN_STATS absent ou inutilisable)", output)
                self.assertTrue(output.rstrip().endswith("run SUCCEEDED"))
                self.assertCountersUnchanged()

    def test_record_of_the_previous_night_is_never_read_again(self):
        self.night(run_stats=self.record())
        output, _, _ = self.night(run_stats=ABSENT)
        self.assertIn("(RUN_STATS absent ou inutilisable)", output)

    def test_failed_run_still_reports_the_record_but_tracks_nothing(self):
        output, _, error = self.night(exit=1, run_stats=self.record())
        self.assertIn("FAILED", str(error))
        self.assertIn("Lignes de l’actor : enregistrement RUN_STATS du run.", output)
        self.assertFalse(Source.objects.filter(last_run_at__isnull=False).exists())


class TargetedWttjTests(FakeActorMixin, TestCase):
    """WTTJ leaves the general run and is read by `collecte_wttj` on the job categories of the profiles (plan of
    06/11)."""

    def run_command(self, name):
        self.behave(items=[item for item in ITEMS if item["source"] == "wttj"],
                    run_stats=run_stats_record(wttj=stats_line(pushed=6, filtered=0, dupes=0, cross_dupes=0,
                                                               already_seen=0)))
        out = StringIO()
        call_command(name, stdout=out)
        actor_input = self.seen_by_actor("input") if (self.storage / "fake-input.json").exists() else None
        return out.getvalue(), actor_input

    def test_general_run_leaves_wttj_out(self):
        _, actor_input = self.run_command("collecte")
        self.assertNotIn("wttj", actor_input["sources"])
        self.assertNotIn("titleKeywords", actor_input)

    def test_targeted_run_reads_wttj_on_the_categories_of_the_profiles(self):
        from accounts.testing import make_profile
        make_profile(domains=["E"])
        output, actor_input = self.run_command("collecte_wttj")
        self.assertEqual(actor_input["sources"], ["wttj"])
        self.assertEqual(actor_input["wttjProfessions"], ["communication-marketing-advertising-wNDg5",
                                                          "culture-arts-wOTc2"])
        self.assertNotIn("titleKeywords", actor_input)
        self.assertEqual(actor_input["registryKey"], "tri-offres")
        self.assertIn("Catégories WTTJ (2) : communication-marketing-advertising-wNDg5, culture-arts-wOTc2.", output)
        self.assertIsNotNone(Source.objects.get(actor_source="wttj").last_run_at)
        self.assertEqual(JobOffer.objects.filter(source__actor_source="wttj").count(), 5)

    def test_countries_and_english_of_the_profiles(self):
        from accounts.testing import make_profile
        location = {"cities": [], "distance": "30", "remote": "full_remote", "strict": True}
        make_profile("a@example.fr", hard_criteria={"version": 1, "location": {**location, "countries": ["GB"]}})
        make_profile("b@example.fr", hard_criteria={"version": 1, "location": {**location, "countries": ["BE", "GB"],
                                                                                "english": True}})
        output, actor_input = self.run_command("collecte_wttj")
        self.assertEqual((actor_input["countries"], actor_input["languages"]), (["FR", "BE", "GB"], ["fr", "en"]))
        self.assertIn("Pays : FR, BE, GB ; langues : fr, en.", output)

    def test_france_and_french_without_a_ticked_box(self):
        from accounts.testing import make_profile
        make_profile()
        _, actor_input = self.run_command("collecte_wttj")
        self.assertEqual((actor_input["countries"], actor_input["languages"]), (["FR"], ["fr"]))

    def test_no_active_profile_no_run(self):
        from accounts.testing import make_profile
        make_profile(onboarding_completed_at=None)
        output, actor_input = self.run_command("collecte_wttj")
        self.assertIsNone(actor_input)
        self.assertIn("aucune catégorie", output)

    def test_disabled_wttj_no_run(self):
        from accounts.testing import make_profile
        make_profile()
        Source.objects.filter(actor_source="wttj").update(state=Source.State.DISABLED)
        output, actor_input = self.run_command("collecte_wttj")
        self.assertIsNone(actor_input)
        self.assertIn("désactivée", output)


def seen_inputs(storage):
    """The input of every actor run of the test, the first first."""
    return [json.loads(line) for line in (storage / "fake-inputs.jsonl").read_text().splitlines()]


@override_settings(SCRAPER_MAX_RESULTS_PER_SOURCE=1000, SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES=300)
class SplitPassesTests(FakeActorMixin, TestCase):
    """The actor has one cap for all its sources: the six big general sources run apart under the lower cap (plan of
    29/11, point 3)."""

    def setUp(self):
        super().setUp()
        boards = self.storage / "ats-france.txt"
        boards.write_text("greenhouse:exemple\n")
        patcher = mock.patch.object(scraper, "ATS_BOARDS", boards)
        patcher.start()
        self.addCleanup(patcher.stop)

    def collect(self, *args, **behaviour):
        self.behave(run_stats=night_record(), **behaviour)
        out = StringIO()
        call_command("collecte", *args, stdout=out)
        return out.getvalue(), seen_inputs(self.storage)

    def test_two_runs_one_per_cap(self):
        output, inputs = self.collect()
        self.assertEqual(len(inputs), 2)
        heavy, light = inputs
        self.assertEqual(set(heavy["sources"]), {"hellowork", "meteojob", "eures", "beetween", "ats"})
        self.assertEqual(heavy["maxResultsPerSource"], 300)
        self.assertEqual(light["maxResultsPerSource"], 1000)
        self.assertFalse(set(light["sources"]) & set(heavy["sources"]))
        self.assertNotIn("wttj", light["sources"])
        self.assertIn("companies", heavy)
        self.assertNotIn("companies", light)  # the boards only matter to `ats`
        self.assertEqual({heavy["registryKey"], light["registryKey"]}, {"tri-offres"})
        self.assertIn("=== Passage 1 sur 2 (plafond 300 par source) ===", output)
        self.assertIn("=== Passage 2 sur 2 (plafond 1000 par source) ===", output)

    def test_every_source_is_tracked_once_whatever_the_run(self):
        self.collect()
        sources = {s.actor_source: s for s in Source.objects.exclude(actor_source="")}
        for key in ("hellowork", "eures", "taleez", "codeur"):
            self.assertIsNotNone(sources[key].last_run_at, key)

    def test_equal_caps_make_one_run(self):
        with override_settings(SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES=1000):
            _, inputs = self.collect()
        self.assertEqual(len(inputs), 1)

    def test_only_big_sources_active_one_run_under_the_low_cap(self):
        Source.objects.exclude(actor_source__in=["hellowork", "eures"]).update(state=Source.State.DISABLED)
        _, inputs = self.collect()
        self.assertEqual([(i["sources"], i["maxResultsPerSource"]) for i in inputs], [(["eures", "hellowork"], 300)])

    def test_no_big_source_active_one_run_under_the_normal_cap(self):
        Source.objects.filter(actor_source__in=["hellowork", "meteojob", "eures", "beetween", "ats"]) \
            .update(state=Source.State.DISABLED)
        _, inputs = self.collect()
        self.assertEqual([i["maxResultsPerSource"] for i in inputs], [1000])

    def test_a_failing_first_run_does_not_stop_the_second_and_the_command_fails_at_the_end(self):
        self.behave(run_stats=night_record(), exit=1)
        with self.assertRaises(CommandError) as raised:
            call_command("collecte", stdout=StringIO())
        self.assertEqual(len(seen_inputs(self.storage)), 2)
        self.assertEqual(str(raised.exception).count("FAILED"), 2)

    def test_figures_by_source_for_the_night_journal(self):
        metrics = []
        self.behave(run_stats=night_record())
        call_command("collecte", stdout=StringIO(), metrics=metrics)
        self.assertEqual(len(metrics), 2)
        self.assertEqual({run["status"] for run in metrics}, {"SUCCEEDED"})
        self.assertTrue(all(isinstance(run["peak_mb"], int) for run in metrics))
        line = metrics[0]["sources"]["hellowork"]
        self.assertEqual(set(line), {"seconds", "pushed", "already_seen", "filtered", "cap_reached"})
        self.assertEqual((line["pushed"], line["seconds"], line["cap_reached"]), (5, 40.5, False))

    def test_cap_reached_when_pushed_hits_the_cap_of_the_run(self):
        record = night_record()
        record["sources"]["hellowork"]["pushed"] = 300
        record["sources"]["codeur"]["pushed"] = 300  # under its own cap of 1000: not reached
        metrics = []
        self.behave(run_stats=record)
        call_command("collecte", stdout=StringIO(), metrics=metrics)
        reached = {key: line["cap_reached"] for run in metrics for key, line in run["sources"].items()}
        self.assertTrue(reached["hellowork"])
        self.assertFalse(reached["codeur"])


@override_settings(SCRAPER_TARGETED_MAX_RESULTS=5000)
class TargetedPassTests(FakeActorMixin, TestCase):
    """`collecte_ciblee`: the big general sources by title keywords of the active profiles (plan of 29/11, point 2)."""

    def setUp(self):
        super().setUp()
        boards = self.storage / "ats-france.txt"
        boards.write_text("greenhouse:exemple\n")
        patcher = mock.patch.object(scraper, "ATS_BOARDS", boards)
        patcher.start()
        self.addCleanup(patcher.stop)

    def profile(self, email="nora@example.fr", jobs=("Comptable",), **fields):
        from accounts.testing import make_profile
        return make_profile(email, weighted_preferences={"jobs": [{"custom": job} for job in jobs]}, **fields)

    def run_command(self, *args, **behaviour):
        self.behave(items=[item for item in ITEMS if item["source"] in {"hellowork", "eures"}],
                    run_stats=night_record(), **behaviour)
        out = StringIO()
        call_command("collecte_ciblee", *args, stdout=out)
        return out.getvalue(), (seen_inputs(self.storage) if (self.storage / "fake-inputs.jsonl").exists() else [])

    def test_the_big_sources_by_the_words_of_the_profiles(self):
        self.profile(jobs=["Comptable", "Boulanger"])
        output, inputs = self.run_command()
        self.assertEqual(len(inputs), 1)
        actor_input = inputs[0]
        self.assertEqual(actor_input["sources"], ["ats", "beetween", "eures", "hellowork", "meteojob"])
        self.assertEqual(actor_input["titleKeywords"][:2], ["Comptable", "Boulanger"])
        self.assertLessEqual(len(actor_input["titleKeywords"]), 60)
        self.assertEqual(actor_input["maxResultsPerSource"], 5000)
        self.assertEqual((actor_input["registryKey"], actor_input["mode"]), (scraper.REGISTRY_KEY, "new-only"))
        self.assertIn("companies", actor_input)
        self.assertIn("Mots du titre (", output)
        self.assertIn("Actor lancé sur 5 sources", output)
        self.assertEqual(JobOffer.objects.filter(source__actor_source="hellowork").count(), 5)

    @override_settings(SCRAPER_TARGETED_MAX_RESULTS=1234)
    def test_the_cap_is_a_setting(self):
        self.profile()
        _, inputs = self.run_command()
        self.assertEqual(inputs[0]["maxResultsPerSource"], 1234)

    def test_keywords_required_by_a_profile_are_words_too(self):
        self.profile(jobs=[], hard_criteria={"version": 1, "keywords": {"include": ["Sage"], "exclude": [],
                                                                         "strict": True}})
        _, inputs = self.run_command()
        self.assertEqual(inputs[0]["titleKeywords"], ["Sage"])

    def test_no_word_no_run_and_a_clear_message(self):
        self.profile(jobs=[])
        output, inputs = self.run_command()
        self.assertEqual(inputs, [])
        self.assertIn("Aucun mot dans les profils actifs", output)
        self.assertIn("pas de run ciblé", output)

    def test_no_active_profile_no_run(self):
        self.profile(onboarding_completed_at=None)
        output, inputs = self.run_command()
        self.assertEqual(inputs, [])
        self.assertIn("Aucun mot", output)

    def test_only_the_active_big_sources_are_asked(self):
        self.profile()
        Source.objects.filter(actor_source__in=["meteojob", "beetween", "ats"]).update(state=Source.State.DISABLED)
        _, inputs = self.run_command()
        self.assertEqual(inputs[0]["sources"], ["eures", "hellowork"])
        self.assertNotIn("companies", inputs[0])

    def test_no_big_source_active_no_run(self):
        self.profile()
        Source.objects.filter(actor_source__in=["hellowork", "meteojob", "eures", "beetween", "ats",
                                                "la_bonne_alternance"]).update(state=Source.State.DISABLED)
        output, inputs = self.run_command()
        self.assertEqual(inputs, [])
        self.assertIn("Aucune des sources ciblées", output)

    def test_la_bonne_alternance_joins_with_its_key(self):
        self.profile()
        with override_settings(LBA_API_TOKEN="jeton-fictif"):
            _, inputs = self.run_command()
        self.assertIn("la_bonne_alternance", inputs[0]["sources"])

    def test_inactive_profile_words_are_not_asked(self):
        self.profile("a@example.fr", jobs=["Comptable"])
        self.profile("b@example.fr", jobs=["Boulanger"], onboarding_completed_at=None)
        _, inputs = self.run_command()
        self.assertNotIn("Boulanger", inputs[0]["titleKeywords"])

    def test_figures_for_the_night_journal(self):
        self.profile()
        metrics = []
        self.behave(items=[], run_stats=night_record())
        call_command("collecte_ciblee", stdout=StringIO(), metrics=metrics)
        self.assertEqual(len(metrics), 1)
        self.assertEqual(set(metrics[0]["sources"]), {"hellowork", "meteojob", "eures", "beetween", "ats"})

    def test_the_command_is_listed_in_the_night(self):
        from supervision import slots
        names = [step.name for step in slots.NIGHT]
        self.assertEqual(names.index("collecte_ciblee"), names.index("collecte_wttj") + 1)


class DeadlineTests(FakeActorMixin, TestCase):
    """The night gives its collections a deadline (monotonic seconds): the actor's timeout is the smaller of its
    own cap and the time left, and a pass with under 5 minutes left does not start."""

    def setUp(self):
        super().setUp()
        boards = self.storage / "ats-france.txt"
        boards.write_text("greenhouse:exemple\n")
        patcher = mock.patch.object(scraper, "ATS_BOARDS", boards)
        patcher.start()
        self.addCleanup(patcher.stop)
        from accounts.testing import make_profile
        make_profile(weighted_preferences={"jobs": [{"custom": "Comptable"}]})

    def collect(self, name, left=None, **behaviour):
        """Run `name` with `left` seconds before its deadline (none: no deadline); (output, timeouts of the runs)."""
        import time
        self.behave(items=[], run_stats=night_record(), **behaviour)
        out, options = StringIO(), {} if left is None else {"deadline": time.monotonic() + left}
        with mock.patch.object(scraper, "run", wraps=scraper.run) as run:
            call_command(name, stdout=out, **options)
        return out.getvalue(), [call.kwargs["timeout_s"] for call in run.call_args_list]

    @override_settings(SCRAPER_TIMEOUT_S=5400, SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES=1000)
    def test_without_a_deadline_the_own_cap(self):
        _, timeouts = self.collect("collecte")
        self.assertEqual(timeouts, [5400])

    @override_settings(SCRAPER_TIMEOUT_S=5400, SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES=1000)
    def test_the_time_left_when_it_is_shorter(self):
        _, timeouts = self.collect("collecte", left=1000)
        self.assertEqual(len(timeouts), 1)
        self.assertTrue(990 < timeouts[0] <= 1000)

    @override_settings(SCRAPER_TIMEOUT_S=5400, SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES=1000)
    def test_the_own_cap_when_it_is_shorter(self):
        _, timeouts = self.collect("collecte", left=100_000)
        self.assertEqual(timeouts, [5400])

    @override_settings(SCRAPER_TARGETED_TIMEOUT_S=1800, SCRAPER_TIMEOUT_S=5400)
    def test_the_targeted_pass_has_its_own_cap(self):
        _, timeouts = self.collect("collecte_ciblee")
        self.assertEqual(timeouts, [1800])
        _, timeouts = self.collect("collecte_ciblee", left=100_000)
        self.assertEqual(timeouts, [1800])
        _, timeouts = self.collect("collecte_ciblee", left=600)
        self.assertTrue(590 < timeouts[0] <= 600)

    @override_settings(SCRAPER_TIMEOUT_S=5400)
    def test_wttj_keeps_the_general_cap(self):
        _, timeouts = self.collect("collecte_wttj")
        self.assertEqual(timeouts, [5400])

    @override_settings(SCRAPER_TIMEOUT_S=5400, SCRAPER_MAX_RESULTS_PER_SOURCE=1000,
                       SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES=300)
    def test_the_two_passes_of_the_broad_collection_share_the_time(self):
        import time
        self.behave(items=[], run_stats=night_record())
        deadline = time.monotonic() + 7000
        clock = iter([time.monotonic(), time.monotonic() + 5000, time.monotonic() + 5000])
        with mock.patch.object(scraper, "run", wraps=scraper.run) as run, \
                mock.patch("jobs.management.commands.collecte.clock", lambda: next(clock)):
            call_command("collecte", stdout=StringIO(), deadline=deadline)
        timeouts = [call.kwargs["timeout_s"] for call in run.call_args_list]
        self.assertEqual(len(timeouts), 2)
        self.assertLessEqual(timeouts[0], 5400)
        self.assertLess(timeouts[1], 2100)

    def test_under_five_minutes_left_no_run_and_it_says_so(self):
        output, timeouts = self.collect("collecte_ciblee", left=299)
        self.assertEqual(timeouts, [])
        self.assertIn("moins de 5 minutes", output)
        self.assertFalse((self.storage / "fake-inputs.jsonl").exists())

    @override_settings(SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES=300, SCRAPER_MAX_RESULTS_PER_SOURCE=1000)
    def test_a_pass_left_without_time_is_skipped_the_other_still_runs(self):
        import time
        self.behave(items=[], run_stats=night_record())
        deadline = time.monotonic() + 7000
        clock = iter([time.monotonic(), time.monotonic() + 6900])
        out = StringIO()
        with mock.patch.object(scraper, "run", wraps=scraper.run) as run, \
                mock.patch("jobs.management.commands.collecte.clock", lambda: next(clock)):
            call_command("collecte", stdout=out, deadline=deadline)
        self.assertEqual(run.call_count, 1)
        self.assertIn("moins de 5 minutes", out.getvalue())

    def test_the_setting_default(self):
        from django.conf import settings
        self.assertEqual(settings.SCRAPER_TARGETED_TIMEOUT_S, 1800)
