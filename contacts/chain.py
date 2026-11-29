"""The chain of « Trouver qui recrute » (plan 2026-11-28, 4.2, probe of 28/11 in section 8), run by contacts.tasks in
a thread. Every treg call is on the person's key (treg.keys.call) and outside any transaction; the writes come
after, by UPDATE or after checking the application still exists, so that an application or an account erased meanwhile
makes nothing fall.

1. The employer's domains (find_domains): the offer's own pages, otherwise hunter's domain finder (free) on the
   employer's name, or on its slug on an ATS page when the offer names no employer.
2. The people: crawl4ai on the best domain, filtered on the trade's department and hr, then on the domain alone;
   ranked by contacts.people, those with no signal dropped. No row at all there (crawl4ai does not know the
   domain; an empty answer is free): the same on the next domain, DOMAINS_TRIED at most.
3. Without anyone, anymailfinder's decision makers on the best domain (hr, the trade, the head of a small
   structure): $0.04 if found. Its mail is kept on that domain or on one that carries the employer's name
   (domains.same_employer); elsewhere the person is kept without it.
4. The mail of one person, on a second click: treg's email finder, strict on the domain.

ContactSearch.trace keeps how far the search went (domains, rows per domain, the fallback's outcome): company domains
and counts only, never a person.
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
DOMAINS_TRIED = 2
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


def find_domains(user, offer, cost=None):
    """The Domains of the offer's employer, best first, [] when neither its pages nor hunter give one."""
    found = domains.from_urls(offer.apply_url, offer.url)
    if found:
        return [domains.Domain(found)]
    slug = domains.ats_slug(offer.apply_url, offer.url)
    name = offer.employer if domains.fold(offer.employer) else slug
    if not name:
        return []
    data = (cost or _Cost()).call(user, client.DOMAINS, query={"company": name[:100], "limit": 10})
    return domains.ranked(offer.employer, data.get("data"), slug)


def find_domain(user, offer, cost=None):
    """The best Domain of the offer's employer, None without one."""
    found = find_domains(user, offer, cost)
    return found[0] if found else None


def _rows(data):
    rows = data.get("data")
    return rows if isinstance(rows, list) else []


def _people(user, offer, domain, cost, trace):
    category = people.department(offer.rome_code)
    departments = [category] if category == "hr" else [category, "hr"]
    seniority = SENIORITY + (SMALL_SENIORITY if domain.small else [])
    company = {"domain": domain.domain}
    filtered = {"where": {"company": company, "person": {"department": departments, "seniority": seniority,
                                                         "country": "fr"}}, "limit": PEOPLE_LIMIT}
    rows = _rows(cost.call(user, client.PEOPLE, body=filtered))
    ranked = people.rank(rows, category, offer.title)
    count = len(rows)
    if not ranked:
        rows = _rows(cost.call(user, client.PEOPLE, body={"where": {"company": company}, "limit": OPEN_LIMIT}))
        ranked = people.rank(rows, category, offer.title)
        count += len(rows)
    found = []
    for row, reason in ranked:
        name = validate.name(row.get("name"))
        if name:
            found.append({"name": name, "job_title": validate.job_title(people.title_of(row)),
                          "linkedin_url": validate.linkedin(row.get("linkedin")), "reason": reason,
                          "source": Contact.Source.CRAWL4AI})
    trace.setdefault("people", []).append({"domain": domain.domain, "rows": count, "kept": len(found)})
    return found


def _mail_of(raw, offer, domain):
    """anymailfinder's mail when it is at `domain` or at a domain that carries the employer's name, "" otherwise."""
    on_domain = validate.email(raw, domain.domain)
    if on_domain or not isinstance(raw, str) or "@" not in raw:
        return on_domain
    host = raw.strip().rsplit("@", 1)[1]
    return validate.email(raw, host) if domains.same_employer(offer.employer, host) else ""


def _decision_makers(user, offer, domain, cost, trace):
    category = people.department(offer.rome_code)
    wanted = ["hr"] + ([category] if category != "hr" else []) + (["ceo"] if domain.small else [])
    wanted = list(dict.fromkeys(wanted))
    data = cost.call(user, client.DECISION_MAKERS, body={"domain": domain.domain, "decision_maker_category": wanted})
    name = validate.name(data.get("person_full_name"))
    if data.get("email_status") != "valid" or not name:
        trace["decision_makers"] = "none"
        return []
    email = _mail_of(data.get("valid_email") or data.get("email"), offer, domain)
    trace["decision_makers"] = "found" if email else "off_domain"
    return [{"name": name, "job_title": validate.job_title(data.get("person_job_title")),
             "linkedin_url": validate.linkedin(data.get("person_linkedin_url")), "email": email,
             "mail_state": Contact.Mail.FOUND if email else Contact.Mail.UNKNOWN,
             "reason": _REASONS.get(data.get("decision_maker_category"), people.TRADE),
             "source": Contact.Source.ANYMAILFINDER}]


def _store(application_id, domain, found):
    with transaction.atomic():
        if not Application.objects.filter(pk=application_id).exists():
            return
        Contact.objects.filter(application_id=application_id).delete()
        Contact.objects.bulk_create(Contact(application_id=application_id, rank=rank, domain=domain, **fields)
                                    for rank, fields in enumerate(found))


def _search_people(search, cost, trace):
    offer = search.application.offer
    candidates = find_domains(search.user, offer, cost)
    trace["domains"] = [domain.domain for domain in candidates]
    if not candidates:
        return ContactSearch.Outcome.NO_DOMAIN
    domain, found = candidates[0], []
    for candidate in candidates[:DOMAINS_TRIED]:
        found = _people(search.user, offer, candidate, cost, trace)
        if found:
            domain = candidate
            break
        if trace["people"][-1]["rows"]:  # crawl4ai knows this domain (rows are paid): the employer is here
            break
    if not found:
        found = _decision_makers(search.user, offer, domain, cost, trace)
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
    cost, trace = _Cost(), {}
    state = ContactSearch.State.FAILED
    try:
        if search.kind == ContactSearch.Kind.MAIL:
            outcome = _search_mail(search, cost)
        else:
            outcome = _search_people(search, cost, trace)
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
        state=state, outcome=outcome, finished_at=timezone.now(), cost_micro=min(cost.micro, 2**31 - 1),
        trace=trace)
