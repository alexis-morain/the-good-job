"""The connector's tools (plan 2026-11-29, section 5 and contract S4, S5, S9).

Each handler gets the connection (`grant`) and reads `grant.user` and no one else: an offer without a score of the
person, or a person found for another account, is the same refusal as one that does not exist. The rules are those of
the pages, reused from matching and contacts. What goes back is an allowlist: never the full text, the apply link, the
CV nor an id of another account. Text from a third-party site or written by Claude goes through clean_text again, so
an offer cannot hand the agent a link or contact details.
"""
import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db.models import OuterRef, Q, Subquery
from django.urls import reverse
from django.utils import timezone

from assistant import oauth
from contacts import tasks as contact_tasks
from contacts import validate as contact_rules
from contacts.models import Contact, ContactSearch
from contacts.views import MESSAGES as SEARCH_MESSAGES
from jobs.models import JobOffer
from jobs.summaries import SUMMARY_MAX
from jobs.text import fold
from matching import deck, message
from matching.models import Application, Feedback, Score
from matching.scoring import REASON_MAX
from matching.text import clean_text
from onboarding import summary
from treg import keys

VERDICTS = {"oui": Feedback.Verdict.YES, "peut_etre": Feedback.Verdict.MAYBE, "non": Feedback.Verdict.NO}
VERDICT_NAMES = {value: name for name, value in VERDICTS.items()}
STATUSES = {"a_postuler": Application.Status.TO_APPLY, "envoyee": Application.Status.APPLIED,
            "entretien": Application.Status.INTERVIEW, "offre_recue": Application.Status.OFFER,
            "acceptee": Application.Status.ACCEPTED, "refusee": Application.Status.REJECTED}
STATUS_NAMES = {value: name for name, value in STATUSES.items()}
REASONS = {Contact.Reason.HR: "recrutement", Contact.Reason.TRADE: "metier", Contact.Reason.HEAD: "direction"}
LIMIT_DEFAULT, LIMIT_MAX = 20, 50
TEXT_MAX = 100
FIELD_MAX = 300  # a title, an employer, a place: cut, like the cards
SUMMARY_TEXT_MAX = 2000
RETRY_AFTER = timedelta(days=1)  # a search of the people of an offer, run again by trouver_decideur
SEND_RULE = ("The Good Job n’envoie jamais rien. Montrez ce texte à la personne, envoyez-le seulement après son accord "
             "explicite sur le texte et le destinataire, puis appelez suivre avec le statut envoyee.")


class ToolError(Exception):
    """A refusal the agent reads (isError true): French, never a detail of the server."""


NOT_FOUND = "Offre introuvable parmi les vôtres."


# The arguments' schema: a short subset of JSON Schema, checked here before any handler runs.

DB_INT_MAX = 2**63 - 1  # an identifier beyond SQLite's integers is refused by the schema, not by the database
OLDEST = timedelta(days=90)  # offers are purged at 45 days: an older start reads the same offers


def _integer(description, minimum=1, maximum=DB_INT_MAX):
    schema = {"type": "integer", "minimum": minimum, "description": description}
    if maximum is not None:
        schema["maximum"] = maximum
    return schema


def _string(description, max_length, enum=None):
    schema = {"type": "string", "maxLength": max_length, "description": description}
    if enum:
        schema["enum"] = list(enum)
    return schema


OFFER_ID = _integer("Identifiant de l’offre, donné par nouveautes, chercher_offres ou offre.")
PERSON_ID = _integer("Identifiant d’une personne trouvée, donné par trouver_decideur ou offre.")
FLOOR = _integer("Note minimale de 1 à 10 (5 par défaut).", 1, 10)
LIMIT = _integer(f"Nombre d’offres au plus ({LIMIT_DEFAULT} par défaut, {LIMIT_MAX} au plus).", 1, LIMIT_MAX)


