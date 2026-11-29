"""« Brancher treg »: paste the key, checked by a free call before it is stored (plan 2026-11-28, contract 4.1)."""
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST

from accounts.views import private_headers, signed_in
from treg import client, keys
from treg.forms import KeyForm

# Where the screen sends the person back once the key is stored: a fixed allowlist, never a URL from the request.
BACK = {"offres": "matching:history"}
# What the screen says of each refusal. Never treg's own body (team-level wording, links to its dashboard).
REFUSALS = {
    client.REJECTED: "treg refuse cette clé. Vérifiez que vous avez copié la clé entière, ou créez-en une autre.",
    client.CREDIT: "Il n’y a pas de crédit derrière cette clé. Ajoutez du crédit sur treg.to, puis recommencez.",
}
UNAVAILABLE = "treg ne répond pas pour l’instant. Réessayez dans quelques minutes."
# Estimates shown on the screen (probe of 28/11): a search of people, a mail found.
SEARCH_COST = "0,01 $"
MAIL_COST = "0,03 $"


def _context(request, form):
    state = keys.state(request.user)
    return {"form": form, "state": state, "back": request.GET.get("retour", "") if request.GET.get("retour") in BACK
            else "", "search_cost": SEARCH_COST, "mail_cost": MAIL_COST}


@sensitive_post_parameters("key")
@sensitive_variables("key")
@private_headers
@signed_in
@require_http_methods(["GET", "POST"])
def connect(request):
    form = KeyForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        key = form.cleaned_data["key"]
        try:
            keys.check(key)
        except client.KeyRefused as refusal:
            form.add_error("key", REFUSALS[refusal.kind])
        except client.Unavailable:
            form.add_error("key", UNAVAILABLE)
        else:
            keys.store(request.user.pk, key)
            back = BACK.get(request.GET.get("retour", ""))
            return redirect(back or "treg:connect")
    return render(request, "treg/connect.html", _context(request, form))


@private_headers
@signed_in
@require_POST
def recheck(request):
    """"Vérifier de nouveau" for a refused key: a free call, the refusal ends if treg takes the key."""
    credential = keys.read(request.user.pk)
    if credential is not None:
        try:
            keys.check(credential.key)
        except client.TregError:
            pass
        else:
            keys.clear_refusal(request.user)
    return redirect("treg:connect")


@private_headers
@signed_in
@require_POST
def disconnect(request):
    keys.disconnect(request.user)
    return redirect("onboarding:my_data")
