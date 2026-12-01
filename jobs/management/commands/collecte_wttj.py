"""Each night, after `collecte`: WTTJ alone, on the job categories of the domains of the active profiles (plan of
06/11), and filtered by their title vocabulary (plan of 01/12, decision 7). Read whole, WTTJ stopped at 1000 offers or
30 minutes and never read the rest."""
from jobs import collect, scraper, vocabulary
from jobs.management.commands import collecte
from matching.selection import active_profiles


class Command(collecte.Command):
    help = ("Lance l’actor sur WTTJ seule, sur les catégories de métier des domaines des profils actifs, filtrée par "
            "le vocabulaire de leurs titres.")

    def plans(self, requested, posted_within_days, mode):
        requested = [source for source in requested if source.actor_source == collect.WTTJ]
        if not requested:
            self.stdout.write("WTTJ désactivée : pas de run ciblé.")
            return []
        profiles = list(active_profiles())
        professions = collect.wttj_professions(profiles)
        if not professions:
            self.stdout.write("WTTJ : aucune catégorie dans les profils actifs, pas de run ciblé.")
            return []
        countries, languages = collect.wttj_countries_and_languages(profiles)
        words = vocabulary.vocabulary(profiles)
        self.stdout.write(f"Catégories WTTJ ({len(professions)}) : {', '.join(professions)}.")
        self.stdout.write(f"Pays : {', '.join(countries)} ; langues : {', '.join(languages)}.")
        self.stdout.write(f"Vocabulaire du titre : {len(words)} mots (jamais listés ici).")
        actor_input = scraper.build_input([collect.WTTJ], posted_within_days, mode=mode, wttj_professions=professions,
                                          countries=countries, languages=languages, title_keywords=words)
        return [(requested, actor_input, "WTTJ, filtrée par le vocabulaire des profils")]
