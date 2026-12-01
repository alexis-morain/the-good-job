from django.test import SimpleTestCase

from accounts.models import Profile
from onboarding import flow

SLUGS = ["recherche", "lieu", "conditions", "missions", "metiers", "preferences", "mots", "cv", "synthese"]


def profile_at(slug, career_change=False, jobs=None):
    preferences = {"version": 1, "jobs": jobs} if jobs else {"version": 1}
    return Profile(onboarding_step=slug, career_change=career_change, weighted_preferences=preferences)


class FlowTests(SimpleTestCase):
    def test_screen_order_and_blocks(self):
        self.assertEqual([step.slug for step in flow.STEPS], SLUGS)
        self.assertIsNone(flow.STEPS[0].block)
        self.assertEqual([step.block.slug for step in flow.STEPS[1:-1]],
                         ["exclude"] * 3 + ["prefer"] * 2 + ["words"] * 2)
        self.assertIsNone(flow.STEPS[-1].block)  # the summary, outside the blocks

    def test_blocks_are_described_once(self):
        self.assertEqual([(b.slug, b.name, b.tone) for b in flow.BLOCKS], [
            ("exclude", "Ce que vous excluez", "pink"),
            ("prefer", "Ce que vous préférez", "blue"),
            ("words", "En vos mots", "yellow"),
        ])

    def test_only_the_exclusions_carry_the_counter(self):
        self.assertEqual([block.has_counter for block in flow.BLOCKS], [True, False, False])

    def test_next_step_follows_the_last_validated_screen(self):
        self.assertEqual(flow.next_step(profile_at("")).slug, "recherche")
        self.assertEqual(flow.next_step(profile_at("recherche")).slug, "lieu")
        self.assertEqual(flow.next_step(profile_at("lieu")).slug, "conditions")
        self.assertEqual(flow.next_step(profile_at("conditions")).slug, "preferences")
        self.assertEqual(flow.next_step(profile_at("preferences")).slug, "mots")
        self.assertEqual(flow.next_step(profile_at("mots")).slug, "cv")
        self.assertEqual(flow.next_step(profile_at("cv")).slug, "synthese")
        self.assertIsNone(flow.next_step(profile_at("synthese")))

    def test_unknown_saved_step_starts_over(self):
        self.assertEqual(flow.next_step(profile_at("ancien-ecran")).slug, "recherche")

    def test_a_removed_screen_resumes_at_the_screen_that_replaced_it(self):
        """Plan of 01/12, D4: nobody is sent back further than the screen that took over the question."""
        for old, new in (("contrats", "conditions"), ("temps", "conditions"), ("remuneration", "conditions"),
                         ("valeurs", "preferences"), ("structures", "preferences"), ("experience", "preferences"),
                         ("mots-cles", "recherche")):
            with self.subTest(old=old):
                profile = profile_at(old)
                self.assertEqual(flow.REPLACED[old], new)
                self.assertEqual(flow.next_step(profile).slug, new)
                self.assertTrue(flow.can_open(profile, new))
                self.assertIsNone(flow.get_step(old))

    def test_a_removed_screen_keeps_the_screens_before_its_replacement_validated(self):
        profile = profile_at("structures")
        self.assertEqual([step.slug for step in flow.validated_steps(profile)], ["recherche", "lieu", "conditions"])
        self.assertTrue(flow.is_further("preferences", profile))
        self.assertFalse(flow.is_further("conditions", profile))

    def test_previous_step(self):
        self.assertIsNone(flow.previous_step("recherche", profile_at("")))
        self.assertEqual(flow.previous_step("lieu", profile_at("")).slug, "recherche")
        self.assertEqual(flow.previous_step("preferences", profile_at("")).slug, "conditions")

    def test_the_jobs_screen_only_for_accounts_with_job_chips(self):
        """The chips of « Les métiers que vous visez » left the questionnaire (plan of 26/10, 3.1): the screen stays
        for the accounts that picked some before, until they remove them."""
        typed = profile_at("conditions", jobs=[{"custom": "Comptable"}])
        self.assertEqual(flow.next_step(typed).slug, "preferences")
        self.assertFalse(flow.can_open(typed, "metiers"))
        self.assertTrue(flow.can_open(typed, "preferences"))
        self.assertEqual(flow.previous_step("preferences", typed).slug, "conditions")
        self.assertEqual(flow.following_step("conditions", typed).slug, "preferences")
        chips = profile_at("conditions", jobs=["mediation", {"custom": "Comptable"}])
        self.assertEqual(flow.next_step(chips).slug, "metiers")
        self.assertFalse(flow.can_open(chips, "preferences"))
        self.assertEqual(flow.previous_step("preferences", chips).slug, "metiers")
        self.assertEqual(flow.following_step("conditions", chips).slug, "metiers")
        self.assertEqual([step.slug for step in flow.block_steps(flow.PREFER, typed)], ["preferences"])
        self.assertEqual([step.slug for step in flow.block_steps(flow.PREFER, chips)], ["metiers", "preferences"])

    def test_can_open_validated_screens_and_the_next_one(self):
        profile = profile_at("lieu")
        for slug in ("recherche", "lieu", "conditions"):
            self.assertTrue(flow.can_open(profile, slug), slug)
        for slug in ("preferences", "mots"):
            self.assertFalse(flow.can_open(profile, slug), slug)
        self.assertTrue(flow.can_open(profile_at(""), "recherche"))
        self.assertFalse(flow.can_open(profile_at(""), "lieu"))

    def test_minutes_left_counts_the_current_screen_and_rounds_up(self):
        profile = profile_at("")
        total = sum(step.seconds for step in flow.STEPS if step.slug not in ("metiers", "missions"))
        self.assertEqual(flow.minutes_left("recherche", profile), -(-total // 60))
        self.assertEqual(flow.minutes_left("recherche", profile_at("", jobs=["mediation"])),
                         -(-(total + 30) // 60))
        last = flow.STEPS[-1].seconds
        self.assertEqual(flow.minutes_left("synthese", profile), -(-last // 60))
        self.assertEqual(flow.minutes_left("mots", profile), 2)

    def test_the_whole_questionnaire_is_announced_at_four_minutes_with_or_without_the_cv(self):
        profile = profile_at("")
        self.assertEqual(flow.minutes_left("recherche", profile), 4)
        without_cv = sum(step.seconds for step in flow.STEPS if step.slug not in ("metiers", "missions", "cv"))
        self.assertEqual(-(-without_cv // 60), 4)

    def test_time_of_each_screen(self):
        self.assertEqual({step.slug: step.seconds for step in flow.STEPS},
                         {"recherche": 45, "lieu": 35, "conditions": 40, "missions": 20, "metiers": 30,
                          "preferences": 25, "mots": 45, "cv": 20, "synthese": 30})

    def test_the_missions_screen_only_for_missions(self):
        for kind, asked in ((None, False), ("job", False), ("mission", True), ("both", True)):
            profile = profile_at("conditions")
            profile.hard_criteria = {"version": 1, **({"offer_kind": kind} if kind else {})}
            with self.subTest(kind=kind):
                self.assertEqual(flow.next_step(profile).slug, "missions" if asked else "preferences")

    def test_time_left_text(self):
        profile = profile_at("")
        self.assertEqual(flow.time_left_text("synthese", profile), "Moins d’une minute")
        self.assertEqual(flow.time_left_text("cv", profile), "Moins d’une minute")
        self.assertEqual(flow.time_left_text("mots", profile), "Encore 2 minutes environ")
        self.assertEqual(flow.time_left_text("recherche", profile), "Encore 4 minutes environ")

    def test_blocks_end_where_the_next_begins(self):
        """For a person who is asked the missions screen, the pink block ends there; otherwise at the conditions."""
        def ends(profile):
            return [step.slug for step in flow.STEPS
                    if step.form_class.applies(profile) and flow.ends_block(step, profile)]

        self.assertEqual(ends(profile_at("")), ["conditions", "preferences", "cv"])
        missions = profile_at("")
        missions.hard_criteria = {"version": 1, "offer_kind": "mission"}
        self.assertEqual(ends(missions), ["missions", "preferences", "cv"])

    def test_a_block_is_done_once_its_last_asked_screen_is_validated(self):
        self.assertTrue(flow.block_done(flow.EXCLUDE, profile_at("conditions")))
        self.assertFalse(flow.block_done(flow.EXCLUDE, profile_at("lieu")))
        missions = profile_at("conditions")
        missions.hard_criteria = {"version": 1, "offer_kind": "both"}
        self.assertFalse(flow.block_done(flow.EXCLUDE, missions))
        missions.onboarding_step = "missions"
        self.assertTrue(flow.block_done(flow.EXCLUDE, missions))

    def test_career_change_rewords_the_jobs_screen_only(self):
        metiers = flow.get_step("metiers")
        self.assertEqual(flow.wording(metiers, profile_at("")), (metiers.title, metiers.why))
        title, why = flow.wording(metiers, profile_at("", career_change=True))
        self.assertEqual(title, "Les métiers qui vous attirent, même sans expérience directe")
        self.assertNotIn("exploration", why)
        preferences = flow.get_step("preferences")
        self.assertEqual(flow.wording(preferences, profile_at("", career_change=True)),
                         (preferences.title, preferences.why))

    def test_first_missing_reads_each_screen_in_its_own_store(self):
        criteria = {"version": 1, "offer_kind": "job",
                    **{key: {} for key in ("location", "contracts", "pay", "hours")}}
        profile = Profile(onboarding_step="mots", hard_criteria=criteria, domains=["E"],
                          weighted_preferences={"version": 1, "jobs": ["mediation"]})
        self.assertEqual(flow.first_missing(profile).slug, "preferences")
        profile.weighted_preferences["structures"] = []
        self.assertIsNone(flow.first_missing(profile))

    def test_the_conditions_are_missing_when_one_of_their_answers_is_gone(self):
        base = {"version": 1, "offer_kind": "job", "location": {}, "contracts": {}, "pay": {}, "hours": {}}
        for gone in ("contracts", "pay", "hours"):
            with self.subTest(gone=gone):
                criteria = {key: value for key, value in base.items() if key != gone}
                profile = Profile(onboarding_step="conditions", hard_criteria=criteria, domains=["E"])
                self.assertEqual(flow.first_missing(profile).slug, "conditions")

    def test_an_old_account_without_the_experience_answer_is_not_sent_back(self):
        """The screen of the years of experience is gone: neither its absence nor its presence is read."""
        criteria = {"version": 1, "offer_kind": "job", "location": {}, "contracts": {}, "pay": {}, "hours": {}}
        profile = Profile(onboarding_step="mots", hard_criteria=criteria, domains=["E"],
                          weighted_preferences={"version": 1, "structures": []})
        self.assertIsNone(flow.first_missing(profile))

    def test_the_search_screen_is_missing_without_domains_or_offer_kind(self):
        for domains, criteria in (([], {"version": 1, "offer_kind": "job"}), (["E"], {"version": 1})):
            with self.subTest(domains=domains, criteria=criteria):
                profile = Profile(onboarding_step="lieu", domains=domains, hard_criteria=criteria)
                self.assertEqual(flow.first_missing(profile).slug, "recherche")
                self.assertTrue(flow.rewind(profile))
                self.assertEqual(profile.onboarding_step, "")