def _type_ok(value, kind):
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, str)


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    handler: object
    properties: dict = field(default_factory=dict)
    required: tuple = ()
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False

    def listing(self):
        annotations = {"title": self.title, "readOnlyHint": self.read_only, "openWorldHint": self.open_world}
        if not self.read_only:
            annotations.update(destructiveHint=self.destructive, idempotentHint=self.idempotent)
        return {"name": self.name, "title": self.title, "description": self.description,
                "inputSchema": {"type": "object", "properties": self.properties, "required": list(self.required),
                                "additionalProperties": False},
                "annotations": annotations}

    def check(self, arguments):
        """None when `arguments` fit the schema, else what is wrong (never echoing an unknown name)."""
        if not isinstance(arguments, dict):
            return "Les arguments doivent être un objet."
        if set(arguments) - set(self.properties):
            return "Argument inconnu."
        for name in self.required:
            if name not in arguments:
                return f"Argument manquant : {name}."
        for name, value in arguments.items():
            schema = self.properties[name]
            if not _type_ok(value, schema["type"]):
                return f"Type incorrect pour {name}."
            if schema["type"] == "integer" and (value < schema["minimum"] or value > schema.get("maximum", value)):
                return f"Valeur hors limites pour {name}."
            if schema["type"] == "string" and (len(value) > schema["maxLength"]
                                               or ("enum" in schema and value not in schema["enum"])):
                return f"Valeur refusée pour {name}."
        return None


def as_result(data, error=False):
    return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
            "structuredContent": data, "isError": error}


# What the tools give of an offer, of a person found.

def _clean(text, limit=FIELD_MAX):
    return clean_text(text or "", limit)


def _annotated(user):
    """`user`'s scores with their standing verdict and their application, as « Mes offres » reads them."""
    latest = (Feedback.objects.filter(user=user, offer_id=OuterRef("offer_id"), cancelled=False)
              .order_by("-created_at", "-pk"))
    application = Application.objects.filter(user=user, offer_id=OuterRef("offer_id"))
    return (Score.objects.filter(user=user)
            .annotate(verdict=Subquery(latest.values("verdict")[:1]),
                      status=Subquery(application.values("status")[:1]),
                      note=Subquery(application.values("note")[:1]))
            .select_related("offer__source"))


def _live(scores, now):
    return scores.filter(Q(offer__expires_at__isnull=True) | Q(offer__expires_at__gt=now))


# plans/2026-11-29-mode-freelance.md: the type of offer, and for a mission its length and client, in French words.
OFFER_TYPE_NAMES = {JobOffer.OfferType.JOB: "emploi", JobOffer.OfferType.MISSION: "mission"}
CLIENT_NAMES = {JobOffer.Intermediary.DIRECT: "direct", JobOffer.Intermediary.INTERMEDIARY: "intermediaire"}


def _offer(score):
    offer = score.offer
    row = {
        "id": offer.pk, "titre": _clean(offer.title), "employeur": _clean(offer.employer),
        "lieu": _clean(offer.location), "contrat": _clean(offer.contract, 100),
        "publiee_le": timezone.localtime(offer.published_at).date().isoformat() if offer.published_at else "",
        "resume": clean_text(offer.summary, SUMMARY_MAX, sentences=True),
        "source": offer.source.name, "attribution": offer.attribution, "lien": deck.safe_link(offer.origin_url),
        "avis": VERDICT_NAMES.get(score.verdict, ""),
    }
    if score.imported:  # a neutral row of the import: no score nor reason to show, only where it comes from
        row["origine"] = "ancien outil"
    else:
        row["note"], row["raison"] = score.score, clean_text(score.reason, REASON_MAX)
    row["type"] = OFFER_TYPE_NAMES.get(offer.offer_type, "")
    if offer.is_mission:
        row["duree_mission"] = _clean(offer.mission_duration, 60)
        row["client"] = CLIENT_NAMES.get(offer.intermediary, "inconnu")
    if score.status is not None:
        row["candidature"] = {"statut": STATUS_NAMES[score.status], "note": score.note or ""}
    return row


def _mail(contact):
    if contact.mail_state != Contact.Mail.FOUND:
        return "introuvable" if contact.mail_state == Contact.Mail.MISSING else ""
    try:
        validate_email(contact.email)
    except ValidationError:
        return ""
    return contact.email


