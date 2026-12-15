"""The connector's tools (plan 2026-11-29, section 5 and contract S4, S5, S9): each one with the fake engines (Claude and
treg), on the token's account only. Offers, people and keys are fictitious."""
import json
from datetime import timedelta
from unittest import mock

from cryptography.fernet import Fernet
from django.test import TestCase, override_settings
from django.utils import timezone

from accounts.testing import make_finished_profile
from assistant import oauth
from assistant.testing import connect
from assistant.test_mcp import SITE
from config.testing import PLAIN_STATIC
from contacts import caps
from contacts.models import Contact, ContactSearch
from jobs.testing import OfferMaker, make_source
from llm import fake as fake_llm
from matching.models import Application, Feedback, Score
from treg import fake as fake_treg, keys

KEY = "treg_CANARY0123456789abcdefABCDEF"  # fictive
YES, MAYBE, NO = Feedback.Verdict.YES, Feedback.Verdict.MAYBE, Feedback.Verdict.NO
MESSAGE = {
    "objet": "Candidature : chargée de marketing",
    "mail": "Bonjour,\n\nVotre atelier cherche une chargée de marketing. Mon parcours répond à cette demande.\n\n"
            "Bien cordialement",
    "linkedin": "Bonjour, votre offre de chargée de marketing retient mon attention. Pouvons-nous en parler ?",
}


def inline(target, *args):
    target(*args)


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC, CLAUDE_ENGINE="fake",
                   OPENROUTER_KEYS_FERNET=[Fernet.generate_key().decode()])
class ToolCase(OfferMaker, TestCase):
    def setUp(self):
        super().setUp()
        fake_llm.reset()
        fake_treg.reset()
        self.addCleanup(fake_treg.reset)
        self.now = timezone.now()
        self.source = make_source(name="Source fictive")
        self.profile = make_finished_profile("nora@example.fr")
        self.user = self.profile.user
        self.grant, self.access, _ = connect(self.user)
        self.other = make_finished_profile("autre@example.fr").user
        spawn = mock.patch("contacts.tasks.spawn", side_effect=inline)
        spawn.start()
        self.addCleanup(spawn.stop)

    def scored(self, score=7, user=None, verdict=None, **fields):
        fields = {"title": "Chargée de marketing", "employer": "Atelier Lumière", "location": "Lyon",
                  "summary": "Un atelier de création cherche une chargée de marketing.", **fields}
        offer = self.offer(**fields)
        user = user or self.user
        Score.objects.create(user=user, offer=offer, score=score, reason="Le poste répond à votre recherche.",
                             category=Score.Category.TO_REVIEW)
        if verdict:
            Feedback.objects.create(user=user, offer=offer, verdict=verdict)
        return offer

    def rpc(self, name, arguments=None):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name,
                                                                             "arguments": arguments or {}}}
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post("/mcp", json.dumps(body), content_type="application/json",
                                        HTTP_AUTHORIZATION=f"Bearer {self.access}")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def call(self, name, arguments=None):
        result = self.rpc(name, arguments)["result"]
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
        return result["structuredContent"]

    def refused(self, name, arguments=None):
        result = self.rpc(name, arguments)["result"]
        self.assertTrue(result["isError"], result)
        return result["structuredContent"]["erreur"]


