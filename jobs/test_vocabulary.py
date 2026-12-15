"""jobs/vocabulary.py: the words of the title filter of the night's collection (plans/2026-12-01-collecte-
essentielle.md, decisions 3 and 4), and the table of word shares that cuts the common ones. The tables of these tests
are fictive."""
import gzip
import importlib.util
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from accounts.testing import make_profile
from jobs import rome_titles, vocabulary

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_title_word_share.py"


def profile(email="nora@example.fr", jobs=(), include=(), **fields):
    criteria = {"version": 1, "keywords": {"include": list(include), "exclude": [], "strict": True}} \
        if include else {"version": 1}
    fields.setdefault("hard_criteria", criteria)
    return make_profile(email, weighted_preferences={"jobs": [{"custom": job} for job in jobs]}, **fields)


class VocabularyTests(TestCase):
    SHARES = {"expert": 0.0185, "agent": 0.0562, "responsable": 0.0529, "charge": 0.03, "referencement": 0.0004,
              "communication": 0.0088, "digital": 0.0039}

    def words(self, profiles=None, shares=None, max_share=0.003, typed_max_share=0.01):
        from accounts.models import Profile
        return vocabulary.vocabulary(Profile.objects.order_by("pk") if profiles is None else profiles,
                                     self.SHARES if shares is None else shares, max_share, typed_max_share)

    def test_a_common_word_of_a_typed_job_is_cut_and_a_short_job_word_stays(self):
        profile(jobs=["Expert SEO", "Agent IA"], domains=["N"])
        words = self.words()
        self.assertIn("seo", words)
        self.assertIn("ia", words)
        self.assertNotIn("expert", words)  # 1.8 % of the titles
        self.assertNotIn("agent", words)

    def test_a_typed_job_keeps_a_word_common_in_titles_but_not_the_commonest(self):
        profile(jobs=["Responsable de la communication"], domains=["N"])
        words = self.words()
        self.assertIn("communication", words)  # 0.0088: the typed limit is 0.01
        self.assertNotIn("responsable", words)  # 0.0529

    def test_a_rome_label_does_not_bring_such_a_word_on_its_own(self):
        profile(jobs=[], domains=["E"])
        with patch.object(rome_titles, "labels", return_value={"Attaché de communication": "E1103"}):
            self.assertNotIn("communication", self.words())
        profile("b@example.fr", jobs=["Chargé de communication"], domains=["N"])
        self.assertIn("communication", self.words())

    def test_the_short_job_words_stay_whatever_the_limits(self):
        profile(jobs=["Agent IA", "Expert SEO"], domains=["N"])
        words = self.words()
        self.assertTrue({"ia", "seo"} <= set(words))
        self.assertFalse({"agent", "expert"} & set(words))

    def test_the_typed_limit_is_never_under_the_labels_one(self):
        profile(jobs=["Taxidermiste"], domains=["N"])
        self.assertIn("taxidermiste", self.words(shares={"taxidermiste": 0.02}, max_share=0.05, typed_max_share=0.01))

    def test_the_english_equivalents_of_ia_and_rh(self):
        profile(jobs=["Agent IA", "Chargé RH"], domains=["N"])
        words = self.words()
        self.assertTrue({"ia", "ai", "rh", "hr"} <= set(words))

    def test_a_word_absent_from_the_table_is_rare_and_kept(self):
        profile(jobs=["Taxidermiste"], domains=["N"])
        self.assertIn("taxidermiste", self.words(shares={}))

    def test_a_share_equal_to_the_limit_stays(self):
        profile(jobs=["Taxidermiste"], domains=["N"])
        self.assertIn("taxidermiste", self.words(shares={"taxidermiste": 0.003}))
        self.assertNotIn("taxidermiste", self.words(shares={"taxidermiste": 0.0101}))
        self.assertIn("taxidermiste", self.words(shares={"taxidermiste": 0.0031}))  # typed: the wider limit
        self.assertIn("taxidermiste", self.words(shares={"taxidermiste": 0.01}))

    def test_words_are_folded_without_accents_marks_and_short_words(self):
        profile(jobs=["Chargé·e de référencement (H/F)", "Ouvrier en BTP"], domains=["N"])
        words = self.words(shares={})
        self.assertIn("referencement", words)
        self.assertIn("charge", words)
        self.assertNotIn("de", words)  # under 4 letters, and not a job word
        self.assertNotIn("btp", words)  # 3 letters: only SHORT_JOB_WORDS stay
        self.assertNotIn("h", words)
        self.assertNotIn("référencement", words)

    def test_stop_words_are_left_out(self):
        profile(jobs=["Poste dans une entreprise"], domains=["N"])
        words = self.words(shares={})
        self.assertNotIn("poste", words)
        self.assertNotIn("dans", words)
        self.assertNotIn("entreprise", words)

    def test_the_labels_of_the_domains_of_the_profile_give_their_words(self):
        profile(jobs=[], domains=["M"])
        words = self.words(shares={})
        self.assertIn("comptable", words)  # M1203, a label of the domain M
        self.assertNotIn("boulanger", words)  # D, not asked

    def test_every_label_word_of_a_domain_comes_from_a_label_of_that_domain(self):
        from onboarding.rome import domain_for_rome
        profile(jobs=[], domains=["E"])
        words = set(self.words(shares={}))
        labels = [label for label, code in rome_titles.labels().items() if domain_for_rome(code) == "E"]
        self.assertTrue(labels)
        allowed = {word for label in labels for word in vocabulary.words_of(label)} | {"ai", "hr"}
        self.assertTrue(words <= allowed)

    def test_a_required_keyword_of_one_word_is_cut_like_the_others_a_phrase_goes_whole(self):
        profile(jobs=[], include=["expert", "chef de projet web", "Sage"], domains=["N"])
        words = self.words()
        self.assertNotIn("expert", words)  # 1.85 %, over the typed limit
        self.assertIn("sage", words)
        self.assertIn("chef de projet web", words)

    def test_the_words_are_unique_and_sorted(self):
        profile("a@example.fr", jobs=["Taxidermiste", "Taxidermiste SEO"], domains=["N"])
        profile("b@example.fr", jobs=["taxidermiste"], domains=["N"])
        words = self.words(shares={})
        self.assertEqual(words, sorted(set(words)))

    def test_damaged_criteria_and_domains_give_the_words_that_read(self):
        profile("a@example.fr", jobs=["Taxidermiste"], domains=["N"], hard_criteria={"version": 9})
        profile("b@example.fr", jobs=["Naturaliste"], domains=["ZZ"])
        words = self.words(shares={})
        self.assertIn("taxidermiste", words)
        self.assertIn("naturaliste", words)

    def test_no_profile_no_word(self):
        self.assertEqual(self.words(profiles=[]), [])


