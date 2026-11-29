"""The chain of « Trouver qui recrute » (plan 2026-11-28, 4.2, probe of 28/11 in section 8), run by contacts.tasks in
a thread. Every treg call is on the person's key (treg.keys.call) and outside any transaction; the writes come
after, by UPDATE or after checking the application still exists, so that an application or an account erased meanwhile
makes nothing fall.

1. The employer's domain (find_domain): the offer's own pages, then hunter's domain finder (free).
2. The people: crawl4ai on the domain, filtered on the trade's department and hr, then on the domain alone; ranked by
   contacts.people, those with no signal dropped.
3. Without anyone, anymailfinder's decision makers (hr, the trade, the head of a small structure): $0.04 if found.
4. The mail of one person, on a second click: treg's email finder, strict on the domain.
"""
import logging

from django.db import transaction
from django.utils import timezone

from contacts import domains, people, validate
from contacts.models import Contact, ContactSearch
from matching.models import Application
from treg import client, keys

logger = logging.getLogger("contacts")

PEOPLE_LIMIT = 5
OPEN_LIMIT = 10
SENIORITY = ["manager", "director"]
SMALL_SENIORITY = ["owner_founder", "c_level"]
STRICT_DOMAIN = {"X-Treg-Route-Domain-Match": "strict"}
_REASONS = {"hr": people.HR, "ceo": people.HEAD}


class _Cost:
    def __init__(self):
        self.micro = 0

    def call(self, user, endpoint, **options):
        answer = keys.call(user, endpoint, **options)
        self.micro += max(0, int(answer.cost_micro or 0))
        return answer.data if isinstance(answer.data, dict) else {}


def find_domain(user, offer, cost=None):
    """The Domain of the offer's employer, None when neither its pages nor hunter give one."""
    found = domains.from_urls(offer.apply_url, offer.url)
    if found:
        return domains.Domain(found)
    if not domains.fold(offer.employer):
        return None
    data = (cost or _Cost()).call(user, client.DOMAINS, query={"company": offer.employer[:100], "limit": 10})
    return domains.choose(offer.employer, data.get("data"))


def _people(user, offer, domain, cost):
    category = people.department(offer.rome_code)
    departments = [category] if category == "hr" else [category, "hr"]
    seniority = SENIORITY + (SMALL_SENIORITY if domain.small else [])
    company = {"domain": domain.domain}
    filtered = {"where": {"company": company, "person": {"department": departments, "seniority": seniority,
                                                         "country": "fr"}}, "limit": PEOPLE_LIMIT}
    ranked = people.rank(cost.call(user, client.PEOPLE, body=filtered).get("data"), category, offer.title)
    if not ranked:
        ranked = people.rank(cost.call(user, client.PEOPLE, body={"where": {"company": company}, "limit": OPEN_LIMIT})
                             .get("data"), category, offer.title)
    found = []
    for row, reason in ranked:
        name = validate.name(row.get("name"))
        if name:
            found.append({"name": name, "job_title": validate.job_title(people.title_of(row)),
                          "linkedin_url": validate.linkedin(row.get("linkedin")), "reason": reason,
                          "source": Contact.Source.CRAWL4AI})
    return found


def _decision_makers(user, offer, domain, cost):
    category = people.department(offer.rome_code)
    wanted = ["hr"] + ([category] if category != "hr" else []) + (["ceo"] if domain.small else [])
    wanted = list(dict.fromkeys(wanted))
    data = cost.call(user, client.DECISION_MAKERS, body={"domain": domain.domain, "decision_maker_category": wanted})
    if data.get("email_status") != "valid":
        return []
    name = validate.name(data.get("person_full_name"))
    email = validate.email(data.get("valid_email") or data.get("email"), domain.domain)
    if not name or not email:
        return []
    return [{"name": name, "job_title": validate.job_title(data.get("person_job_title")),
             "linkedin_url": validate.linkedin(data.get("person_linkedin_url")), "email": email,
             "mail_state": Contact.Mail.FOUND, "reason": _REASONS.get(data.get("decision_maker_category"), people.TRADE),
             "source": Contact.Source.ANYMAILFINDER}]


def _store(application_id, domain, found):
    with transaction.atomic():
        if not Application.objects.filter(pk=application_id).exists():
            return
        Contact.objects.filter(application_id=application_id).delete()
        Contact.objects.bulk_create(Contact(application_id=application_id, rank=rank, domain=domain, **fields)
                                    for rank, fields in enumerate(found))


def _search_people(search, cost):
    offer = search.application.offer
    domain = find_domain(search.user, offer, cost)
    if domain is None:
        return ContactSearch.Outcome.NO_DOMAIN
    found = _people(search.user, offer, domain, cost) or _decision_makers(search.user, offer, domain, cost)
    _store(search.application_id, domain.domain, found)
    return ContactSearch.Outcome.FOUND if found else ContactSearch.Outcome.NONE


def _search_mail(search, cost):
    contact = search.contact
    data = cost.call(search.user, client.EMAIL, body={"domain": contact.domain, "full_name": contact.name},
                     headers=STRICT_DOMAIN)
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    meta = data.get("_treg") if isinstance(data.get("_treg"), dict) else {}
    email = validate.email(output.get("email"), contact.domain) if meta.get("domain_match") is True else ""
    Contact.objects.filter(pk=contact.pk).update(email=email,
                                                 mail_state=Contact.Mail.FOUND if email else Contact.Mail.MISSING)
    return ContactSearch.Outcome.FOUND if email else ContactSearch.Outcome.NONE


def run(search_pk):
    """Run the search `search_pk` to its end and write its outcome. Never raises."""
    search = (ContactSearch.objects.select_related("user", "application__offer", "contact")
              .filter(pk=search_pk, state=ContactSearch.State.RUNNING).first())
    if search is None:
        return
    cost = _Cost()
    state = ContactSearch.State.FAILED
    try:
        if search.kind == ContactSearch.Kind.MAIL:
            outcome = _search_mail(search, cost)
        else:
            outcome = _search_people(search, cost)
        state = ContactSearch.State.DONE
    except (keys.NotConnected, client.KeyRefused):
        outcome = ContactSearch.Outcome.KEY
    except client.Unavailable as error:
        outcome = ContactSearch.Outcome.UNAVAILABLE
        logger.info("Contact search %s: treg unavailable (%s).", search_pk, error.code)
    except Exception as error:  # noqa: BLE001, the thread must close its search
        outcome = ContactSearch.Outcome.CRASH
        logger.warning("Contact search %s failed: %s.", search_pk, type(error).__name__)
    ContactSearch.objects.filter(pk=search_pk, state=ContactSearch.State.RUNNING).update(
        state=state, outcome=outcome, finished_at=timezone.now(), cost_micro=min(cost.micro, 2**31 - 1))
