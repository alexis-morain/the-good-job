"""The fake treg engine (TREG_ENGINE=fake, forced by `manage.py test`): deterministic answers in the shape of treg's,
nothing leaves the process. The people it names are fictitious.

- A key starting with "refusee" is refused (401), "sanscredit" has no credit (402), "enpanne" gets no answer.
- Domain finder: a name gives "<slug>.fr", a name holding "inconnu" gives nothing. FAKE_DOMAINS forces an answer.
- People search: two people at any domain, none at a domain starting with "vide" or "personne". FAKE_PEOPLE forces
  the rows of a domain, for the search with a person filter ("filtered") and without ("open").
- Decision makers: one person with a valid mail, none at a domain starting with "personne".
- Email find: "<first>.<last>@<domain>", none for a name holding "sansmail". FAKE_EMAILS forces the answer of a name.

CALLS records (endpoint, query, body, headers) of each call; reset() empties it and the FAKE_* tables.
"""
import unicodedata

from treg import client

PEOPLE = [
    {"name": "Camille Martin", "title": "Responsable des ressources humaines", "department": "hr",
     "seniority": "manager", "linkedin": "camille-martin-fictif"},
    {"name": "Hugo Bernard", "title": "Directeur général", "department": "operations",
     "seniority": "director", "linkedin": "https://fr.linkedin.com/in/hugo-bernard-fictif/"},
]
PERSON_COST = 950


def _slug(text):
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return "-".join("".join(c if c.isalnum() else " " for c in folded).split())


CALLS = []
FAKE_PEOPLE = {}
FAKE_EMAILS = {}
FAKE_DECISION = {}


def reset():
    for table in (CALLS, FAKE_PEOPLE, FAKE_EMAILS, FAKE_DECISION, FAKE_DOMAINS):
        table.clear()


def answer(key, endpoint, query, body, headers):
    CALLS.append((endpoint, query, body, headers))
    if key.startswith("refusee"):
        raise client.KeyRefused(client.REJECTED)
    if key.startswith("sanscredit"):
        raise client.KeyRefused(client.CREDIT)
    if key.startswith("enpanne"):
        raise client.Unavailable("timeout")
    return {client.DOMAINS: _domains, client.PEOPLE: _people, client.DECISION_MAKERS: _decision_makers,
            client.EMAIL: _email}[endpoint](query, body)


# Tests set entries here: a company name to the rows hunter would answer.
FAKE_DOMAINS = {}


def _domains(query, body):
    name = str(query.get("company", ""))
    if name in FAKE_DOMAINS:
        return client.Answer({"data": FAKE_DOMAINS[name]}, 0, "fake")
    if "inconnu" in name.lower() or not _slug(name):
        return client.Answer({"data": []}, 0, "fake")
    return client.Answer({"data": [{"domain": f"{_slug(name)}.fr", "company_name": name, "email_count": 12}]}, 0,
                         "fake")


def _people(query, body):
    domain = str(body.get("where", {}).get("company", {}).get("domain", ""))
    if domain in FAKE_PEOPLE:
        rows = FAKE_PEOPLE[domain]["filtered" if body.get("where", {}).get("person") else "open"]
        return client.Answer({"data": rows, "meta": {"total": len(rows)}}, PERSON_COST * len(rows), "fake")
    if not domain or domain.startswith(("vide", "personne")):
        return client.Answer({"data": [], "meta": {"total": 0}}, 0, "fake")
    rows = [{"company": {"domain": domain, "name": domain}, "name": person["name"], "title": person["title"],
             "linkedin": person["linkedin"], "email": {"status": "unknown", "value": "[email]"},
             "insight": {"department": person["department"], "seniority": person["seniority"]}}
            for person in PEOPLE][:int(body.get("limit", 10))]
    return client.Answer({"data": rows, "meta": {"total": len(rows)}}, PERSON_COST * len(rows), "fake")


def _decision_makers(query, body):
    domain = str(body.get("domain", ""))
    if domain in FAKE_DECISION:
        return client.Answer(FAKE_DECISION[domain], 40_000 if FAKE_DECISION[domain].get("email_status") == "valid"
                             else 0, "fake")
    if domain.startswith("personne"):
        return client.Answer({"email_status": "not_found", "credits_charged": 0}, 0, "fake")
    return client.Answer({"email_status": "valid", "valid_email": f"alice.durand@{domain}",
                          "email": f"alice.durand@{domain}", "person_full_name": "Alice Durand",
                          "person_job_title": "Directrice des ressources humaines",
                          "person_linkedin_url": "https://www.linkedin.com/in/alice-durand-fictif/",
                          "decision_maker_category": "hr", "credits_charged": 2}, 40_000, "fake")


def _email(query, body):
    domain, name = str(body.get("domain", "")), str(body.get("full_name", ""))
    if name in FAKE_EMAILS:
        return client.Answer(FAKE_EMAILS[name], 5000, "fake")
    if "sansmail" in name.lower():
        return client.Answer({"output": {"email": None}, "_treg": {"charged_micro": 0}}, 0, "fake")
    local = ".".join(_slug(name).split("-"))
    return client.Answer({"output": {"email": f"{local}@{domain}"},
                          "_treg": {"domain_match": True, "charged_micro": 5000}}, 5000, "fake")