class ReadTests(ToolCase):
    def test_nouveautes_lists_the_offers_collected_since_yesterday_from_the_floor(self):
        good = self.scored(8)
        self.scored(4)  # under the default floor of 5
        self.scored(9, ago=timedelta(days=3))  # too old
        self.scored(9, user=self.other)  # another account
        found = self.call("nouveautes")
        self.assertEqual([row["id"] for row in found["offres"]], [good.pk])
        row = found["offres"][0]
        self.assertEqual((row["titre"], row["employeur"], row["lieu"], row["note"]),
                         ("Chargée de marketing", "Atelier Lumière", "Lyon", 8))
        self.assertEqual(row["avis"], "")
        self.assertNotIn("full_text", json.dumps(found))

    def test_nouveautes_since_a_date_and_with_a_floor(self):
        old = self.scored(9, ago=timedelta(days=3))
        self.scored(6)
        since = (self.now - timedelta(days=4)).date().isoformat()
        found = self.call("nouveautes", {"depuis": since, "note_min": 9})
        self.assertEqual([row["id"] for row in found["offres"]], [old.pk])

    def test_nouveautes_refuses_a_bad_date(self):
        self.assertIn("date", self.refused("nouveautes", {"depuis": "hier"}))

    def test_chercher_offres_by_text_and_verdict(self):
        yes = self.scored(7, verdict=YES, title="Médiatrice culturelle")
        self.scored(7, verdict=NO, title="Médiateur numérique")
        self.scored(7, title="Comptable")
        self.assertEqual([row["id"] for row in self.call("chercher_offres", {"texte": "mediat", "avis": "oui"})
                          ["offres"]], [yes.pk])
        unjudged = self.call("chercher_offres", {"avis": "sans_avis"})["offres"]
        self.assertEqual([row["titre"] for row in unjudged], ["Comptable"])
        self.assertEqual(len(self.call("chercher_offres", {"texte": "Médiat"})["offres"]), 2)

    def test_chercher_offres_never_shows_another_account(self):
        self.scored(9, user=self.other, title="Secret de l’autre")
        self.assertEqual(self.call("chercher_offres", {})["offres"], [])

    def test_offre_gives_the_detail_without_the_full_text_nor_the_apply_url(self):
        offer = self.scored(7, verdict=YES, full_text="TEXTE COMPLET SECRET", apply_url="https://example.fr/postuler",
                            url="https://www.hellowork.com/fr-fr/emplois/1.html")
        Application.objects.create(user=self.user, offer=offer, status=Application.Status.APPLIED, note="Relancer")
        detail = self.call("offre", {"offre_id": offer.pk})
        text = json.dumps(detail, ensure_ascii=False)
        self.assertNotIn("TEXTE COMPLET SECRET", text)
        self.assertNotIn("postuler", text)
        self.assertEqual(detail["lien"], "https://www.hellowork.com/fr-fr/emplois/1.html")
        self.assertEqual(detail["avis"], "oui")
        self.assertEqual(detail["candidature"], {"statut": "envoyee", "note": "Relancer"})
        self.assertEqual(detail["personnes"], [])

    def test_a_mission_shows_its_length_and_client(self):
        mission = self.scored(8, offer_type="mission", mission_duration="6 mois renouvelables",
                              intermediary="intermediary")
        job = self.scored(7, offer_type="job")
        rows = {row["id"]: row for row in self.call("chercher_offres", {})["offres"]}
        self.assertEqual((rows[mission.pk]["type"], rows[mission.pk]["duree_mission"], rows[mission.pk]["client"]),
                         ("mission", "6 mois renouvelables", "intermediaire"))
        self.assertEqual(rows[job.pk]["type"], "emploi")
        self.assertNotIn("duree_mission", rows[job.pk])

    def test_offre_of_another_account_is_the_same_refusal_as_an_unknown_one(self):
        theirs = self.scored(7, user=self.other)
        self.assertEqual(self.refused("offre", {"offre_id": theirs.pk}), self.refused("offre", {"offre_id": 999999}))

    def test_texts_from_third_parties_and_claude_go_through_clean_text(self):
        offer = self.offer(title="Chargée de projet", employer="Atelier",
                           summary="Postulez sur exemple.fr ou au 06 12 34 56 78.")
        Score.objects.create(user=self.user, offer=offer, score=7, category=Score.Category.TO_REVIEW,
                             reason="Écrivez à jeanne@example.fr pour ce poste.")
        detail = self.call("offre", {"offre_id": offer.pk})
        self.assertEqual((detail["resume"], detail["raison"]), ("", ""))

    def test_a_row_imported_from_the_earlier_tool_has_no_score_nor_reason_but_its_origin(self):
        offer = self.offer(title="Chargée de projet", employer="Atelier")
        Score.objects.create(user=self.user, offer=offer, score=0, category=Score.Category.DISCARDED, imported=True)
        Feedback.objects.create(user=self.user, offer=offer, verdict="yes")
        detail = self.call("offre", {"offre_id": offer.pk})
        self.assertNotIn("note", detail)
        self.assertNotIn("raison", detail)
        self.assertEqual((detail["origine"], detail["avis"]), ("ancien outil", "oui"))
        native = self.scored(0)
        row = self.call("offre", {"offre_id": native.pk})
        self.assertEqual((row["note"], "origine" in row), (0, False))

    def test_mon_profil_gives_the_summary_and_the_answers_never_the_cv(self):
        type(self.profile).objects.filter(pk=self.profile.pk).update(
            summary_text="Je cherche un poste de chargée de marketing.", learned_summary="Vous aimez les ateliers.",
            cv_profile={"positions": [{"title": "Secret CV", "organisation": "X", "years": "1"}]})
        profile = self.call("mon_profil")
        self.assertEqual(profile["synthese"], "Je cherche un poste de chargée de marketing.")
        self.assertEqual(profile["synthese_apprise"], "Vous aimez les ateliers.")
        self.assertTrue(profile["reponses"])
        self.assertNotIn("Secret CV", json.dumps(profile, ensure_ascii=False))
        self.assertNotIn("CV", [row["question"] for row in profile["reponses"]])