def _person(contact):
    linkedin = contact.linkedin_url if contact_rules.LINKEDIN_URL.fullmatch(contact.linkedin_url or "") else ""
    return {"id": contact.pk, "nom": _clean(contact.name, contact_rules.NAME_MAX),
            "poste": _clean(contact.job_title, contact_rules.JOB_TITLE_MAX), "raison": REASONS.get(contact.reason, ""),
            "linkedin": linkedin, "mail": _mail(contact)}


def _people(user, offer_id):
    return [_person(contact) for contact in
            Contact.objects.filter(application__user=user, application__offer_id=offer_id)]


def _score(user, offer_id):
    score = _annotated(user).filter(offer_id=offer_id).first()
    if score is None:
        raise ToolError(NOT_FOUND)
    return score


def _yes(user, offer_id, what):
    score = _score(user, offer_id)
    if score.verdict != Feedback.Verdict.YES:
        raise ToolError(f"{what} ne se fait que pour une offre en oui : appelez d’abord donner_avis avec l’avis oui, "
                        "si la personne le veut.")
    return score


def _site(name):
    return f"{oauth.issuer()}{reverse(name)}"


# Reading.

def _list(scores, limit):
    return {"offres": [_offer(score) for score in scores[:limit]], "total": scores.count()}


def nouveautes(grant, arguments):
    now = timezone.now()
    if "depuis" in arguments:
        try:
            since = date.fromisoformat(arguments["depuis"])
        except ValueError:
            raise ToolError("La date doit s’écrire AAAA-MM-JJ.") from None
        since = max(since, timezone.localdate(now) - OLDEST)
    else:
        since = timezone.localdate(now) - timedelta(days=1)
    start = timezone.make_aware(datetime.combine(since, time.min))
    scores = (_live(_annotated(grant.user), now)
              .filter(offer__collected_at__gte=start, score__gte=arguments.get("note_min", deck.SHOW_MIN))
              .order_by("-score", "-offer__collected_at", "-pk"))
    return _list(scores, arguments.get("limite", LIMIT_DEFAULT))


def chercher_offres(grant, arguments):
    scores = _live(_annotated(grant.user), timezone.now()).filter(score__gte=arguments.get("note_min", 1))
    words = fold(arguments.get("texte", ""))
    if words:
        scores = scores.filter(Q(offer__title_folded__icontains=words) | Q(offer__employer__icontains=words)
                               | Q(offer__title__icontains=arguments["texte"].strip()))
    verdict = arguments.get("avis")
    if verdict == "sans_avis":
        scores = scores.filter(verdict__isnull=True)
    elif verdict:
        scores = scores.filter(verdict=VERDICTS[verdict])
    return _list(scores.order_by("-score", "-offer__collected_at", "-pk"), arguments.get("limite", LIMIT_DEFAULT))


def offre(grant, arguments):
    score = _score(grant.user, arguments["offre_id"])
    row = _offer(score)
    row["personnes"] = _people(grant.user, score.offer_id)
    application = Application.objects.filter(user=grant.user, offer_id=score.offer_id).first()
    row["recherche_en_cours"] = application is not None and contact_tasks.running(application) is not None
    return row


def _own_or_checked(own_text, written, own):
    """The person's own text as they wrote it; Claude's checked again."""
    if own:
        return own_text.strip()
    return clean_text(written, SUMMARY_TEXT_MAX, sentences=True)


def mon_profil(grant, arguments):
    profile = type(grant.user).objects.get(pk=grant.user.pk).profile
    own = bool(profile.summary_text.strip())
    written = " ".join(sentence["text"] for sentence in profile.summary_sentences)
    rows = [{"question": label, "reponse": text} for key, label, text in summary.answer_rows(profile) if key != "cv"]
    return {"synthese": _own_or_checked(profile.summary_text, written, own),
            "synthese_apprise": _own_or_checked(profile.learned_summary, profile.learned_summary,
                                                profile.learned_summary_own),
            "reponses": rows, "offres_a_trier": deck.deck_count(grant.user, timezone.now()),
            "modifier": _site("onboarding:my_search")}


