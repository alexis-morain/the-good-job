"""« Mon parcours » filled from a CV (plans/2026-11-29-cv-sur-mesure.md, 4.1, « Dépôt et extraction »).
The extractor is replaced (onboarding/test_cv.py runs the real one); Claude is the fake engine. All fictitious."""
import subprocess
from unittest import mock

from django.test import TestCase, override_settings

from accounts import events
from accounts.models import OnboardingEvent
from accounts.testing import make_profile
from career import extract
from llm import fake
from onboarding import cv
from onboarding.testing import make_pdf

LISTS = {
    "experiences": [{"title": " Régisseuse générale ", "employer": "Festival fictif", "start": "2021", "end": "2024",
                     "place": "Lyon", "achievements": ["Gestion de 40 techniciens", " "]}],
    "skills": ["Régie son", "Écrivez-moi à nora@example.fr"],
    "education": [{"title": "Licence arts du spectacle", "school": "Université fictive", "year": "2018"}],
    "languages": ["Anglais courant"],
}
TEXT = "Nora Testard\nnora@example.fr\nRégisseuse générale, Festival fictif, 2021-2024\nGestion de 40 techniciens"


def extractor_returns(text=TEXT):
    done = subprocess.CompletedProcess(args=[], returncode=0, stdout=text.encode("utf-8"))
    return mock.patch("onboarding.cv.subprocess.run", return_value=done)


@override_settings(CLAUDE_ENGINE="fake", CV_DAILY_CAP=100)
class AnalyseTests(TestCase):
    def setUp(self):
        fake.reset()
        self.user = make_profile().user

    def test_lists_come_back_tidied_and_without_contact_details(self):
        fake.set_response(extract.TASK, LISTS)
        with extractor_returns():
            result = extract.analyse(self.user, make_pdf())
        self.assertEqual(result["experiences"][0]["title"], "Régisseuse générale")
        self.assertEqual(result["experiences"][0]["achievements"], ["Gestion de 40 techniciens"])
        self.assertEqual(result["skills"], ["Régie son"])  # the one with an address is emptied, then dropped
        self.assertNotIn("identity", result)

    def test_claude_reads_the_redacted_text_between_tags_and_never_the_address(self):
        fake.set_response(extract.TASK, LISTS)
        with extractor_returns():
            extract.analyse(self.user, make_pdf())
        call = fake.calls[0]
        self.assertEqual(call.user, self.user)
        self.assertTrue(call.user_content.startswith("<cv>"))
        self.assertNotIn("nora@example.fr", call.user_content)
        self.assertEqual(call.schema, extract.SCHEMA)

    def test_counted_in_the_cv_limit_even_when_it_fails(self):
        fake.set_response(extract.TASK, {"experiences": [], "skills": [], "education": [], "languages": []})
        with extractor_returns(), self.assertRaises(cv.CVError) as caught:
            extract.analyse(self.user, make_pdf())
        self.assertEqual(caught.exception.code, "empty")
        self.assertEqual(OnboardingEvent.objects.filter(user=self.user, name=events.CV_PARSED).count(), 1)
        for _ in range(cv.USER_DAILY_LIMIT - 1):
            OnboardingEvent.objects.create(user=self.user, name=events.CV_PARSED)
        with extractor_returns() as run, self.assertRaises(cv.CVError) as caught:
            extract.analyse(self.user, make_pdf())
        self.assertEqual(caught.exception.code, "limit")
        run.assert_not_called()

    def test_wrong_type_and_size_are_refused_before_anything(self):
        with extractor_returns() as run:
            with self.assertRaises(cv.CVError) as caught:
                extract.analyse(self.user, b"not a cv at all")
            self.assertEqual(caught.exception.code, "type")
            with self.assertRaises(cv.CVError) as caught:
                extract.analyse(self.user, b"%PDF-" + b"0" * (5 * 1024 * 1024))
            self.assertEqual(caught.exception.code, "too_large")
        run.assert_not_called()
        self.assertEqual(fake.calls, [])

    def test_engine_failure_is_a_cv_error(self):
        from llm.errors import EngineError

        fake.set_response(extract.TASK, EngineError("down"))
        with extractor_returns(), self.assertRaises(cv.CVError) as caught:
            extract.analyse(self.user, make_pdf())
        self.assertEqual(caught.exception.code, "engine")