class HugeArgumentTests(ToolCase):
    def test_a_huge_offer_id_is_refused_as_an_invalid_argument(self):
        error = self.rpc("offre", {"offre_id": 10**30})["error"]
        self.assertEqual(error["code"], -32602)
        self.assertNotIn("imprévue", error["message"])

    def test_a_date_too_far_back_reads_from_the_oldest_kept_offers(self):
        good = self.scored(8, ago=timedelta(days=20))
        self.assertEqual([row["id"] for row in self.call("nouveautes", {"depuis": "0001-01-01"})["offres"]],
                         [good.pk])


class WriteTests(ToolCase):
    def test_donner_avis_and_its_replay(self):
        offer = self.scored(7)
        self.assertEqual(self.call("donner_avis", {"offre_id": offer.pk, "avis": "peut_etre"})["avis"], "peut_etre")
        self.call("donner_avis", {"offre_id": offer.pk, "avis": "peut_etre"})
        self.assertEqual(Feedback.objects.filter(user=self.user, offer=offer).count(), 1)
        self.call("donner_avis", {"offre_id": offer.pk, "avis": "non"})
        self.assertEqual(Feedback.objects.current_verdict(self.user, offer.pk), NO)

    def test_donner_avis_on_another_account_s_offer_writes_nothing(self):
        theirs = self.scored(7, user=self.other)
        self.assertIn("introuvable", self.refused("donner_avis", {"offre_id": theirs.pk, "avis": "oui"}))
        self.assertFalse(Feedback.objects.filter(offer=theirs).exists())

    def test_an_unknown_verdict_is_a_protocol_error(self):
        offer = self.scored(7)
        self.assertEqual(self.rpc("donner_avis", {"offre_id": offer.pk, "avis": "yes"})["error"]["code"], -32602)

    def test_suivre_sets_the_status_says_yes_and_keeps_the_note_when_none_is_given(self):
        offer = self.scored(7)
        Application.objects.create(user=self.user, offer=offer, note="Appeler Jeanne mardi")
        state = self.call("suivre", {"offre_id": offer.pk, "statut": "envoyee"})
        self.assertEqual(state, {"offre_id": offer.pk, "avis": "oui", "statut": "envoyee",
                                 "note": "Appeler Jeanne mardi"})
        self.assertEqual(Feedback.objects.current_verdict(self.user, offer.pk), YES)
        self.call("suivre", {"offre_id": offer.pk, "statut": "entretien", "note": "Mardi 10 h"})
        row = Application.objects.get(user=self.user, offer=offer)
        self.assertEqual((row.status, row.note), (Application.Status.INTERVIEW, "Mardi 10 h"))

    def test_suivre_on_another_account_s_offer_writes_nothing(self):
        theirs = self.scored(7, user=self.other)
        self.refused("suivre", {"offre_id": theirs.pk, "statut": "envoyee"})
        self.assertFalse(Application.objects.filter(offer=theirs).exists())
        self.assertFalse(Feedback.objects.filter(offer=theirs).exists())

    def test_a_note_too_long_is_a_protocol_error(self):
        offer = self.scored(7)
        response = self.rpc("suivre", {"offre_id": offer.pk, "statut": "envoyee",
                                       "note": "a" * (Application.NOTE_MAX + 1)})
        self.assertEqual(response["error"]["code"], -32602)


