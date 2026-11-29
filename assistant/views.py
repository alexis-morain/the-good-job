"""OAuth endpoints, consent screen, « Brancher votre assistant » and the disconnection (plan 2026-11-29).

The token, registration and revocation endpoints and /mcp read neither cookie nor session: they are csrf_exempt and
authenticate by what the request carries (contract S6, S7). The consent screen is a normal page of the site, behind
the code sign-in, with its CSRF token.
"""
import json
import secrets
from functools import wraps
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from accounts.models import Profile
from accounts.views import private_headers, signed_in
from assistant import oauth
from assistant.models import Client, Grant
from onboarding import flow

SESSION_KEY = "assistant_authorize"
REQUEST_FIELDS = ("client_id", "redirect_uri", "state", "code_challenge", "scope")
MAX_BODY = 16 * 1024


def cors(view):
    """Readable by a client running in a browser: these answers carry no cookie and need none."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method == "OPTIONS":
            response = HttpResponse(status=204)
        else:
            response = view(request, *args, **kwargs)
        response["Access-Control-Allow-Origin"] = "*"
        response["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response["Access-Control-Allow-Headers"] = "Authorization, Content-Type, MCP-Protocol-Version"
        response["Access-Control-Expose-Headers"] = "WWW-Authenticate"
        return response
    return wrapped


def _json(data, status=200):
    response = JsonResponse(data, status=status)
    response["Cache-Control"] = "no-store"
    return response


def _error(exc):
    body = {"error": exc.error}
    if exc.description:
        body["error_description"] = exc.description
    return _json(body, exc.status)


# Metadata (RFC 8414, RFC 9728).

@cors
@require_http_methods(["GET", "HEAD", "OPTIONS"])
def authorization_server(request):
    site = settings.SITE_URL
    return JsonResponse({
        "issuer": oauth.issuer(),
        "authorization_endpoint": f"{site}/oauth/authorize",
        "token_endpoint": f"{site}/oauth/token",
        "registration_endpoint": f"{site}/oauth/register",
        "revocation_endpoint": f"{site}/oauth/revoke",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": oauth.GRANT_TYPES,
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": Client.AuthMethod.values,
        "revocation_endpoint_auth_methods_supported": Client.AuthMethod.values,
        "scopes_supported": list(oauth.SCOPES),
        "authorization_response_iss_parameter_supported": True,
        "service_documentation": f"{site}{reverse('assistant:plug')}",
    })


@cors
@require_http_methods(["GET", "HEAD", "OPTIONS"])
def protected_resource(request):
    return JsonResponse({
        "resource": oauth.resource(),
        "authorization_servers": [oauth.issuer()],
        "bearer_methods_supported": ["header"],
        "scopes_supported": list(oauth.SCOPES),
        "resource_name": "The Good Job",
        "resource_documentation": f"{settings.SITE_URL}{reverse('assistant:plug')}",
    })


# Registration (RFC 7591).

@csrf_exempt
@cors
@require_http_methods(["POST", "OPTIONS"])
def register(request):
    if len(request.body) > MAX_BODY:
        return _error(oauth.OAuthError("invalid_client_metadata", "Corps trop long."))
    if oauth.registration_capped(timezone.now()):
        return _json({"error": "temporarily_unavailable",
                      "error_description": "Trop d’enregistrements. Réessayez plus tard."}, 429)
    try:
        metadata = json.loads(request.body)
        client, secret = oauth.register(metadata)
    except ValueError:
        return _error(oauth.OAuthError("invalid_client_metadata", "Le corps doit être un objet JSON."))
    except oauth.OAuthError as exc:
        return _error(exc)
    return _json(oauth.registration_answer(client, secret), 201)


# Authorization and consent (contract S5).

def _back_to_client(redirect_uri, **params):
    """A redirect to the client's checked address, with `iss` (RFC 9207); empty values left out."""
    params = {key: value for key, value in {**params, "iss": oauth.issuer()}.items() if value}
    separator = "&" if urlsplit(redirect_uri).query else "?"
    response = HttpResponseRedirect(f"{redirect_uri}{separator}{urlencode(params)}")
    response["Cache-Control"] = "no-store"
    return response


def _refusal(request, title, text, status=400):
    return render(request, "assistant/refused.html", {"title": title, "text": text}, status=status)


