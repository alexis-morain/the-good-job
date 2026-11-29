"""« Trouver qui recrute » and « Voir son mail » on the « Oui » tab of « Mes offres » (plan 2026-11-28, 4.3). The search
runs in a thread (contacts.tasks); the page shows its state and a script polls it, then reloads the page. Only the
person's own applications: a contact of another account is a 404."""
from dataclasses import dataclass, field

from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from contacts import caps, tasks
from contacts.models import Contact, ContactSearch
from matching import deck
from matching.models import Application, Feedback
from matching.views import sorter
from treg import keys
from treg.views import MAIL_COST, SEARCH_COST

Outcome = ContactSearch.Outcome
# What the page says of the last search of an offer. Never treg's nor a provider's own words.
MESSAGES = {
    Outcome.NO_DOMAIN: "Nous n’avons pas trouvé le site de cet employeur, donc personne à chercher.",
    Outcome.NONE: "Personne de pertinent trouvé chez cet employeur.",
    Outcome.KEY: "treg a refusé votre clé.",
    Outcome.UNAVAILABLE: "treg n’a pas répondu. Réessayez plus tard.",
    Outcome.CRASH: "La recherche n’a pas abouti. Réessayez plus tard.",
    Outcome.STALE: "La recherche n’a pas abouti. Réessayez plus tard.",
}


@dataclass
class Finder:
    """What _contacts.html shows for one offer of the « Oui » tab."""

    usable: bool
    left: dict
    contacts: list = field(default_factory=list)
    running: bool = False
    message: str = ""
    search_cost: str = SEARCH_COST
    mail_cost: str = MAIL_COST

    @property
    def searches_left(self):
        return self.left[caps.SEARCH] > 0

    @property
    def mails_left(self):
        return self.left[caps.MAIL] > 0

    @property
    def searches_per_day(self):
        return caps.SEARCHES_PER_DAY

    @property
    def mails_per_day(self):
        return caps.MAILS_PER_DAY


def _usable(user):
    state = keys.state(user)
    return state.connected and not state.refused


def decorate(user, scores):
    """Set `score.finder` on each score of the « Oui » tab, from the person's own applications only."""
    scores = list(scores)
    if not scores:
        return
    usable, left = _usable(user), caps.left(user)
    applications = {application.offer_id: application for application in
                    Application.objects.filter(user=user, offer_id__in=[score.offer_id for score in scores])}
    for application in applications.values():
        tasks.running(application)  # closes a stale search before the page says « en cours »
    contacts, searches = {}, {}
    for contact in Contact.objects.filter(application__in=applications.values()):
        contacts.setdefault(contact.application_id, []).append(contact)
    for search in ContactSearch.objects.filter(application__in=applications.values()):  # newest first
        searches.setdefault(search.application_id, search)
    for score in scores:
        application = applications.get(score.offer_id)
        search = searches.get(application.pk) if application else None
        finder = Finder(usable, left, contacts.get(application.pk, []) if application else [])
        if search is not None:
            finder.running = search.state == ContactSearch.State.RUNNING
            if not finder.running and not (search.kind == ContactSearch.Kind.MAIL and search.outcome == Outcome.NONE):
                finder.message = MESSAGES.get(search.outcome, "")
        score.finder = finder


def _back(offer_id):
    response = redirect(f"{reverse('matching:history')}?avis={Feedback.Verdict.YES}#offre-{offer_id}")
    response.status_code = 303
    return response


def _to_treg():
    response = redirect(f"{reverse('treg:connect')}?retour=offres")
    response.status_code = 303
    return response


def _start(request, application, kind, contact=None):
    try:
        tasks.begin(request.user, application, kind, contact)
    except tasks.AlreadyRunning:
        pass
    except tasks.CapReached:
        return HttpResponse(status=429)
    return _back(application.offer_id)


@never_cache
@require_POST
@sorter
def find(request, offer_id):
    """Start the search of the people of one « Oui » offer with a named employer."""
    score = deck.judged(request.user).filter(offer_id=int(offer_id)).first()
    if score is None or score.verdict != Feedback.Verdict.YES or not score.offer.employer.strip():
        return HttpResponse(status=404)
    if not _usable(request.user):
        return _to_treg()
    application, _ = Application.objects.get_or_create(user=request.user, offer_id=score.offer_id)
    return _start(request, application, ContactSearch.Kind.PEOPLE)


@never_cache
@require_POST
@sorter
def mail(request, offer_id, contact_id):
    """Start the search of one person's mail, once: a mail found or missing is not searched again."""
    contact = (Contact.objects.select_related("application")
               .filter(pk=int(contact_id), application__user=request.user, application__offer_id=int(offer_id),
                       mail_state=Contact.Mail.UNKNOWN).first())
    if contact is None:
        return HttpResponse(status=404)
    if not _usable(request.user):
        return _to_treg()
    return _start(request, contact.application, ContactSearch.Kind.MAIL, contact)


@never_cache
@require_safe
@sorter
def state(request, offer_id):
    """{"running": bool} for the script of the page."""
    application = Application.objects.filter(user=request.user, offer_id=int(offer_id)).first()
    return JsonResponse({"running": application is not None and tasks.running(application) is not None})