class MessageTests(ToolCase):
    def setUp(self):
        super().setUp()
        fake_llm.set_response("message", MESSAGE)

    def test_preparer_message_for_a_yes(self):
        offer = self.scored(7, verdict=YES)
        texts = self.call("preparer_message", {"offre_id": offer.pk})
        self.assertEqual((texts["objet"], texts["mail"], texts["linkedin"]),
                         (MESSAGE["objet"], MESSAGE["mail"], MESSAGE["linkedin"]))
        self.assertTrue(texts["mailto"].startswith("mailto:?subject="))
        self.assertIn("jamais", texts["consigne"])
        call, = fake_llm.calls
        self.assertEqual(call.user, self.user)

    def test_preparer_message_needs_a_yes(self):
        offer = self.scored(7, verdict=MAYBE)
        self.assertIn("donner_avis", self.refused("preparer_message", {"offre_id": offer.pk}))
        self.assertEqual(fake_llm.calls, [])

    def test_preparer_message_to_a_person_found(self):
        offer = self.scored(7, verdict=YES)
        application = Application.objects.create(user=self.user, offer=offer)
        person = Contact.objects.create(application=application, name="Camille Martin", job_title="Responsable RH",
                                        email="camille.martin@atelier-lumiere.fr", mail_state=Contact.Mail.FOUND,
                                        reason=Contact.Reason.HR, source=Contact.Source.CRAWL4AI,
                                        domain="atelier-lumiere.fr")
        texts = self.call("preparer_message", {"offre_id": offer.pk, "personne_id": person.pk})
        self.assertTrue(texts["mailto"].startswith("mailto:camille.martin@atelier-lumiere.fr?"))
        self.assertIn("Camille", fake_llm.calls[0].user_content)

    def test_a_person_of_another_account_is_refused(self):
        offer = self.scored(7, verdict=YES)
        theirs = self.scored(7, user=self.other, verdict=YES)
        application = Application.objects.create(user=self.other, offer=theirs)
        person = Contact.objects.create(application=application, name="Hugo Bernard", reason=Contact.Reason.HR,
                                        source=Contact.Source.CRAWL4AI, domain="atelier.fr")
        self.refused("preparer_message", {"offre_id": offer.pk, "personne_id": person.pk})
        self.assertEqual(fake_llm.calls, [])

    def test_the_daily_cap_of_the_connection(self):
        offer = self.scored(7, verdict=YES)
        with mock.patch.object(oauth, "MESSAGES_PER_DAY", 1):
            self.call("preparer_message", {"offre_id": offer.pk})
            self.assertIn("aujourd’hui", self.refused("preparer_message", {"offre_id": offer.pk}))
        self.assertEqual(len(fake_llm.calls), 1)

    def test_a_refused_text_is_an_error_result(self):
        fake_llm.set_response("message", {**MESSAGE, "mail": "Écrivez-moi sur exemple.fr"})
        offer = self.scored(7, verdict=YES)
        self.assertIn("contrôles", self.refused("preparer_message", {"offre_id": offer.pk}))