@private_headers
@require_safe
def authorize(request):
    params = request.GET
    client = Client.objects.filter(client_id=params.get("client_id", "")).first()
    redirect_uri = params.get("redirect_uri", "")
    if client is None or not oauth.redirect_matches(client, redirect_uri):
        return _refusal(request, "Demande de connexion refusée",
                        "Cet assistant ou son adresse de retour nous sont inconnus. Recommencez la connexion depuis "
                        "votre assistant.")
    try:
        scope = oauth.check_request(params)
    except oauth.OAuthError as exc:
        return _back_to_client(redirect_uri, error=exc.error, error_description=exc.description,
                               state=params.get("state", ""))
    request.session[SESSION_KEY] = {
        "id": secrets.token_urlsafe(16), "client_id": client.client_id, "redirect_uri": redirect_uri,
        "state": params.get("state", "")[:500], "code_challenge": params["code_challenge"], "scope": scope,
        "at": timezone.now().isoformat()}
    return redirect("assistant:consent")


def pending_consent_url(request):
    """The consent screen when an authorization request waits in the session: where a sign-in goes next."""
    return reverse("assistant:consent") if request.session.get(SESSION_KEY) else None


def _pending(request):
    """The waiting request and its client, None when there is none, it expired or its client is gone."""
    pending = request.session.get(SESSION_KEY)
    if not isinstance(pending, dict):
        return None
    at = parse_datetime(pending.get("at", ""))
    if at is None or timezone.now() - at > oauth.REQUEST_TTL:
        return None
    client = Client.objects.filter(client_id=pending.get("client_id", "")).first()
    return (pending, client) if client else None


def _finished(user):
    profile = Profile.objects.filter(user_id=user.pk).first()
    return profile is not None and flow.is_finished(profile)


EXPIRED = ("Demande expirée", "Cette demande de connexion a expiré. Recommencez la connexion depuis votre assistant.")


@private_headers
@signed_in
@require_http_methods(["GET", "POST"])
def consent(request):
    waiting = _pending(request)
    if waiting is None:
        return _refusal(request, *EXPIRED)
    pending, client = waiting
    finished = _finished(request.user)
    if request.method == "POST":
        if not finished or request.POST.get("demande") != pending["id"]:
            return _refusal(request, *EXPIRED)
        del request.session[SESSION_KEY]
        if request.POST.get("decision") != "accorder":
            return _back_to_client(pending["redirect_uri"], error="access_denied",
                                   error_description="La personne a refusé.", state=pending["state"])
        code = oauth.issue_code(request.user, client, pending["redirect_uri"], pending["code_challenge"],
                                pending["scope"])
        return _back_to_client(pending["redirect_uri"], code=code, state=pending["state"])
    return render(request, "assistant/consent.html", {
        "client": client, "host": urlsplit(pending["redirect_uri"]).hostname, "finished": finished,
        "request_id": pending["id"], "resume_url": reverse("accounts:home"),
        "messages_per_day": oauth.MESSAGES_PER_DAY})


# Token and revocation (contract S2, S3, S6).

@csrf_exempt
@cors
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["POST", "OPTIONS"])
def token(request):
    grant_type = request.POST.get("grant_type")
    try:
        if grant_type not in oauth.GRANT_TYPES:
            raise oauth.OAuthError("unsupported_grant_type", "Seuls authorization_code et refresh_token.")
        client = oauth.client_from(request)
        if grant_type == "authorization_code":
            result = oauth.exchange_code(client, request.POST.get("code"), request.POST.get("redirect_uri"),
                                         request.POST.get("code_verifier"), request.POST.get("resource", ""))
        else:
            if request.POST.get("resource") and not oauth.same_resource(request.POST["resource"]):
                raise oauth.OAuthError("invalid_target", "Ressource inconnue.")
            result = oauth.refresh(client, request.POST.get("refresh_token"))
    except oauth.OAuthError as exc:
        response = _error(exc)
        if exc.status == 401:
            response["WWW-Authenticate"] = 'Basic realm="The Good Job"'
        return response
    return _json(oauth.token_answer(*result))


@csrf_exempt
@cors
@sensitive_post_parameters()
@sensitive_variables()
@require_http_methods(["POST", "OPTIONS"])
def revoke(request):
    try:
        client = oauth.client_from(request)
    except oauth.OAuthError as exc:
        return _error(exc)
    oauth.revoke(client, request.POST.get("token"))
    return _json({})


# « Brancher votre assistant » and the disconnection from « Mes données ».

def connections(user):
    """The person's connections, newest first, for « Mes données » and the page."""
    return list(Grant.objects.filter(user=user).select_related("client"))


@never_cache
@signed_in
@require_safe
def plug(request):
    return render(request, "assistant/plug.html", {
        "connector_url": oauth.resource(), "connections": connections(request.user),
        "finished": _finished(request.user)})


@never_cache
@signed_in
@require_POST
def disconnect(request, grant_id):
    get_object_or_404(Grant, pk=grant_id, user=request.user)
    oauth.disconnect(request.user, grant_id)
    back = "assistant:plug" if request.POST.get("retour") == "assistant" else "onboarding:my_data"
    response = redirect(back)
    response.status_code = 303
    return response