class ShareTableTests(SimpleTestCase):
    def test_the_shipped_table_is_a_word_to_share_object(self):
        table = vocabulary.share_table()
        self.assertIsInstance(table, dict)
        for word, share in list(table.items())[:50]:
            self.assertIsInstance(word, str)
            self.assertTrue(0 < share <= 1)

    def test_a_table_file_is_read_whole(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "t.json.gz"
            with gzip.open(path, "wt", encoding="utf-8") as out:
                json.dump({"expert": 0.02}, out)
            self.assertEqual(vocabulary.read_table(path), {"expert": 0.02})


def load_script():
    spec = importlib.util.spec_from_file_location("build_title_word_share", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WordSharesTests(SimpleTestCase):
    def test_share_is_the_part_of_the_titles_holding_the_word_once(self):
        titles = ["Expert SEO H/F", "Expert comptable", "Expert expert", "Boulanger", "Chargé·e de communication"]
        shares = vocabulary.word_shares(titles, min_share=0)
        self.assertEqual(shares["expert"], 0.6)  # three titles of five, a word counted once by title
        self.assertEqual(shares["seo"], 0.2)
        self.assertEqual(shares["charge"], 0.2)
        self.assertNotIn("h", shares)  # marks stripped
        self.assertNotIn("de", shares)

    def test_rare_words_are_not_kept(self):
        titles = ["Expert SEO"] * 3 + [f"Poste {n}" for n in range(97)]
        shares = vocabulary.word_shares(titles, min_share=0.01)
        self.assertEqual(set(shares), {"expert", "seo"})

    def test_no_title_no_share(self):
        self.assertEqual(vocabulary.word_shares([], min_share=0.0005), {})

    def test_the_build_script_writes_the_table_the_loader_reads(self):
        script = load_script()
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "t.json.gz"
            script.write(out, {"expert": 0.02, "seo": 0.005})
            self.assertEqual(vocabulary.read_table(out), {"expert": 0.02, "seo": 0.005})
            self.assertTrue(script.DOC)
