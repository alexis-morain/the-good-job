"""« Lettre pour cette offre » (plans/2026-11-29-cv-sur-mesure.md, 2.3, D8, D10). All fictitious."""
from decimal import Decimal

from django.test import TestCase, override_settings

from accounts.testing import make_finished_profile
from career import letter
from career.models import CareerProfile
from career.test_profile import SAMPLE
from career.test_tailor import offer_for_test
from llm import fake

GOOD = {
    "objet": "Candidature : régisseur ou régisseuse",
    "lettre": "Madame, Monsieur,\n\nVotre saison au Théâtre des Essais demande une régie solide. Au Festival fictif, "
              "j’ai encadré 40 techniciens sur 12 dates.\n\nJe serais heureuse d’en parler avec vous.\n\n"
              "Bien cordialement",
    "pourquoi_nous": "Le Théâtre des Essais, à Villeurbanne, porte une saison que je veux servir.",
    "pourquoi_poste": "La régie générale est mon métier depuis le Festival fictif.",
}


@override_settings(CLAUDE_ENGINE="fake")
class PrepareTests(TestCase):
    def setUp(self):
        fake.reset()
        self.profile = make_finished_profile(summary_text="Vous cherchez une régie dans le spectacle vivant, à Lyon.")
        self.user = self.profile.user
        data = {**SAMPLE, "experiences": [{**SAMPLE["experiences"][0],
                                           "achievements": ["Gestion de 40 techniciens sur 12 dates"]}]}
        CareerProfile.objects.create(user=self.user, data=data)
        self.offer = offer_for_test()

    def test_the_texts_and_what_claude_read(self):
        fake.set_response(letter.TASK, GOOD)
        texts = letter.prepare(self.user, self.offer)
        self.assertEqual(texts["lettre"], GOOD["lettre"])
        self.assertEqual(texts["pourquoi_nous"], GOOD["pourquoi_nous"])
        call = fake.calls[0]
        self.assertEqual(call.user, self.user)
        for private in ("Nora", "06 00", "nora@example.fr", "TEXTE COMPLET"):
            self.assertNotIn(private, call.user_content)
        for sent in ("Théâtre des Essais", "spectacle vivant", "Gestion de 40 techniciens"):
            self.assertIn(sent, call.user_content)

    def test_a_text_a_little_over_the_limit_is_cut(self):
        base = GOOD["pourquoi_nous"]
        longer = " ".join([base] * (letter.LIMITS["pourquoi_nous"] // len(base) + 2))
        self.assertTrue(letter.LIMITS["pourquoi_nous"] < len(longer) <= int(letter.LIMITS["pourquoi_nous"]
                                                                          * letter.SCHEMA_MARGIN))
        fake.set_response(letter.TASK, {**GOOD, "pourquoi_nous": longer})
        texts = letter.prepare(self.user, self.offer)
        self.assertLessEqual(len(texts["pourquoi_nous"]), letter.LIMITS["pourquoi_nous"])

    def test_a_text_far_over_the_limit_fails_the_answer(self):
        fake.set_response(letter.TASK, {**GOOD, "objet": "a" * (int(letter.LIMITS["objet"] * letter.SCHEMA_MARGIN) + 1)})
        with self.assertRaises(letter.Failed):
            letter.prepare(self.user, self.offer)

    def test_works_without_parcours(self):
        CareerProfile.objects.all().delete()
        fake.set_response(letter.TASK, {**GOOD, "lettre": "Madame, Monsieur,\n\nVotre saison au Théâtre des Essais "
                                                          "m’intéresse.\n\nBien cordialement",
                                         "pourquoi_poste": "La régie est le poste que je cherche."})
        self.assertIn("Théâtre des Essais", letter.prepare(self.user, self.offer)["lettre"])
        self.assertIn("non renseigné", fake.calls[0].user_content)

    def test_an_invented_fact_refuses_the_whole_letter(self):
        for field, text in (("lettre", "Madame, Monsieur,\n\nJ’ai dirigé la régie de l’Opéra de Paris."),
                            ("pourquoi_poste", "Titulaire d’un master, je postule."),
                            ("pourquoi_nous", "Après 15 ans de métier, votre théâtre m’attire."),
                            ("objet", "Candidature, certifiée SSIAP")):
            fake.set_response(letter.TASK, {**GOOD, field: text})
            with self.subTest(field), self.assertLogs("career.letter", "WARNING"), \
                    self.assertRaises(letter.Failed) as caught:
                letter.prepare(self.user, self.offer)
            self.assertEqual(caught.exception.code, "refused")

    def test_a_link_refuses_the_letter(self):
        fake.set_response(letter.TASK, {**GOOD, "pourquoi_nous": "Voir exemple.fr pour la saison."})
        with self.assertLogs("career.letter", "WARNING"), self.assertRaises(letter.Failed):
            letter.prepare(self.user, self.offer)


MISSION = {
    "objet": "Régie de la saison au Théâtre des Essais",
    "lettre": "Madame, Monsieur,\n\nVotre saison au Théâtre des Essais demande une régie solide. Au Festival fictif, "
              "j’ai encadré 40 techniciens sur 12 dates.\n\nParlons-en lors d’un court appel.\n\nBien cordialement",
    "pourquoi_nous": "Le Théâtre des Essais, à Villeurbanne, porte une saison que je veux servir.",
    "pourquoi_poste": "La régie générale est mon métier depuis le Festival fictif.",
}


@override_settings(CLAUDE_ENGINE="fake")
class MissionTests(TestCase):
    """plans/2026-11-29-mode-freelance.md, decision 9: for a mission, a collaboration proposal, never an application,
    never a rate."""

    def setUp(self):
        fake.reset()
        self.user = make_finished_profile(summary_text="Vous cherchez des missions de régie, à Lyon.").user
        data = {**SAMPLE, "experiences": [{**SAMPLE["experiences"][0],
                                           "achievements": ["Gestion de 40 techniciens sur 12 dates"]}]}
        CareerProfile.objects.create(user=self.user, data=data)
        self.mission = offer_for_test(contract="Freelance", offer_type="mission", mission_duration="6 mois",
                                      intermediary="direct", daily_rate_min=Decimal("650"),
                                      summary="Régie de la saison, TJM 650 € par jour.")

    def test_the_mission_prompt_and_what_claude_reads(self):
        fake.set_response(letter.TASK, MISSION)
        letter.prepare(self.user, self.mission)
        call = fake.calls[0]
        self.assertEqual(call.system, letter.MISSION_SYSTEM)
        for rule in ("not a job application", "candidature", "postuler", "day rate", "availability"):
            self.assertIn(rule, letter.MISSION_SYSTEM)
        for text in ("Type : mission freelance", "Durée : 6 mois", "Client : client direct"):
            self.assertIn(text, call.user_content)
        self.assertNotIn("650", call.user_content.replace("TJM 650 € par jour", ""))  # only in the summary, if at all

    def test_a_job_keeps_the_letter_prompt(self):
        fake.set_response(letter.TASK, GOOD)
        letter.prepare(self.user, offer_for_test())
        self.assertEqual(fake.calls[0].system, letter.SYSTEM)

    def test_an_application_word_or_a_rate_refuses_the_proposal(self):
        for field, text in (("objet", "Candidature : régie de la saison"),
                            ("lettre", "Madame, Monsieur,\n\nJe souhaite postuler à cette mission."),
                            ("pourquoi_poste", "Ma candidate idéale, c’est cette régie."),
                            ("pourquoi_nous", "Pour 650 € par jour, votre saison m’attire."),
                            ("lettre", "Madame, Monsieur,\n\nMon TJM reste à fixer ensemble."),
                            ("pourquoi_nous", "Mon tarif suit la saison.")):
            fake.set_response(letter.TASK, {**MISSION, field: text})
            with self.subTest(text), self.assertLogs("career.letter", "WARNING"), \
                    self.assertRaises(letter.Failed) as caught:
                letter.prepare(self.user, self.mission)
            self.assertEqual(caught.exception.code, "refused")

    def test_words_that_only_contain_a_forbidden_one_pass(self):
        for text in ("Une tournée européenne", "Une saison partagée", "Un postulat"):
            with self.subTest(text):
                self.assertTrue(letter.mission_ok(text))
        for text in ("650 euros par jour", "Le prix reste à voir", "Mes tarifs", "Je suis candidate"):
            with self.subTest(text):
                self.assertFalse(letter.mission_ok(text))

    def test_the_same_words_stay_allowed_for_a_job(self):
        fake.set_response(letter.TASK, GOOD)  # its subject is « Candidature : ... »
        self.assertTrue(letter.prepare(self.user, offer_for_test())["objet"].startswith("Candidature"))


class PersonTextTests(TestCase):
    def test_the_person_text_is_bounded_and_without_control_characters(self):
        self.assertEqual(letter.person_text("Bonjour\x00,\r\n\r\nSuite\x1b\tfin", 100), "Bonjour,\n\nSuite fin")
        with self.assertRaises(letter.Failed):
            letter.person_text("a" * 101, 100)
        with self.assertRaises(letter.Failed):
            letter.person_text("   ", 100)