# Writing.

def _give(user, offer_id, verdict):
    try:
        deck.give(user, offer_id, verdict)
    except Score.DoesNotExist:
        raise ToolError(NOT_FOUND) from None
    except deck.CapReached:
        raise ToolError("Trop d’avis donnés aujourd’hui. Réessayez demain.") from None


def donner_avis(grant, arguments):
    _give(grant.user, arguments["offre_id"], VERDICTS[arguments["avis"]])
    return {"offre_id": arguments["offre_id"], "avis": arguments["avis"]}


def suivre(grant, arguments):
    offer_id = arguments["offre_id"]
    _give(grant.user, offer_id, Feedback.Verdict.YES)
    current = Application.objects.filter(user=grant.user, offer_id=offer_id).first()
    note = arguments["note"].strip() if "note" in arguments else (current.note if current else "")
    deck.follow(grant.user, offer_id, STATUSES[arguments["statut"]], note)
    return {"offre_id": offer_id, "avis": "oui", "statut": arguments["statut"], "note": note}


def _contact(user, offer_id, person_id):
    contact = (Contact.objects.select_related("application")
               .filter(pk=person_id, application__user=user, application__offer_id=offer_id).first())
    if contact is None:
        raise ToolError("Personne introuvable pour cette offre.")
    return contact


def preparer_message(grant, arguments):
    score = _yes(grant.user, arguments["offre_id"], "Préparer un message")
    contact = _contact(grant.user, score.offer_id, arguments["personne_id"]) if "personne_id" in arguments else None
    if not oauth.take_message(grant):
        raise ToolError(f"Vous avez préparé {oauth.MESSAGES_PER_DAY} messages aujourd’hui par cet assistant. "
                        "Réessayez demain.")
    try:
        texts = message.prepare(grant.user, score.offer, (contact.first_name, contact.job_title) if contact else None)
    except message.Failed as failure:
        raise ToolError(message.MESSAGES[failure.code]) from None
    to = _mail(contact) if contact else ""
    return {**texts, "destinataire": to if "@" in to else "", "mailto": message.mailto(texts, to),
            "consigne": SEND_RULE}


def _usable_key(user):
    state = keys.state(user)
    if not state.connected or state.refused:
        raise ToolError("Il faut la clé treg de la personne, ou elle est refusée. Elle se donne dans The Good Job : "
                        f"{_site('treg:connect')}")


def _search_state(user, application, extra=None):
    """What the agent reads after trouver_decideur or voir_mail: running, or done with the people found."""
    if contact_tasks.running(application) is not None:
        return {"etat": "en_cours", "conseil": "La recherche prend jusqu’à une minute : rappelez offre ensuite.",
                **(extra or {})}
    last = ContactSearch.objects.filter(application=application).first()  # newest first
    answer = {"etat": "fait", "personnes": _people(user, application.offer_id), **(extra or {})}
    if last is not None and last.outcome in SEARCH_MESSAGES:
        answer["message"] = SEARCH_MESSAGES[last.outcome]
    return answer


def _begin(user, application, kind, contact=None):
    try:
        contact_tasks.begin(user, application, kind, contact)
    except contact_tasks.AlreadyRunning:
        pass
    except contact_tasks.CapReached:
        raise ToolError("Limite de recherches atteinte aujourd’hui. Réessayez demain.") from None


def trouver_decideur(grant, arguments):
    score = _yes(grant.user, arguments["offre_id"], "Trouver qui recrute")
    if not score.offer.employer.strip():
        raise ToolError("Cette offre ne nomme pas son employeur : personne à chercher.")
    _usable_key(grant.user)
    application, _ = Application.objects.get_or_create(user=grant.user, offer_id=score.offer_id)
    # An agent polls: a search is run again only past a day, never while one runs or once people were found.
    recent = ContactSearch.objects.filter(application=application, kind=ContactSearch.Kind.PEOPLE,
                                          started_at__gte=timezone.now() - RETRY_AFTER).exists()
    if not recent and not application.contacts.exists():
        _begin(grant.user, application, ContactSearch.Kind.PEOPLE)
    return _search_state(grant.user, application)


