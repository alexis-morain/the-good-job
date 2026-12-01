"""Each night (step 10), before the scoring: run the actor locally on the sources the active profiles can use
(plans/2026-12-01-collecte-essentielle.md), import its dataset into JobOffer, read its RUN_STATS record and print the
report (the design plan)."""
import argparse
import time

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from jobs import collect, scraper, vocabulary
from matching.selection import active_profiles
from supervision.redaction import redact_text


MIN_SECONDS = 300  # a pass with less time left before the night's deadline does not start


def clock():
    """Monotonic seconds; a function of its own so the tests can move it."""
    return time.monotonic()


class Command(BaseCommand):
    help = ("Lance l’actor en local sur les sources utiles aux profils actifs, importe les offres de son run et écrit "
            "le rapport.")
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

    def plans(self, requested, posted_within_days, mode):
        """The actor runs of the night, as (sources, actor input) pairs, after printing which sources run, which are
        skipped and why, and the size of the vocabulary (plan of 01/12, decisions 2, 3, 5 and 12; never the words
        themselves, they come from the profiles and the report goes out in alert mails). WTTJ has its own command.

        Two runs, the niche sources first (small, and what they read is worth the most to the people of their domain):
        the sources of the domains of the profiles, read whole, then the general sources, which keep the jobs whose
        title holds a word of the profiles (the actor has one list of title keywords per run)."""
        requested = [source for source in requested if source.actor_source != collect.WTTJ]
        if not requested:
            raise CommandError("Aucune source de l’actor active : rien à lui demander.")
        profiles = list(active_profiles())
        useful, skipped = collect.useful_sources(requested, profiles)
        if not profiles:
            self.stdout.write("Aucun profil actif : aucune collecte.")
            return []
        niche = [source for source in useful if source.domains]
        general = [source for source in useful if not source.domains]
        words = vocabulary.vocabulary(profiles) if general else []
        if general and not words:
            skipped.update({source.actor_source: "aucun mot dans les profils actifs (postes, métiers de leurs domaines)"
                            for source in general})
            general = []
        runs = []
        for part, filtered, label in ((niche, False, "sources de niche, sans filtre de titre"),
                                      (general, True, "sources générales, filtrées par le vocabulaire des profils")):
            if not part:
                continue
            keys = [source.actor_source for source in part]
            try:
                actor_input = scraper.build_input(keys, posted_within_days, mode=mode,
                                                  title_keywords=words if filtered else None)
            except ValueError:  # every key left out below
                actor_input = {"sources": []}
            # build_input leaves out a source it cannot run (ats without boards, LBA without its key): not requested.
            asked = [source for source in part if source.actor_source in actor_input["sources"]]
            skipped.update({source.actor_source: "sa clé ou sa liste d’entreprises manque" for source in part
                            if source not in asked})
            if asked:
                runs.append((asked, actor_input, label))
        self.write_header(runs, skipped, len(words))
        return [(asked, actor_input, label) for asked, actor_input, label in runs]

    def write_header(self, runs, skipped, word_count):
        """The head of the report: the sources run, the sources skipped and why, the size of the vocabulary."""
        launched = sorted(source.actor_source for asked, _, _ in runs for source in asked)
        self.stdout.write(f"Sources lancées ({len(launched)}) : {', '.join(launched) or 'aucune'}.")
        if skipped:
            self.stdout.write(f"Sources sautées ({len(skipped)}) : "
                              + " ; ".join(f"{key} ({skipped[key]})" for key in sorted(skipped)) + ".")
        if word_count:
            self.stdout.write(f"Vocabulaire du titre : {word_count} mots (jamais listés ici).")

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
        for number, (requested, actor_input, label) in enumerate(passes, start=1):
            if len(passes) > 1:
                self.stdout.write(f"=== Passage {number} sur {len(passes)} : {label} (plafond "
                                  f"{actor_input['maxResultsPerSource']} par source) ===")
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
