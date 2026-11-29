"""Who to show among the people treg finds (plan 2026-11-28, section 8): the department of the offer, deduced from its
ROME code, and the ranking of the people found by their job title.

The probe of 28/11 found people of every kind at the large employers (surgeons at AP-HP, technicians at Accor). So
each person needs a signal, read on the job title in whole words: recruitment or human resources first (HR), then a
manager of the offer's trade (TRADE), then the head of the structure (HEAD). A person with none is not shown.
"""
from jobs.text import fold, fold_title

# anymailfinder's decision_maker_category values; crawl4ai's person.department takes the same words.
CATEGORIES = ("ceo", "engineering", "finance", "hr", "it", "logistics", "marketing", "operations", "buyer", "sales")
# Department of the trade by ROME professional domain (first three characters of the code); the rest of a letter
# falls back to BY_LETTER, an unknown code to "operations".
BY_DOMAIN = {
    "C13": "finance", "C15": "sales", "E12": "operations", "E13": "operations", "F11": "engineering",
    "G13": "sales", "H11": "sales", "H12": "engineering", "H14": "engineering", "I14": "it", "K24": "engineering",
    "M11": "buyer", "M12": "finance", "M13": "ceo", "M14": "operations", "M15": "hr", "M16": "operations",
    "M17": "marketing", "M18": "it",
}
BY_LETTER = {"A": "operations", "B": "operations", "C": "finance", "D": "sales", "E": "marketing",
             "F": "operations", "G": "operations", "H": "operations", "I": "operations", "J": "operations",
             "K": "operations", "L": "operations", "M": "operations", "N": "logistics"}

HR, TRADE, HEAD = "hr", "trade", "head"
REASONS = {HR: "Recrutement ou ressources humaines", TRADE: "Encadre le métier de l’offre",
           HEAD: "Dirige la structure"}
SHOWN = 5

_HR_WORDS = {"rh", "drh", "rrh", "hr", "hrbp", "recrutement", "recrutements", "recruteur", "recruteuse",
             "recruiter", "recruiting", "recruitment", "talent", "talents", "people"}
_HR_PHRASES = ("ressources humaines", "human resources", "capital humain", "human capital")
_HEAD_WORDS = {"ceo", "pdg", "dg", "fondateur", "fondatrice", "founder", "cofounder", "cofondateur", "cofondatrice",
               "gerant", "gerante", "president", "presidente", "owner", "proprietaire", "associe", "associee"}
_HEAD_PHRASES = ("directeur general", "directrice generale", "managing director", "general manager",
                 "chief executive", "co fondateur", "co fondatrice")
_MANAGER_WORDS = {"responsable", "manager", "directeur", "directrice", "director", "head", "chef", "lead", "leader",
                  "vp", "cto", "cio", "cmo", "cfo", "coo", "cco", "dsi", "daf", "superviseur", "superviseuse",
                  "encadrant", "encadrante"}
_TRADE_WORDS = {
    "it": {"informatique", "it", "si", "dsi", "systemes", "information", "digital", "numerique", "tech", "technique",
           "technologies", "technology", "data", "developpement", "engineering", "infrastructure", "logiciel",
           "software", "cto", "cio"},
    "engineering": {"ingenierie", "engineering", "rd", "etudes", "bureau", "technique", "recherche", "innovation",
                    "produit", "product", "cto", "developpement", "methodes"},
    "marketing": {"marketing", "communication", "brand", "marque", "digital", "contenu", "content", "growth", "cmo",
                  "editorial", "publicite", "media", "medias"},
    "sales": {"commercial", "commerciale", "ventes", "vente", "sales", "business", "comptes", "clients", "magasin",
              "boutique", "retail", "cco", "agence"},
    "finance": {"finance", "finances", "financier", "financiere", "comptable", "comptabilite", "controle", "gestion",
                "tresorerie", "cfo", "daf", "audit"},
    "buyer": {"achats", "achat", "acheteur", "acheteuse", "procurement", "approvisionnement", "supply"},
    "logistics": {"logistique", "transport", "transports", "supply", "chain", "entrepot", "flux", "exploitation",
                  "approvisionnement"},
    "operations": {"operations", "exploitation", "production", "site", "usine", "travaux", "chantier", "agence",
                   "etablissement", "maintenance", "services", "service", "coo"},
    "hr": set(), "ceo": set(),
}
# Words of an offer title too common to name a trade.
_COMMON = {"chef", "charge", "chargee", "responsable", "assistant", "assistante", "manager", "projet", "projets",
           "stage", "stagiaire", "alternance", "alternant", "junior", "senior", "confirme", "confirmee", "poste",
           "pour", "avec", "dans", "temps", "plein", "partiel", "cdi", "cdd", "france", "paris", "equipe"}


def department(rome_code):
    """The category of the offer's trade, from its ROME code."""
    code = (rome_code or "").strip().upper()
    return BY_DOMAIN.get(code[:3]) or BY_LETTER.get(code[:1], "operations")


def title_of(row):
    """The job title of a person row (crawl4ai: title, some rows job_title), "" when there is none."""
    if not isinstance(row, dict):
        return ""
    for key in ("title", "job_title"):
        if isinstance(row.get(key), str) and row[key].strip():
            return row[key]
    return ""


def _country(row):
    location = row.get("location")
    code = location.get("country_code") if isinstance(location, dict) else None
    return code.upper() if isinstance(code, str) else ""


def _has_phrase(text, phrases):
    padded = f" {text} "
    return any(f" {phrase} " in padded for phrase in phrases)


def reason(row, category, offer_title):
    """HR, TRADE, HEAD or None for one person row."""
    text = fold(title_of(row))
    words = set(text.split())
    insight = row.get("insight") if isinstance(row.get("insight"), dict) else {}
    if words & _HR_WORDS or _has_phrase(text, _HR_PHRASES) or insight.get("department") in ("hr", "human_resources"):
        return HR
    trade = _TRADE_WORDS.get(category, set()) | ({word for word in fold_title(offer_title).split()
                                                    if len(word) >= 4 and word not in _COMMON})
    if words & _MANAGER_WORDS and not _has_phrase(text, _HEAD_PHRASES) and (words - _MANAGER_WORDS) & trade:
        return TRADE
    if words & _HEAD_WORDS or _has_phrase(text, _HEAD_PHRASES):
        return HEAD
    if words & _MANAGER_WORDS and words & trade:  # « CTO » alone for an IT offer
        return TRADE
    return None


def rank(rows, category, offer_title):
    """[(row, reason)] of the people worth showing, best first, SHOWN at most: by reason, France first within one."""
    order = {HR: 0, TRADE: 1, HEAD: 2}
    found = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            why = reason(row, category, offer_title)
            if why is not None:
                found.append((row, why))
    found.sort(key=lambda item: (order[item[1]], _country(item[0]) != "FR"))
    return found[:SHOWN]
