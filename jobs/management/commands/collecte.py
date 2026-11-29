"""Each night (step 10), before the scoring: run the actor locally on the active sources, import its dataset into
JobOffer, read its RUN_STATS record and print the report (the design plan)."""
import argparse
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from jobs import collect, scraper
from jobs.actor_sources import TARGETED_SOURCES
from supervision.redaction import redact_text


MIN_SECONDS = 300  # a pass with less time left before the night's deadline does not start


def clock():
    """Monotonic seconds; a function of its own so the tests can move it."""
    return time.monotonic()


class Command(BaseCommand):
    help = "Lance l’actor en local sur les sources actives, importe les offres de son run et écrit le rapport."
    # The big general sources run apart, under a lower cap (plan of 29/11): collecte_wttj and collecte_ciblee read
    # their own sources and keep their own cap.
    split_targeted = True
    timeout_setting = "SCRAPER_TIMEOUT_S"  # the cap of one actor run of the command

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="Calcule et rapporte sans rien écrire (l’actor est quand même lancé).")
        parser.add_argument("--posted-within-days", type=int, metavar="N",
                            help="Offres publiées depuis N jours seulement (run de mesure).")
        parser.add_argument("--all-jobs", action="store_true",
                            help="Mode « all » de l’actor au lieu de « new-only » (run de mesure).")
        # Given by `nuit` only: a list the command appends the figures of each actor run to (never read from a shell).
        parser.add_argument("--metrics", default=None, help=argparse.SUPPRESS)
        # Given by `nuit` only: the monotonic clock reading (this module's `clock`) by which the actor must be done.
        parser.add_argument("--deadline", default=None, help=argparse.SUPPRESS)

    def plan(self, requested, posted_within_days, mode):
        """(sources of this run, actor input), or None for no run. WTTJ has its own run: collecte_wttj."""
        requested = [source for source in requested if source.actor_source != collect.WTTJ]
        if not requested:
            raise CommandError("Aucune source de l’actor active : rien à lui demander.")
        actor_input = scraper.build_input([source.actor_source for source in requested], posted_within_days,
                                          mode=mode)
        # build_input leaves out a source it cannot run (ats without boards, LBA without its key): not requested.
        return [source for source in requested if source.actor_source in actor_input["sources"]], actor_input

    def plans(self, requested, posted_within_days, mode):
        """The actor runs of the command, as (sources, actor input) pairs: the planned one, cut in two when the big
        general sources must read under a lower cap than the others (the actor has one cap for all its sources)."""
        planned = self.plan(requested, posted_within_days, mode)
        if planned is None:
            return []
        sources, actor_input = planned
        cap = settings.SCRAPER_BROAD_MAX_RESULTS_TARGETED_SOURCES
        if not self.split_targeted or cap == actor_input["maxResultsPerSource"]:
            return [planned]
        heavy = [source for source in sources if source.actor_source in TARGETED_SOURCES]
        light = [source for source in sources if source.actor_source not in TARGETED_SOURCES]
        if not light:
            return [(sources, {**actor_input, "maxResultsPerSource": cap})] if heavy else [planned]
        if not heavy:
            return [planned]
        passes = []
        for part, part_cap in ((heavy, cap), (light, actor_input["maxResultsPerSource"])):
            keys = [source.actor_source for source in part]
            part_input = {**actor_input, "sources": keys, "maxResultsPerSource": part_cap}
            if "ats" not in keys:
                part_input.pop("companies", None)
            passes.append((part, part_input))
        return passes

    def handle(self, *args, dry_run=False, posted_within_days=None, all_jobs=False, metrics=None, deadline=None,
               **options):
        if settings.SCRAPER_PROXY_REQUIRED and not settings.SCRAPER_PROXY_URL.strip():
            raise CommandError("SCRAPER_PROXY_URL est vide alors que SCRAPER_PROXY_REQUIRED est posé : la collecte "
                               "ne sort jamais par l’IP de la box.")
        try:
            scraper.require_installed()
        except scraper.ScraperError as error:
            raise CommandError(str(error)) from None
        sources = collect.actor_sources()
        requested = collect.requested_sources(sources)
        passes = self.plans(requested, posted_within_days, "all" if all_jobs else "new-only")
        errors = []
        for number, (requested, actor_input) in enumerate(passes, start=1):
            if len(passes) > 1:
                self.stdout.write(f"=== Passage {number} sur {len(passes)} (plafond {actor_input['maxResultsPerSource']}"
                                  f" par source) ===")
            errors += self.run_pass(requested, actor_input, sources, dry_run, metrics, deadline)
        if errors:
            raise CommandError(redact_text("Collecte incomplète : " + " ; ".join(errors)))

    def pass_timeout(self, deadline):
        """Seconds the actor may run: the cap of the command, or the time left before `deadline` when shorter; None
        when less than MIN_SECONDS is left."""
        cap = getattr(settings, self.timeout_setting)
        if deadline is None:
            return cap
        left = deadline - clock()
        return None if left < MIN_SECONDS else min(cap, left)

    def run_pass(self, requested, actor_input, sources, dry_run, metrics, deadline=None):
        """One actor run: launch, import, track the sources, print the report; the reasons to fail are returned."""
        timeout = self.pass_timeout(deadline)
        if timeout is None:
            self.stdout.write(f"Passage ignoré : moins de {MIN_SECONDS // 60} minutes avant l’heure limite des "
                              f"collectes de la nuit.")
            return []
        now = timezone.now()
        self.stdout.write(f"Actor lancé sur {len(requested)} sources, attente de sa fin.")
        try:
            run = scraper.run(actor_input, timeout_s=timeout)
        except scraper.ScraperError as error:
            return [str(error)]

        result = collect.import_items(scraper.iter_items(), sources, dry_run=dry_run)
        # The lines of the actor by source come from its RUN_STATS record; without it the sources stay as they were.
        # A failed read only costs those lines, never the import.
        stats, stats_error = None, ""
        try:
            stats = scraper.run_stats()
        except scraper.ScraperError as error:
            stats_error = str(error)
        failing = collect.track_sources(requested, run, result, now, stats=stats)
        report = collect.build_report(result, now, sources, run, requested=requested, failing=failing, stats=stats,
                                      stats_error=stats_error)
        # Text from the actor's side reaches the console, the TaskRun and the alert mails: one last mask (S18).
        self.stdout.write(redact_text("\n".join(collect.format_report(report))))
        if isinstance(metrics, list):
            metrics.append(collect.pass_metrics(run, report, actor_input))
        return collect.failures(result, run)
