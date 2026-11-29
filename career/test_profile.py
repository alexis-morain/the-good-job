"""The career profile's schema, its tidying and its labels (plans/2026-11-29-cv-sur-mesure.md, D1 and D2).
Everything is fictitious."""
from django.test import TestCase

from accounts.testing import make_profile
from career import profile
from career.models import CareerProfile

SAMPLE = {
    "identity": {"name": "Nora Testard", "city": "Lyon", "phone": "06 00 00 00 00", "email": "nora@example.fr",
                 "link": ""},
    "experiences": [
        {"title": "Régisseuse générale", "employer": "Festival fictif", "start": "2021", "end": "2024",
         "place": "Lyon", "achievements": ["Gestion de 40 techniciens sur 12 dates", "Budget de 300 000 €"]},
        {"title": "Régisseuse plateau", "employer": "Théâtre fictif", "start": "2018", "end": "2021",
         "place": "", "achievements": []},
    ],
    "skills": ["Régie son", "Sécurité des spectacles"],
    "education": [{"title": "Licence arts du spectacle", "school": "Université fictive", "year": "2018"}],
    "languages": ["Anglais courant"],
}


class SchemaTests(TestCase):
    def test_a_full_profile_is_valid_and_unchanged(self):
        self.assertEqual(profile.normalize(SAMPLE), SAMPLE)

    def test_empty_is_the_empty_profile(self):
        self.assertEqual(profile.normalize(None), profile.empty())
        self.assertEqual(profile.normalize({}), profile.empty())

    def test_out_of_bounds_is_refused(self):
        too_many = {**SAMPLE, "skills": ["x"] * (profile.MAX_SKILLS + 1)}
        with self.assertRaises(ValueError):
            profile.normalize(too_many)
        too_long = {**SAMPLE, "languages": ["a" * (profile.SHORT + 1)]}
        with self.assertRaises(ValueError):
            profile.normalize(too_long)
        with self.assertRaises(ValueError):
            profile.normalize({**SAMPLE, "extra": 1})

    def test_tidy_strips_and_drops_untitled_and_blank_items(self):
        data = profile.empty()
        data["experiences"] = [
            {"title": "  Régisseuse  ", "employer": " Festival ", "start": "", "end": "", "place": "",
             "achievements": ["  Une réussite ", "  "]},
            {"title": " ", "employer": "Sans intitulé", "start": "", "end": "", "place": "", "achievements": []}]
        data["skills"] = [" Régie ", ""]
        data["education"] = [{"title": "", "school": "École", "year": "2010"}]
        tidy = profile.tidy(data)
        self.assertEqual(tidy["experiences"], [{"title": "Régisseuse", "employer": "Festival", "start": "", "end": "",
                                                "place": "", "achievements": ["Une réussite"]}])
        self.assertEqual(tidy["skills"], ["Régie"])
        self.assertEqual(tidy["education"], [])

    def test_is_empty_ignores_the_identity(self):
        data = profile.empty()
        data["identity"]["name"] = "Nora"
        self.assertTrue(profile.is_empty(data))
        self.assertFalse(profile.is_empty(SAMPLE))


class LabelTests(TestCase):
    def test_labels_by_position(self):
        labels = profile.labels(SAMPLE)
        self.assertEqual(labels["E1"]["title"], "Régisseuse générale")
        self.assertEqual(labels["E1R2"], "Budget de 300 000 €")
        self.assertEqual(labels["C2"], "Sécurité des spectacles")
        self.assertNotIn("E2R1", labels)
        self.assertNotIn("F1", labels)  # education and languages are never chosen: no label

    def test_the_prompt_view_has_labels_and_no_identity(self):
        view = profile.for_prompt(SAMPLE)
        self.assertNotIn("identity", view)
        self.assertEqual(view["experiences"][0]["id"], "E1")
        self.assertEqual(view["experiences"][0]["achievements"][1], {"id": "E1R2", "text": "Budget de 300 000 €"})
        self.assertEqual(view["skills"][0], {"id": "C1", "text": "Régie son"})
        text = str(view)
        for private in ("Nora", "06 00", "nora@example.fr"):
            self.assertNotIn(private, text)

    def test_counts(self):
        self.assertEqual(profile.counts(SAMPLE), {"experiences": 2, "achievements": 2, "skills": 2, "education": 1,
                                                  "languages": 1})


class ModelTests(TestCase):
    def test_one_per_account_and_gone_with_it(self):
        user = make_profile().user
        CareerProfile.objects.create(user=user, data=SAMPLE)
        self.assertEqual(user.career.data["skills"], SAMPLE["skills"])
        user.delete()
        self.assertFalse(CareerProfile.objects.exists())

    def test_never_in_the_admin(self):
        from django.contrib import admin

        self.assertNotIn(CareerProfile, admin.site._registry)
