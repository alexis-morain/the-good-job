"""« Retirer ce filtre ? » (plan 2026-12-15, point 5): the rule on the person's current verdicts, then its two buttons
in « Ma recherche ». Offers are fictitious."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from accounts import events
from accounts.models import OnboardingEvent
from accounts.testing import make_finished_profile
from jobs.models import JobOffer
from jobs.testing import OfferMaker, make_source
from matching import suggestions
from matching.models import Feedback, Score
from onboarding import criteria

YES, NO, MAYBE = Feedback.Verdict.YES, Feedback.Verdict.NO, Feedback.Verdict.MAYBE
CIVIC = {"contract_type": JobOffer.Contract.SERVICE_CIVIQUE}


def located(**location):
    return {"version": 1, "location": {"cities": [{"name": "Lyon", "insee": "", "department": "", "region": ""}],
                                       "distance": "30", "remote": "any", "strict": True, **location}}


def with_contracts(*values, **more):
    return {**located(), "contracts": {"values": list(values), "strict": True}, **more}


def give_verdicts(maker, user, count, yes, **offer_fields):
    """`count` offers of an OfferMaker with `offer_fields`, judged by `user`: `yes` « Oui », the others « Non »."""
    offers = [maker.offer(**offer_fields) for _ in range(count)]
    Score.objects.bulk_create(Score(user=user, offer=offer, score=7, category=Score.Category.MAYBE) for offer in offers)
    Feedback.objects.bulk_create(Feedback(user=user, offer=offer, verdict=YES if index < yes else NO)
                                 for index, offer in enumerate(offers))
    return offers


class SuggestionsCase(OfferMaker, TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.source = make_source()
        self.user = make_finished_profile().user

    def verdicts(self, count, yes, user=None, **offer_fields):
        return give_verdicts(self, user or self.user, count, yes, **offer_fields)

    def proposals(self, data, now=None):
        return suggestions.proposals(self.user, criteria.normalize(data), now or self.now)


class RuleTests(SuggestionsCase):
    DATA = with_contracts("cdi", "service_civique")

    def test_a_case_like_the_first_account_19_yes_out_of_402_civic_services_is_offered(self):
        self.verdicts(402, 19, **CIVIC)
        [proposal] = self.proposals(self.DATA)
        self.assertEqual((proposal.key, proposal.yes, proposal.total), ("contract:service_civique", 19, 402))
        self.assertEqual(f"{proposal.yes} oui sur {proposal.total} {proposal.phrase}", "19 oui sur 402 services civiques")
        self.assertEqual(proposal.removal, "les services civiques")
        self.assertEqual(proposal.percent, 5)

    def test_fifteen_verdicts_are_not_enough(self):
        self.verdicts(15, 0, **CIVIC)
        self.assertEqual(self.proposals(self.DATA), [])

    def test_twenty_verdicts_are_enough(self):
        self.verdicts(20, 0, **CIVIC)
        self.assertEqual(len(self.proposals(self.DATA)), 1)

    def test_a_quarter_of_yes_is_not_offered(self):
        self.verdicts(100, 25, **CIVIC)
        self.assertEqual(self.proposals(self.DATA), [])

    def test_ten_percent_is_the_limit(self):
        self.verdicts(100, 10, **CIVIC)
        self.assertEqual(len(self.proposals(self.DATA)), 1)
        self.verdicts(100, 11, contract_type=JobOffer.Contract.ALTERNANCE)
        self.assertEqual([p.key for p in self.proposals(with_contracts("cdi", "service_civique", "alternance"))],
                         ["contract:service_civique"])

    def test_maybe_is_not_a_yes_and_a_cancelled_verdict_does_not_count(self):
        offers = self.verdicts(20, 0, **CIVIC)
        Feedback.objects.filter(offer__in=offers[:10]).update(verdict=MAYBE)
        self.assertEqual(len(self.proposals(self.DATA)), 1)
        Feedback.objects.filter(offer__in=offers).update(cancelled=True)
        self.assertEqual(self.proposals(self.DATA), [])

    def test_the_latest_verdict_of_an_offer_is_the_one_that_counts(self):
        offers = self.verdicts(20, 0, **CIVIC)
        for offer in offers[:10]:
            Feedback.objects.create(user=self.user, offer=offer, verdict=YES)
        self.assertEqual(self.proposals(self.DATA), [])  # 10 yes out of 20

    def test_only_the_offers_of_the_category_and_only_the_persons_own_verdicts_count(self):
        other = make_finished_profile("lea@example.fr").user
        self.verdicts(30, 0, user=other, **CIVIC)
        self.verdicts(30, 0, contract_type=JobOffer.Contract.CDI)
        self.verdicts(10, 0, **CIVIC)
        self.assertEqual([p.key for p in self.proposals(self.DATA)], ["contract:cdi"])  # not service_civique

    def test_a_contract_the_person_did_not_tick_is_not_a_category(self):
        self.verdicts(30, 0, **CIVIC)
        self.assertEqual(self.proposals(with_contracts("cdi", "cdd")), [])

    def test_the_only_contract_left_is_never_offered(self):
        self.verdicts(30, 0, **CIVIC)
        self.assertEqual(self.proposals(with_contracts("service_civique")), [])

    def test_countries_abroad_english_and_missions(self):
        self.verdicts(25, 1, country="BE")
        self.verdicts(25, 2, language="en")
        self.verdicts(25, 0, offer_type=JobOffer.OfferType.MISSION)
        data = {**located(countries=["BE", "CH"], english=True), "offer_kind": "both"}
        self.assertEqual([(p.key, p.removal) for p in self.proposals(data)],
                         [("country:BE", "les offres à l’étranger (Belgique)"), ("english", "les offres en anglais"),
                          ("missions", "les missions freelance")])

    def test_missions_are_not_offered_to_someone_who_looks_only_for_missions_or_only_for_jobs(self):
        self.verdicts(25, 0, offer_type=JobOffer.OfferType.MISSION)
        for kind in ("mission", "job"):
            self.assertEqual(self.proposals({**located(), "offer_kind": kind}), [])

    def test_a_declined_proposal_comes_back_after_thirty_days_not_before(self):
        self.verdicts(30, 0, **CIVIC)
        OnboardingEvent.objects.create(user=self.user, name=events.SUGGESTION_DISMISSED,
                                       details={"category": "contract:service_civique"},
                                       created_at=self.now - timedelta(days=29))
        self.assertEqual(self.proposals(self.DATA), [])
        self.assertEqual(len(self.proposals(self.DATA, self.now + timedelta(days=2))), 1)

    def test_declining_one_category_hides_only_that_one(self):
        self.verdicts(30, 0, country="BE")
        self.verdicts(30, 0, language="en")
        OnboardingEvent.objects.create(user=self.user, name=events.SUGGESTION_DISMISSED,
                                       details={"category": "english"})
        self.assertEqual([p.key for p in self.proposals(located(countries=["BE"], english=True))], ["country:BE"])

    def test_a_decline_of_someone_else_does_not_count(self):
        other = make_finished_profile("lea@example.fr").user
        OnboardingEvent.objects.create(user=other, name=events.SUGGESTION_DISMISSED,
                                       details={"category": "contract:service_civique"})
        self.verdicts(30, 0, **CIVIC)
        self.assertEqual(len(self.proposals(self.DATA)), 1)


class WithoutTests(SuggestionsCase):
    def test_a_contract_leaves_the_list_and_the_result_is_valid(self):
        data = criteria.normalize(with_contracts("cdi", "service_civique"))
        result = suggestions.without(data, "contract:service_civique")
        self.assertEqual(result["contracts"]["values"], ["cdi"])
        criteria.normalize(result)
        self.assertEqual(data["contracts"]["values"], ["cdi", "service_civique"])  # the input is not touched

    def test_two_contracts_for_the_same_offers_leave_together(self):
        data = criteria.normalize(with_contracts("cdi", "cdd", "cdd_projet"))
        result = suggestions.without(data, "contract:cdd")
        self.assertEqual(result["contracts"]["values"], ["cdi"])

    def test_the_last_country_takes_the_key_with_it_and_english_and_missions_switch_off(self):
        data = criteria.normalize({**located(countries=["BE"], english=True), "offer_kind": "both"})
        result = suggestions.without(data, "country:BE")
        self.assertNotIn("countries", result["location"])
        self.assertNotIn("english", suggestions.without(data, "english")["location"])
        self.assertEqual(suggestions.without(data, "missions")["offer_kind"], "job")
        for key in ("country:BE", "english", "missions"):
            criteria.normalize(suggestions.without(data, key))

    def test_a_category_the_criteria_no_longer_hold_gives_none(self):
        data = criteria.normalize(located())
        for key in ("contract:service_civique", "country:BE", "english", "missions", "nonsense"):
            self.assertIsNone(suggestions.without(data, key))

