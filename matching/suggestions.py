"""« Retirer ce filtre ? »: a filter the person ticked that their verdicts keep refusing (plan 2026-12-15, point 5).

The rule is arithmetic on the person's current verdicts, never a text of Claude's: for a category of offers they let
through (a contract, a country abroad, English, missions), at least MIN_VERDICTS verdicts on its offers and at most
MAX_YES_PERCENT % of them « Oui ». « Ma recherche » then offers to remove the category in one click, with the figures.
A proposal the person declined does not come back before DISMISSED_FOR. Verdicts imported from the earlier tool count:
they are Feedback rows like the others.

    proposals(user, criteria_data, now) -> [Proposal]     # criteria_data: the normalized hard criteria
    without(criteria_data, key) -> dict | None             # the criteria without the category `key`
"""
import copy
from collections import Counter
from datetime import timedelta
from typing import NamedTuple

from django.db.models import Q

from accounts import events
from accounts.models import OnboardingEvent
from jobs.filters import CONTRACT_TYPES
from matching import deck
from matching.models import Feedback
from onboarding import criteria

MIN_VERDICTS = 20
MAX_YES_PERCENT = 10
DISMISSED_FOR = timedelta(days=30)

# What the person reads for a contract they let through: the plural, and the object of « Retirer … ».
CONTRACT_WORDS = {
    "cdi": ("CDI", "les CDI"),
    "cdd": ("CDD", "les CDD"),
    "cdd_projet": ("CDD de projet ou d’usage", "les CDD de projet ou d’usage"),
    "fonction_publique": ("offres de la fonction publique", "les offres de la fonction publique"),
    "service_civique": ("services civiques", "les services civiques"),
    "freelance": ("missions freelance", "les missions freelance"),
    "alternance": ("alternances", "les alternances"),
    "stage": ("stages", "les stages"),
    "interim": ("offres d’intérim", "les offres d’intérim"),
}


class Proposal(NamedTuple):
    key: str  # "contract:service_civique", "country:BE", "english" or "missions"
    phrase: str  # « services civiques », after the figures
    removal: str  # « les services civiques », after « Retirer »
    yes: int
    total: int

    @property
    def percent(self):
        return round(self.yes * 100 / self.total)


class _Category(NamedTuple):
    key: str
    phrase: str
    removal: str
    offers: Q  # on the verdict's score: `offer__...`
    remove: object  # criteria data -> criteria data without the category


def _copy_without(data, edit):
    result = copy.deepcopy(data)
    edit(result)
    return result


def _contract_categories(data):
    values = (data.get("contracts") or {}).get("values", [])
    groups = {}  # the same offers (cdd, cdd_projet) are one category
    for value in values:
        groups.setdefault(tuple(sorted(CONTRACT_TYPES[value])), []).append(value)
    for types, members in groups.items():
        if len(members) == len(values):  # the last contract stays: the criteria need one
            continue
        phrase, removal = CONTRACT_WORDS[members[0]]
        yield _Category(f"contract:{members[0]}", phrase, removal, Q(offer__contract_type__in=types),
                        lambda result, members=members: result["contracts"].update(
                            values=[value for value in result["contracts"]["values"] if value not in members]))


def _categories(data):
    yield from _contract_categories(data)
    location = data.get("location") or {}
    for code in location.get("countries", []):
        name = criteria.ABROAD[code]
        yield _Category(f"country:{code}", f"offres à l’étranger ({name})", f"les offres à l’étranger ({name})",
                        Q(offer__country=code),
                        lambda result, code=code: _drop_country(result["location"], code))
    if location.get("english"):
        yield _Category("english", "offres en anglais", "les offres en anglais", Q(offer__language="en"),
                        lambda result: result["location"].pop("english"))
    if data.get("offer_kind") == "both":
        yield _Category("missions", "missions freelance", "les missions freelance",
                        Q(offer__offer_type="mission"), lambda result: result.update(offer_kind="job"))


def _drop_country(location, code):
    location["countries"].remove(code)
    if not location["countries"]:
        del location["countries"]  # written only when ticked, as the location screen does


def _dismissed(user, now):
    since = now - DISMISSED_FOR
    return set(OnboardingEvent.objects.filter(user=user, name=events.SUGGESTION_DISMISSED, created_at__gt=since)
               .values_list("details__category", flat=True))


def proposals(user, data, now):
    """The categories to offer to remove, in the order of the criteria screens: enough verdicts, nearly all refused,
    not declined in the last DISMISSED_FOR."""
    categories = list(_categories(data))
    if not categories:
        return []
    declined = _dismissed(user, now)
    judged = deck.judged(user)
    found = []
    for category in categories:
        if category.key in declined:
            continue
        verdicts = Counter(judged.filter(category.offers).values_list("verdict", flat=True))
        total, yes = sum(verdicts.values()), verdicts[Feedback.Verdict.YES]
        if total >= MIN_VERDICTS and yes * 100 <= total * MAX_YES_PERCENT:
            found.append(Proposal(category.key, category.phrase, category.removal, yes, total))
    return found


def without(data, key):
    """`data` without the category `key`, None when `data` has no such category (the person's criteria changed since)."""
    category = next((category for category in _categories(data) if category.key == key), None)
    return None if category is None else _copy_without(data, category.remove)
