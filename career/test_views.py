"""« Mon parcours » (plans/2026-11-29-cv-sur-mesure.md, 2.1, 4.1 and 4.2). All fictitious."""
import json
import os
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from accounts.testing import make_finished_profile
from career import extract, profile
from career.models import CareerProfile
from career.test_extract import LISTS, extractor_returns
from career.test_profile import SAMPLE
from config.testing import PLAIN_STATIC, assert_french_copy, assert_unique_ids
from llm import fake
from onboarding.test_cv import DiskUploadHandler
from onboarding.testing import make_pdf

PAGE = "/mon-parcours/"
START = "/mon-parcours/commencer/"
UPLOAD = "/mon-parcours/envoyer-cv/"
EXPORT = "/mon-parcours/telecharger/"
DELETE = "/mon-parcours/supprimer/"


def form_data(data):
    """The POST of the page's form for a profile in the schema of career/profile.py."""
    post = {f"identity_{name}": value for name, value in data["identity"].items()}
    for index, item in enumerate(data["experiences"]):
        for name in profile.EXPERIENCE_FIELDS:
            post[f"exp{index}_{name}"] = item[name]
        post[f"exp{index}_achievements"] = "\n".join(item["achievements"])
    for index, item in enumerate(data["education"]):
        for name in profile.EDUCATION_FIELDS:
            post[f"edu{index}_{name}"] = item[name]
    post["skills"] = "\n".join(data["skills"])
    post["languages"] = "\n".join(data["languages"])
    return post


@override_settings(CLAUDE_ENGINE="fake", CV_DAILY_CAP=100, STORAGES=PLAIN_STATIC)
class CareerTestCase(TestCase):
    def setUp(self):
        fake.reset()
        self.user = make_finished_profile().user
        self.client.force_login(self.user)

    def make_career(self, data=SAMPLE):
        return CareerProfile.objects.create(user=self.user, data=data)


class WithoutParcoursTests(CareerTestCase):
    def test_signed_in_only(self):
        self.client.logout()
        for path in (PAGE, EXPORT):
            self.assertEqual(self.client.get(path).status_code, 302)
        for path in (START, UPLOAD, DELETE):
            self.assertEqual(self.client.post(path).status_code, 302)

    def test_the_page_asks_consent_first(self):
        response = self.client.get(PAGE)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="consent"', count=2)
        self.assertNotContains(response, "identity_name")
        self.assertIn("no-store", response["Cache-Control"])
        assert_french_copy(self, response.content.decode())
        assert_unique_ids(self, response.content.decode())

    def test_no_consent_no_parcours(self):
        response = self.client.post(START, {})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cochez la case")
        self.assertFalse(CareerProfile.objects.exists())

    def test_by_hand_with_consent(self):
        response = self.client.post(START, {"consent": "on"})
        self.assertRedirects(response, PAGE)
        career = self.user.career
        self.assertIsNotNone(career.consented_at)
        self.assertIsNone(career.filled_from_cv_at)
        self.assertEqual(career.data["identity"]["email"], self.user.email)
        self.assertTrue(profile.is_empty(career.data))

    def test_a_cv_without_consent_is_not_read(self):
        with extractor_returns() as run:
            response = self.client.post(UPLOAD, {"cv": SimpleUploadedFile("cv.pdf", make_pdf())})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cochez la case")
        run.assert_not_called()
        self.assertEqual(fake.calls, [])
        self.assertFalse(CareerProfile.objects.exists())

    def test_a_cv_with_consent_fills_the_lists(self):
        fake.set_response(extract.TASK, LISTS)
        with extractor_returns():
            response = self.client.post(UPLOAD, {"consent": "on", "cv": SimpleUploadedFile("cv.pdf", make_pdf())})
        self.assertRedirects(response, PAGE)
        career = self.user.career
        self.assertIsNotNone(career.filled_from_cv_at)
        self.assertEqual(career.data["skills"], ["Régie son"])
        self.assertEqual(career.data["identity"]["email"], self.user.email)
        self.assertEqual(career.data["identity"]["name"], "")  # never read from the CV (D5)

    def test_a_refused_file_says_why(self):
        response = self.client.post(UPLOAD, {"consent": "on", "cv": SimpleUploadedFile("cv.txt", b"hello")})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Seuls les fichiers PDF et Word")
        self.assertFalse(CareerProfile.objects.exists())


