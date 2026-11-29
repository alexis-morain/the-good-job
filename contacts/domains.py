"""The employer's domain, first step of « Trouver qui recrute » (plan 2026-11-28, section 8).

1. The offer's own pages: the apply page, then the offer page, when their host is neither a job board, an ATS nor a
   generic host (NOT_EMPLOYERS). « recrutement.groupegca.com » gives « groupegca.com ».
2. Otherwise hunter's domain finder on the employer's name (free), read by ranked(): only the rows whose folded name
   matches the employer's, foreign country domains dropped when a .fr, .com or .eu one is left. Then the domain named
   like the employer's slug on an ATS page (ats_slug), a .fr that hunter knows LIVE_FR addresses at, the most
   addresses known. Right on 15 offers out of 20 in the probe of 28/11; Alexis's run of 29/11 showed a nearly empty
   .fr (payplug.fr, 2 addresses) must not beat the real domain (payplug.com, 151).

same_employer() says whether a mailbox's domain carries the employer's name (atelieralainellouz.com for « Alain
Ellouz Paris »): an employer often has several domains, and anymailfinder's mail may be on another one.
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
# A .fr goes first only when hunter knows this many addresses at it: below, it is a parked or defensive domain.
LIVE_FR = 10

# ATS whose first host label is the employer's (acme.teamtailor.com), and those whose first path segment is (after
# « companies » for WTTJ and join.com). Labels and segments that name the platform itself are not a slug.
ATS_HOST_SLUG = frozenset({"teamtailor.com", "recruitee.com", "breezy.hr", "bamboohr.com", "personio.de",
                           "personio.com", "personio.fr", "softy.pro", "gestmax.fr", "factorialhr.com",
                           "myworkdayjobs.com", "jobaffinity.fr", "zohorecruit.com", "zohorecruit.eu"})
ATS_PATH_SLUG = {"jobs.lever.co": 0, "boards.greenhouse.io": 0, "job-boards.greenhouse.io": 0, "jobs.ashbyhq.com": 0,
                 "apply.workable.com": 0, "www.welcometothejungle.com": "companies", "welcometothejungle.com": "companies",
                 "join.com": "companies"}
NOT_SLUGS = frozenset({"www", "jobs", "job", "careers", "career", "apply", "app", "api", "emploi", "emplois",
                       "recrutement", "carrieres", "talent", "embed", "fr", "en"})
# Words of an employer name that say nothing of who it is, for same_employer().
GENERIC_WORDS = frozenset({"groupe", "group", "france", "paris", "lyon", "marseille", "societe", "international",
                           "services", "service", "conseil", "consulting", "agence", "atelier", "studio", "maison",
                           "association", "fondation", "holding", "partners", "solutions", "europe", "sarl",
                           "mairie", "ville", "commune", "centre", "cabinet", "bureau"})
WORD_MIN = 4
# What may stand beside the employer's name in its own domain (atelier-alain-ellouz.com, groupe-soprema.com).
AFFIXES = frozenset({"atelier", "ateliers", "groupe", "group", "maison", "mail", "france", "paris", "the", "les",
                     "hq", "corp", "inc", "sas"})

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


def _label(domain):
    """The folded name part of a registrable domain: « alain-ellouz-paris.fr » gives « alainellouzparis »."""
    return "".join(char for char in domain.split(".", 1)[0] if char.isalnum())


_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{1,59}")


def _slug_of(text):
    if not _SEGMENT.fullmatch(text or "") or text.lower() in NOT_SLUGS:
        return ""
    return fold(text)


def ats_slug(*urls):
    """The employer's slug on the first ATS page among `urls` (« payplug » for payplug.teamtailor.com), "" without
    one."""
    for url in urls:
        try:
            parts = urlsplit(url or "")
            host = (parts.hostname or "").lower().rstrip(".")
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or not host:
            continue
        for ats in ATS_HOST_SLUG:
            if host.endswith("." + ats):
                slug = _slug_of(host[:-len(ats) - 1].split(".", 1)[0])
                if slug:
                    return slug
        marker = ATS_PATH_SLUG.get(host)
        if marker is None:
            continue
        segments = [segment for segment in parts.path.split("/") if segment]
        if marker != 0:
            segments = segments[segments.index(marker) + 1:] if marker in segments else []
        slug = _slug_of(segments[0]) if segments else ""
        if slug:
            return slug
    return ""


def ranked(employer, rows, slug=""):
    """Every Domain hunter's `rows` give for `employer` (or for `slug` when the employer has no name), best first; []
    when no row names it. `small` is the employer's: the most addresses known at any of its domains."""
    wanted = fold(employer) or slug
    found = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("domain"), str):
            continue
        domain = registrable(row["domain"])
        name = row.get("company_name") if isinstance(row.get("company_name"), str) else ""
        count = row.get("email_count") if isinstance(row.get("email_count"), int) else 0
        if domain and not _is_board(domain) and _matches(wanted, fold(name)):
            found[domain] = max(found.get(domain, 0), count, 0)
    if any(_tld(domain) in ("fr", "com", "eu") for domain in found):
        found = {domain: count for domain, count in found.items()
                 if len(_tld(domain)) != 2 or _tld(domain) in NOT_FOREIGN}
    if not found:
        return []
    small = max(found.values()) <= SMALL_EMAIL_COUNT
    order = sorted(found.items(), key=lambda item: (
        bool(slug) and _label(item[0]) != slug, not (_tld(item[0]) == "fr" and item[1] >= LIVE_FR), -item[1],
        _tld(item[0]) != "fr", item[0]))
    return [Domain(domain, small=small) for domain, _ in order]


def choose(employer, rows, slug=""):
    """The best Domain hunter's `rows` give for `employer`, None when no row names it."""
    found = ranked(employer, rows, slug)
    return found[0] if found else None


def _words(name):
    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(char for char in text if not unicodedata.combining(char)).lower()
    text = "".join(char if char.isascii() and char.isalnum() else " " for char in text)
    return list(dict.fromkeys(word for word in text.split() if len(word) >= WORD_MIN and word not in GENERIC_WORDS))


def _names_of(label):
    """The ways a domain label may spell a name: whole, without its affixes as hyphenated words, without one affix
    glued at either end (« atelieralainellouz »)."""
    tokens = [token for token in label.lower().split("-") if token]
    joined = "".join(tokens)
    names = {joined, "".join(token for token in tokens if token not in AFFIXES)}
    for affix in AFFIXES:
        if joined.startswith(affix):
            names.add(joined[len(affix):])
        if joined.endswith(affix):
            names.add(joined[:-len(affix)])
    return {name for name in names if name}


def same_employer(employer, host):
    """True when the domain of `host` spells the employer's name: its distinctive words run together from the first,
    two at least when it has two (« creditmutuel » for Crédit Mutuel Alliance Fédérale), with nothing else but an
    affix of AFFIXES. A word inside another name (Boulanger in boulangerie-dupont.fr) is not the employer."""
    domain = registrable(host)
    words = _words(employer)
    if not domain or _is_board(domain) or not words:
        return False
    runs = {"".join(words[:size]) for size in range(min(2, len(words)), len(words) + 1)}
    return bool(_names_of(domain.split(".", 1)[0]) & runs)
