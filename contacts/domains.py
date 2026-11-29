"""The employer's domain, first step of « Trouver qui recrute » (plan 2026-11-28, section 8).

1. The offer's own pages: the apply page, then the offer page, when their host is neither a job board, an ATS nor a
   generic host (NOT_EMPLOYERS). « recrutement.groupegca.com » gives « groupegca.com ».
2. Otherwise hunter's domain finder on the employer's name (free), read by choose(): only the rows whose folded name
   matches the employer's, foreign country domains dropped when a .fr, .com or .eu one is left, then .fr first and the
   most addresses known. Right on 15 offers out of 20 in the probe of 28/11.
"""
import ipaddress
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import urlsplit

# Registrable domains that host the offers of many employers: job boards, ATS, public job sites, form and site
# builders. A host that is one of them, or under one of them, is never taken for the employer's.
NOT_EMPLOYERS = frozenset({
    # job boards and aggregators
    "indeed.com", "indeed.fr", "hellowork.com", "welcometothejungle.com", "welcomekit.co", "linkedin.com",
    "francetravail.fr", "pole-emploi.fr", "apec.fr", "meteojob.com", "jobteaser.com", "monster.fr", "monster.com",
    "cadremploi.fr", "regionsjob.com", "keljob.com", "glassdoor.fr", "glassdoor.com", "free-work.com",
    "codeur.com", "collective.work", "freelance-informatique.fr", "profilculture.com", "livreshebdo.fr",
    "jobijoba.com", "optioncarriere.com", "talent.com", "jooble.org", "staffme.fr", "studentjob.fr",
    "letudiant.fr", "iquesta.com", "jobintree.com", "lesjeudis.com", "chooseyourboss.com", "malt.fr", "malt.com",
    "side.co", "qapa.fr", "student.com", "eures.europa.eu", "europa.eu",
    # public job sites
    "service-civique.gouv.fr", "choisirleservicepublic.gouv.fr", "emploi-territorial.fr", "fhf.fr",
    "beta.gouv.fr", "place-emploi-public.gouv.fr", "fonction-publique.gouv.fr", "cnfpt.fr",
    # ATS
    "ashbyhq.com", "lever.co", "greenhouse.io", "workable.com", "recruitee.com", "smartrecruiters.com",
    "teamtailor.com", "breezy.hr", "join.com", "taleez.com", "flatchr.io", "digitalrecruiters.com", "beetween.fr",
    "softy.pro", "gestmax.fr", "jobaffinity.fr", "talent-soft.com", "cegid.com", "successfactors.com",
    "successfactors.eu", "sapsf.com", "sapsf.eu", "myworkdayjobs.com", "workday.com", "icims.com", "taleo.net",
    "oraclecloud.com", "jobvite.com", "personio.de", "personio.com", "personio.fr", "bamboohr.com",
    "applytojob.com", "werecruit.io", "csod.com", "cornerstoneondemand.com", "umantis.com", "softgarden.io",
    "rippling.com", "pinpointhq.com", "homerun.co", "factorialhr.com", "zohorecruit.com", "zohorecruit.eu",
    "adp.com", "ultipro.com", "kelio.io", "inrecruiting.com", "jobylon.com", "recruiterflow.com", "dover.com",
    "eightfold.ai", "phenompeople.com", "hrflow.ai", "turbohire.co", "manatal.com", "welcometothejungle.co",
    "talentlyft.com", "jazzhr.com", "jobscore.com", "career-site.com", "hiringroom.com", "lumesse.com",
    "talentlink.com", "mytalentplug.com", "multiposting.fr", "jobsoid.com", "tellent.com",
    # forms, mail and site builders
    "google.com", "forms.gle", "typeform.com", "notion.site", "wixsite.com", "jimdofree.com", "webflow.io",
    "tally.so", "microsoft.com", "office.com", "sharepoint.com", "gmail.com", "outlook.com", "framaforms.org",
})
# Second-level suffixes under which the registrable part takes three labels.
SECOND_LEVEL = frozenset({"gouv.fr", "asso.fr", "com.fr", "nom.fr", "tm.fr", "co.uk", "org.uk", "ac.uk", "gov.uk",
                          "com.au", "co.nz", "co.jp", "com.br", "co.za", "com.es", "com.tr", "co.ma", "ac.ma"})
# Two-letter domains that are not another country's: France's overseas, the EU, generic uses.
NOT_FOREIGN = frozenset({"fr", "eu", "re", "gp", "mq", "gf", "yt", "pm", "nc", "pf", "wf", "io", "co", "ai", "me"})
# Domains hunter knows few addresses at: the employer is a small structure, its head is worth asking.
SMALL_EMAIL_COUNT = 25
# Folded names this short must match whole: « orf » is in « orfconseil » but orf.at is not Orf Conseil.
SHORT_NAME = 5

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


@dataclass(frozen=True)
class Domain:
    domain: str
    small: bool = False


def registrable(host):
    """The registrable part of `host` (« recrutement.acme.fr » gives « acme.fr »), None for an IP, a bare name or
    anything that is not a host name."""
    host = (host or "").strip().lower().rstrip(".")
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.fullmatch(label) for label in labels) or labels[-1].isdigit():
        return None
    size = 3 if ".".join(labels[-2:]) in SECOND_LEVEL else 2
    return ".".join(labels[-size:]) if len(labels) >= size else None


def _is_board(host):
    host = host.lower().rstrip(".")
    return any(host == board or host.endswith("." + board) for board in NOT_EMPLOYERS)


def from_urls(*urls):
    """The employer's domain read from the offer's pages, in the order given, None when none is the employer's."""
    for url in urls:
        try:
            parts = urlsplit(url or "")
            host = parts.hostname or ""
            port = parts.port
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or not host or port not in (None, 80, 443) or _is_board(host):
            continue
        domain = registrable(host)
        if domain and not _is_board(domain):
            return domain
    return None


def fold(name):
    """A company name as choose() compares it: no accent, lowercase, letters and digits only, without « groupe » at the
    start nor « france » at the end."""
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(char for char in text if not unicodedata.combining(char)).lower()
    text = "".join(char for char in text if char.isascii() and char.isalnum())
    if text.startswith("groupe") and len(text) > len("groupe"):
        text = text[len("groupe"):]
    if text.endswith("france") and len(text) > len("france"):
        text = text[:-len("france")]
    return text


def _matches(employer, name):
    if not employer or not name:
        return False
    if employer == name:
        return True
    shorter, longer = sorted((employer, name), key=len)
    return len(shorter) >= SHORT_NAME and shorter in longer


def _tld(domain):
    return domain.rsplit(".", 1)[-1]


def choose(employer, rows):
    """The Domain hunter's `rows` give for `employer`, None when no row names it."""
    wanted = fold(employer)
    found = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("domain"), str):
            continue
        domain = registrable(row["domain"])
        name = row.get("company_name") if isinstance(row.get("company_name"), str) else ""
        count = row.get("email_count") if isinstance(row.get("email_count"), int) else 0
        if domain and not _is_board(domain) and _matches(wanted, fold(name)):
            found.append((domain, max(0, count)))
    if any(_tld(domain) in ("fr", "com", "eu") for domain, _ in found):
        found = [(domain, count) for domain, count in found
                 if len(_tld(domain)) != 2 or _tld(domain) in NOT_FOREIGN]
    if not found:
        return None
    domain, count = min(found, key=lambda item: (_tld(item[0]) != "fr", -item[1]))
    return Domain(domain, small=count <= SMALL_EMAIL_COUNT)
