"""Each night, after `collecte_wttj`, and alone on weekends: the big general sources read again by title keywords of
the active profiles, under a high cap (plan of 29/11). The broad pass reads them under a low cap and loses what
follows it; this one asks the sites for the jobs people actually look for."""
from django.conf import settings

from jobs import collect, scraper
from jobs.actor_sources import TARGETED_SOURCES
from jobs.management.commands import collecte
from matching.selection import active_profiles


class Command(collecte.Command):
    help = ("Lance l’actor sur les grosses sources généralistes, filtrées par les mots du titre des profils actifs "
            "(postes tapés, mots-clés exigés, métiers proches).")
    split_targeted = False
    timeout_setting = "SCRAPER_TARGETED_TIMEOUT_S"

    def plan(self, requested, posted_within_days, mode):
        requested = [source for source in requested if source.actor_source in TARGETED_SOURCES]
        if not requested:
            self.stdout.write("Aucune des sources ciblées n’est active : pas de run ciblé.")
            return None
        words = collect.title_keywords(active_profiles())
        if not words:
            self.stdout.write("Aucun mot dans les profils actifs (poste tapé ou mot-clé exigé) : pas de run ciblé.")
            return None
        self.stdout.write(f"Mots du titre ({len(words)}) : {', '.join(words)}.")
        actor_input = scraper.build_input([source.actor_source for source in requested], posted_within_days,
                                          mode=mode, title_keywords=words,
                                          max_results=settings.SCRAPER_TARGETED_MAX_RESULTS)
        # build_input leaves out a source it cannot run (ats without boards, LBA without its key): not requested.
        return [source for source in requested if source.actor_source in actor_input["sources"]], actor_input
