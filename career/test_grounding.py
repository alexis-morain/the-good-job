"""« Rien d'inventé » (plans/2026-11-29-cv-sur-mesure.md, D8): a text written by Claude may only carry the facts of
its sources. Everything is fictitious."""
from django.test import SimpleTestCase

from career import grounding

ACHIEVEMENT = "Gestion de 40 techniciens sur 12 dates de tournée"


class RephrasingTests(SimpleTestCase):
    def ok(self, text, source=ACHIEVEMENT):
        return grounding.rephrasing_ok(text, source)

    def test_the_same_facts_shortened_or_reworded_pass(self):
        self.assertTrue(self.ok(ACHIEVEMENT))
        self.assertTrue(self.ok("Gestion de 40 techniciens"))
        self.assertTrue(self.ok("Encadrement de 40 techniciens sur 12 dates"))
        self.assertTrue(self.ok("Coordonné 40 techniciens, 12 dates de tournée"))
        self.assertTrue(self.ok("Gestion d’équipe : 40 techniciens", "Gestion d’une équipe de 40 techniciens"))

    def test_a_number_not_in_the_source_is_refused(self):
        self.assertFalse(self.ok("Gestion de 45 techniciens sur 12 dates"))
        self.assertFalse(self.ok("Gestion de 40 techniciens sur 12 dates, budget de 2 000 €"))

    def test_a_tool_a_name_or_a_word_not_in_the_source_is_refused(self):
        self.assertFalse(self.ok("Gestion de 40 techniciens sous Kubernetes"))
        self.assertFalse(self.ok("Gestion de 40 techniciens via python"))
        self.assertFalse(self.ok("Gestion de 40 techniciens pour l’Opéra"))
        self.assertFalse(self.ok("Gestion de 40 techniciens, SAP"))
        self.assertFalse(self.ok("Gestion de 40 techniciens internationaux"))

    def test_a_claim_of_diploma_or_certification_is_refused(self):
        self.assertFalse(self.ok("Gestion certifiée de 40 techniciens"))

    def test_accents_and_case_do_not_matter(self):
        self.assertTrue(self.ok("GESTION de 40 TECHNICIENS", "gestion de 40 techniciens"))
        self.assertTrue(self.ok("Régie générale", "regie generale"))


PARCOURS = ("Régisseuse générale\nFestival fictif\n2021\n2024\nLyon\nGestion de 40 techniciens sur 12 dates\n"
            "Licence arts du spectacle\nAnglais courant")
OFFER = "Régisseur ou régisseuse\nThéâtre des Essais\nVilleurbanne\nCDI\nLe théâtre cherche une régie pour sa saison."


class ProseTests(SimpleTestCase):
    def ok(self, text):
        return grounding.prose_ok(text, [PARCOURS, OFFER])

    def test_a_letter_drawn_from_the_sources_passes(self):
        self.assertTrue(self.ok(
            "Bonjour,\n\nVotre saison au Théâtre des Essais demande une régie solide. Au Festival fictif, j’ai "
            "encadré 40 techniciens sur 12 dates.\n\nJe serais heureuse d’en parler avec vous.\n\nBien cordialement"))
        self.assertTrue(self.ok("Madame, Monsieur, votre théâtre à Villeurbanne m’intéresse."))

    def test_an_employer_a_number_or_an_acronym_not_in_the_sources_is_refused(self):
        self.assertFalse(self.ok("J’ai travaillé chez Google."))
        self.assertFalse(self.ok("J’ai dix ans de métier, soit 10 saisons."))
        self.assertFalse(self.ok("Je suis certifiée SSIAP."))
        self.assertFalse(self.ok("Au Festival fictif comme à l’Opéra, j’ai tenu la régie."))

    def test_a_diploma_not_in_the_sources_is_refused(self):
        self.assertFalse(self.ok("Titulaire d’un master, je postule."))
        self.assertFalse(self.ok("Diplômée en régie, je postule."))
        self.assertFalse(self.ok("Je suis ingénieure du son."))

    def test_the_diploma_of_the_sources_passes(self):
        self.assertTrue(self.ok("Ma licence arts du spectacle m’a menée à la régie."))

    def test_a_sentence_start_is_not_read_as_a_name(self):
        self.assertTrue(self.ok("Votre offre m’intéresse. Pourquoi ? Parce que la régie est mon métier."))
