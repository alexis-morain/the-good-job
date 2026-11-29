"""The PDFs (plans/2026-11-29-cv-sur-mesure.md, D11): real text an ATS reads, standard fonts, one column."""
import io

import pypdf
from django.test import SimpleTestCase

from career import pdf
from career.test_profile import SAMPLE

CV = {"title": "Régisseur ou régisseuse", "identity": SAMPLE["identity"],
      "accroche": "Régisseuse générale, gestion de 40 techniciens → saison",
      "experiences": SAMPLE["experiences"], "skills": SAMPLE["skills"], "education": SAMPLE["education"],
      "languages": SAMPLE["languages"]}


def text_of(data):
    reader = pypdf.PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() for page in reader.pages), reader


class CVTests(SimpleTestCase):
    def test_every_part_reads_as_text(self):
        data = pdf.cv_pdf(CV)
        self.assertTrue(data.startswith(b"%PDF-"))
        text, reader = text_of(data)
        for part in ("Nora Testard", "Lyon", "06 00 00 00 00", "nora@example.fr", "Régisseur ou régisseuse",
                     "Expériences", "Régisseuse générale", "Festival fictif", "2021", "Budget de 300 000 €",
                     "Compétences", "Sécurité des spectacles", "Formations", "Licence arts du spectacle",
                     "Langues", "Anglais courant", "-> saison"):
            self.assertIn(part, text)
        self.assertEqual(reader.metadata.title, "CV, Régisseur ou régisseuse")

    def test_no_image_and_only_standard_fonts(self):
        data = pdf.cv_pdf(CV)
        self.assertNotIn(b"/XObject", data)
        self.assertNotIn(b"/FontFile", data)  # nothing embedded

    def test_empty_parts_are_left_out(self):
        text, _ = text_of(pdf.cv_pdf({**CV, "accroche": "", "skills": [], "languages": [], "education": []}))
        for heading in ("Compétences", "Langues", "Formations"):
            self.assertNotIn(heading, text)

    def test_characters_out_of_the_font_are_replaced_or_dropped(self):
        self.assertEqual(pdf.printable("a → b ≥ 3 😀 c d"), "a -> b >= 3  c d")
        self.assertEqual(pdf.printable("œuvre « 1 900 € » l’été"), "œuvre « 1 900 € » l’été")

    def test_a_long_cv_goes_on_a_second_page(self):
        many = [{**SAMPLE["experiences"][0], "achievements": ["Une réalisation assez longue pour prendre une ligne"] * 8}
                for _ in range(10)]
        _, reader = text_of(pdf.cv_pdf({**CV, "experiences": many}))
        self.assertGreater(len(reader.pages), 1)


class LetterTests(SimpleTestCase):
    def test_letter(self):
        data = pdf.letter_pdf(SAMPLE["identity"], "Candidature", "Bonjour,\n\nPremier paragraphe.\n\nBien cordialement")
        text, reader = text_of(data)
        for part in ("Nora Testard", "nora@example.fr", "Objet : Candidature", "Premier paragraphe.",
                     "Bien cordialement"):
            self.assertIn(part, text)
        self.assertEqual(reader.metadata.title, "Lettre, Candidature")