class WithParcoursTests(CareerTestCase):
    def setUp(self):
        super().setUp()
        self.career = self.make_career()

    def test_the_page_shows_the_form_filled(self):
        response = self.client.get(PAGE)
        self.assertContains(response, 'value="Régisseuse générale"')
        self.assertContains(response, "Budget de 300 000 €")
        self.assertContains(response, 'name="exp2_title"')  # one empty slot after the two experiences
        self.assertNotContains(response, 'name="exp3_title"')
        self.assertNotContains(response, 'name="consent"')
        assert_french_copy(self, response.content.decode())
        assert_unique_ids(self, response.content.decode())

    def test_saving_tidies_and_keeps_the_order(self):
        data = json.loads(json.dumps(SAMPLE))
        data["skills"] = ["  Régie lumière ", "", "Régie son"]
        data["experiences"][1]["title"] = ""  # emptied: removed
        response = self.client.post(PAGE, form_data(data))
        self.assertRedirects(response, PAGE + "?enregistre=1")
        self.career.refresh_from_db()
        self.assertEqual(self.career.data["skills"], ["Régie lumière", "Régie son"])
        self.assertEqual([item["title"] for item in self.career.data["experiences"]], ["Régisseuse générale"])
        self.assertEqual(self.career.data["experiences"][0]["achievements"], SAMPLE["experiences"][0]["achievements"])

    def test_a_new_experience_in_the_empty_slot(self):
        post = form_data(SAMPLE)
        post.update({"exp2_title": "Technicienne son", "exp2_employer": "Salle fictive"})
        self.client.post(PAGE, post)
        self.career.refresh_from_db()
        self.assertEqual(self.career.data["experiences"][2]["title"], "Technicienne son")

    def test_out_of_bounds_is_refused_and_nothing_changes(self):
        post = form_data(SAMPLE)
        post["exp0_achievements"] = "\n".join(f"Réalisation {n}" for n in range(profile.MAX_ACHIEVEMENTS + 1))
        post["skills"] = "a" * (profile.SHORT + 1)
        response = self.client.post(PAGE, post)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"{profile.MAX_ACHIEVEMENTS} au plus")
        self.assertContains(response, f"{profile.SHORT} caractères au plus")
        self.career.refresh_from_db()
        self.assertEqual(self.career.data, SAMPLE)

    def test_a_new_cv_replaces_the_lists_and_keeps_the_identity(self):
        fake.set_response(extract.TASK, LISTS)
        with extractor_returns():
            self.client.post(UPLOAD, {"cv": SimpleUploadedFile("cv.pdf", make_pdf())})
        self.career.refresh_from_db()
        self.assertEqual(self.career.data["identity"], SAMPLE["identity"])
        self.assertEqual(self.career.data["skills"], ["Régie son"])

    def test_export_is_a_private_attachment(self):
        response = self.client.get(EXPORT)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        body = json.loads(response.content)
        self.assertEqual(body["parcours"], SAMPLE)
        self.assertIn("consentement", body)

    def test_export_without_parcours_is_404(self):
        self.career.delete()
        self.assertEqual(self.client.get(EXPORT).status_code, 404)

    def test_delete(self):
        self.assertEqual(self.client.get(DELETE).status_code, 405)
        response = self.client.post(DELETE)
        self.assertRedirects(response, PAGE)
        self.assertFalse(CareerProfile.objects.exists())


class FileNeverStaysTests(CareerTestCase):
    def setUp(self):
        super().setUp()
        self.directory = tempfile.mkdtemp(prefix="tri-uploads-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        DiskUploadHandler.paths = []

    def send(self, content, response):
        fake.set_response(extract.TASK, response)
        with override_settings(FILE_UPLOAD_HANDLERS=["onboarding.test_cv.DiskUploadHandler"],
                               FILE_UPLOAD_TEMP_DIR=self.directory), extractor_returns():
            self.client.post(UPLOAD, {"consent": "on", "cv": SimpleUploadedFile("cv.pdf", content)})
        self.assertTrue(DiskUploadHandler.paths)
        for path in DiskUploadHandler.paths:
            self.assertFalse(os.path.exists(path))
        self.assertEqual(os.listdir(self.directory), [])

    def test_success_and_refusal(self):
        self.send(make_pdf(), LISTS)
        self.send(b"not a cv", LISTS)