def voir_mail(grant, arguments):
    contact = _contact(grant.user, arguments["offre_id"], arguments["personne_id"])
    if contact.mail_state == Contact.Mail.UNKNOWN:
        _usable_key(grant.user)
        if contact_tasks.running(contact.application) is None:
            _begin(grant.user, contact.application, ContactSearch.Kind.MAIL, contact)
    if contact_tasks.running(contact.application) is not None:
        return _search_state(grant.user, contact.application)
    return {"etat": "fait", "personne": _person(contact)}


TOOLS = (
    Tool("nouveautes", "Nouvelles offres",
         "Les offres notées pour la personne, collectées depuis une date (hier par défaut), de la meilleure note à la "
         "moins bonne. Chaque offre a son avis et sa candidature quand il y en a.",
         nouveautes, {"depuis": _string("Date AAAA-MM-JJ (hier par défaut).", 10), "note_min": FLOOR, "limite": LIMIT},
         read_only=True),
    Tool("chercher_offres", "Chercher dans mes offres",
         "Cherche parmi les offres notées de la personne : un mot du titre ou de l’employeur, une note minimale, un avis "
         "(oui, peut_etre, non, sans_avis).",
         chercher_offres, {"texte": _string("Mot du titre ou de l’employeur.", TEXT_MAX), "note_min": FLOOR,
                           "avis": _string("Avis donné.", 10, ("oui", "peut_etre", "non", "sans_avis")),
                           "limite": LIMIT},
         read_only=True),
    Tool("offre", "Détail d’une offre",
         "Le détail d’une offre : note et raison, résumé, lien vers l’annonce, avis, candidature et personnes trouvées.",
         offre, {"offre_id": OFFER_ID}, ("offre_id",), read_only=True),
    Tool("mon_profil", "Ma recherche",
         "La synthèse de la recherche de la personne, ce que ses avis en ont appris et ses réponses au questionnaire.",
         mon_profil, read_only=True),
    Tool("donner_avis", "Donner un avis",
         "Donne l’avis de la personne sur une offre : oui, peut_etre ou non. Le tri apprend de ces avis.",
         donner_avis, {"offre_id": OFFER_ID, "avis": _string("L’avis.", 10, tuple(VERDICTS))},
         ("offre_id", "avis"), idempotent=True),
    Tool("suivre", "Suivre une candidature",
         "Note le statut d’une candidature (a_postuler, envoyee, entretien, offre_recue, acceptee, refusee) et, si "
         "donnée, remplace la note de la personne. Met l’avis oui. Après un envoi, statut envoyee.",
         suivre, {"offre_id": OFFER_ID, "statut": _string("Le statut.", 12, tuple(STATUSES)),
                  "note": _string("La note de la personne (remplace l’ancienne).", Application.NOTE_MAX)},
         ("offre_id", "statut"), destructive=True, idempotent=True),
    Tool("preparer_message", "Préparer un message",
         "Écrit un objet, un mail et un message LinkedIn de candidature pour une offre en oui, à une personne trouvée "
         "si donnée. Chaque appel coûte un appel à Claude sur le compte OpenRouter de la personne. N’envoie rien.",
         preparer_message, {"offre_id": OFFER_ID, "personne_id": PERSON_ID}, ("offre_id",), open_world=True),
    Tool("trouver_decideur", "Trouver qui recrute",
         "Cherche qui recrute chez l’employeur d’une offre en oui (recrutement, métier, direction). Dépense des crédits "
         "treg de la personne ; la recherche prend jusqu’à une minute, rappelez offre pour le résultat.",
         trouver_decideur, {"offre_id": OFFER_ID}, ("offre_id",), open_world=True),
    Tool("voir_mail", "Voir son mail",
         "Cherche le mail d’une personne trouvée, une seule fois. Dépense des crédits treg de la personne.",
         voir_mail, {"offre_id": OFFER_ID, "personne_id": PERSON_ID}, ("offre_id", "personne_id"), open_world=True),
)
BY_NAME = {tool.name: tool for tool in TOOLS}