class ContactTests(ToolCase):
    def setUp(self):
        super().setUp()
        keys.store(self.user.pk, KEY)

    def test_trouver_decideur_runs_the_search_then_offre_shows_the_people(self):
        offer = self.scored(7, verdict=YES)
        self.assertEqual(self.call("trouver_decideur", {"offre_id": offer.pk})["etat"], "en_cours")
        started = self.call("trouver_decideur", {"offre_id": offer.pk})  # the thread ran once the first call committed
        self.assertEqual(started["etat"], "fait")
        self.assertTrue(started["personnes"])
        person = started["personnes"][0]
        self.assertEqual(set(person), {"id", "nom", "poste", "raison", "linkedin", "mail"})
        self.assertEqual(person["mail"], "")
        self.assertEqual(self.call("offre", {"offre_id": offer.pk})["personnes"], started["personnes"])

    def test_a_search_still_running_says_so_and_spends_nothing(self):
        offer = self.scored(7, verdict=YES)
        with mock.patch("contacts.tasks.spawn"):
            self.assertEqual(self.call("trouver_decideur", {"offre_id": offer.pk})["etat"], "en_cours")
            self.assertEqual(self.call("trouver_decideur", {"offre_id": offer.pk})["etat"], "en_cours")
        self.assertEqual(caps.left(self.user)[caps.SEARCH], caps.SEARCHES_PER_DAY - 1)

    def test_people_already_found_are_given_back_without_a_new_search(self):
        offer = self.scored(7, verdict=YES)
        self.call("trouver_decideur", {"offre_id": offer.pk})
        self.call("trouver_decideur", {"offre_id": offer.pk})
        calls = len(fake_treg.CALLS)
        self.assertEqual(self.call("trouver_decideur", {"offre_id": offer.pk})["etat"], "fait")
        self.assertEqual(len(fake_treg.CALLS), calls)

    def test_a_search_that_found_no_one_is_not_run_again_the_same_day(self):
        offer = self.scored(7, verdict=YES, employer="Atelier inconnu",
                            url="https://www.hellowork.com/fr-fr/emplois/2.html")  # no domain found
        self.call("trouver_decideur", {"offre_id": offer.pk})
        done = self.call("trouver_decideur", {"offre_id": offer.pk})
        self.assertEqual((done["etat"], done["personnes"]), ("fait", []))
        self.assertIn("site de cet employeur", done["message"])
        self.assertEqual(ContactSearch.objects.count(), 1)

    def test_trouver_decideur_needs_a_yes_an_employer_and_a_key(self):
        maybe = self.scored(7, verdict=MAYBE)
        self.assertIn("donner_avis", self.refused("trouver_decideur", {"offre_id": maybe.pk}))
        nameless = self.scored(7, verdict=YES, employer="")
        self.assertIn("employeur", self.refused("trouver_decideur", {"offre_id": nameless.pk}))
        keys.disconnect(self.user)
        offer = self.scored(7, verdict=YES)
        self.assertIn(f"{SITE}/", self.refused("trouver_decideur", {"offre_id": offer.pk}))
        self.assertFalse(ContactSearch.objects.exists())

    def test_trouver_decideur_on_another_account_s_offer(self):
        theirs = self.scored(7, user=self.other, verdict=YES)
        self.refused("trouver_decideur", {"offre_id": theirs.pk})
        self.assertFalse(ContactSearch.objects.exists())

    def test_the_daily_cap(self):
        offer = self.scored(7, verdict=YES)
        with mock.patch.object(caps, "LIMITS", {caps.SEARCH: 0, caps.MAIL: 0}):
            self.assertIn("aujourd’hui", self.refused("trouver_decideur", {"offre_id": offer.pk}))

    def test_voir_mail_finds_the_mail_once(self):
        offer = self.scored(7, verdict=YES)
        self.call("trouver_decideur", {"offre_id": offer.pk})
        person = self.call("offre", {"offre_id": offer.pk})["personnes"][0]
        self.assertEqual(self.call("voir_mail", {"offre_id": offer.pk, "personne_id": person["id"]})["etat"],
                         "en_cours")
        found = self.call("voir_mail", {"offre_id": offer.pk, "personne_id": person["id"]})
        self.assertEqual(found["etat"], "fait")
        self.assertIn("@", found["personne"]["mail"])
        calls = len(fake_treg.CALLS)
        self.assertEqual(self.call("voir_mail", {"offre_id": offer.pk, "personne_id": person["id"]})["personne"],
                         found["personne"])
        self.assertEqual(len(fake_treg.CALLS), calls)

    def test_voir_mail_of_another_account_s_person(self):
        theirs = self.scored(7, user=self.other, verdict=YES)
        application = Application.objects.create(user=self.other, offer=theirs)
        person = Contact.objects.create(application=application, name="Hugo Bernard", reason=Contact.Reason.HR,
                                        source=Contact.Source.CRAWL4AI, domain="atelier.fr")
        self.refused("voir_mail", {"offre_id": theirs.pk, "personne_id": person.pk})
        self.assertFalse(ContactSearch.objects.exists())
