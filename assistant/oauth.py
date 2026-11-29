"""OAuth 2.1 of the connector (plan 2026-11-29, D5, D6 and contract S1 to S4, S8, S10).

Authorization code with PKCE S256 only, dynamic registration (RFC 7591), metadata (RFC 8414, RFC 9728), revocation
(RFC 7009), `iss` in the answer (RFC 9207). Codes and tokens are opaque, kept as their SHA-256. A replayed code or
refresh token ends the whole connection (OAuth 2.1, 4.3.1 and 4.14.2). No value sent by a client is ever echoed in
an error nor written to a log.
"""
import base64
import hashlib
import logging
import re
import secrets
from datetime import timedelta
from urllib.parse import unquote_plus, urlsplit

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from accounts import journal
from assistant.models import AuthorizationCode, Client, Grant, Token
from onboarding import redact

SCOPE = "candidatures"
OFFLINE = "offline_access"  # announced so that ChatGPT asks for a refresh token; refresh tokens are always given
SCOPES = (SCOPE, OFFLINE)
CODE_TTL = timedelta(minutes=5)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
REQUEST_TTL = timedelta(minutes=15)  # an authorization request waiting in the session for sign-in and consent
CLIENT_UNUSED = timedelta(days=7)  # a client without any connection is erased after that
NAME_MAX = 60
REDIRECT_MAX = 500
REDIRECTS_MAX = 5
REGISTRATIONS_PER_HOUR = 20
REGISTRATIONS_PER_DAY = 200
GRANTS_PER_ACCOUNT = 10
CALLS_PER_MINUTE = 60
CALLS_PER_DAY = 2000
MESSAGES_PER_DAY = 30
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
GRANT_TYPES = ["authorization_code", "refresh_token"]
CHALLENGE = re.compile(r"[A-Za-z0-9_-]{43,128}\Z")
VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}\Z")
NAME_REFUSED = re.compile(r"[^\w .'’()-]")
NO_NAME = "Assistant sans nom"
ACCESS_PREFIX, REFRESH_PREFIX, CODE_PREFIX = "tgj_at_", "tgj_rt_", "tgj_code_"

logger = logging.getLogger(__name__)


class OAuthError(Exception):
    """An RFC 6749 error: `error` is its code, `description` a fixed French sentence, never a value from the request."""

    def __init__(self, error, description="", status=400):
        super().__init__(error)
        self.error, self.description, self.status = error, description, status


def issuer():
    return settings.SITE_URL


def resource():
    """The connector's URL, also the only audience of its tokens (RFC 8707)."""
    return f"{settings.SITE_URL}/mcp"


def same_resource(value):
    return value.rstrip("/") == resource()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _secret(prefix):
    return prefix + secrets.token_urlsafe(32)


def new_client_id():
    return secrets.token_urlsafe(16)


# Registration (RFC 7591, contract S4).

def _loopback(host):
    return (host or "").lower() in LOOPBACK


def check_redirect(uri):
    """True for an https:// address with a host, or http:// on the loopback; never a fragment nor credentials."""
    if not isinstance(uri, str) or not uri or len(uri) > REDIRECT_MAX or "#" in uri or redact.strip_invisible(uri) != uri:
        return False
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018, raises on a malformed port
    except ValueError:
        return False
    if parts.username is not None or parts.password is not None or "@" in parts.netloc or not parts.hostname:
        return False
    if any(char.isspace() for char in uri):
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and _loopback(parts.hostname))


def clean_name(value):
    text = redact.strip_invisible(value if isinstance(value, str) else "")
    text = " ".join(NAME_REFUSED.sub(" ", text).split())[:NAME_MAX].strip()
    return text or NO_NAME


def registration_capped(now):
    return (Client.objects.filter(created_at__gte=now - timedelta(hours=1)).count() >= REGISTRATIONS_PER_HOUR
            or Client.objects.filter(created_at__gte=now - timedelta(days=1)).count() >= REGISTRATIONS_PER_DAY)


def register(metadata):
    """A new Client from the metadata a client sent: (client, secret), the secret None for a public client. Raises
    OAuthError (invalid_redirect_uri, invalid_client_metadata)."""
    if not isinstance(metadata, dict):
        raise OAuthError("invalid_client_metadata", "Le corps doit être un objet JSON.")
    uris = metadata.get("redirect_uris")
    if (not isinstance(uris, list) or not 1 <= len(uris) <= REDIRECTS_MAX
            or not all(check_redirect(uri) for uri in uris)):
        raise OAuthError("invalid_redirect_uri", "Adresses de retour refusées : https, ou http en local seulement.")
    method = metadata.get("token_endpoint_auth_method", Client.AuthMethod.NONE)
    if method not in Client.AuthMethod.values:
        raise OAuthError("invalid_client_metadata", "Méthode d’authentification non prise en charge.")
    grant_types = metadata.get("grant_types", GRANT_TYPES)
    if not isinstance(grant_types, list) or not set(grant_types) <= set(GRANT_TYPES):
        raise OAuthError("invalid_client_metadata", "Seuls authorization_code et refresh_token sont pris en charge.")
    if metadata.get("response_types", ["code"]) != ["code"]:
        raise OAuthError("invalid_client_metadata", "Seul le type de réponse code est pris en charge.")
    secret = None if method == Client.AuthMethod.NONE else secrets.token_urlsafe(32)
    client = Client.objects.create(client_id=new_client_id(), auth_method=method,
                                   secret_hash=digest(secret) if secret else "",
                                   name=clean_name(metadata.get("client_name")), redirect_uris=list(dict.fromkeys(uris)))
    return client, secret


def registration_answer(client, secret):
    answer = {"client_id": client.client_id, "client_id_issued_at": int(client.created_at.timestamp()),
              "client_name": client.name, "redirect_uris": client.redirect_uris, "grant_types": GRANT_TYPES,
              "response_types": ["code"], "token_endpoint_auth_method": client.auth_method,
              "scope": " ".join(SCOPES)}
    if secret:
        answer.update(client_secret=secret, client_secret_expires_at=0)
    return answer


def redirect_matches(client, uri):
    """`uri` is one of the client's addresses, exactly, or one on the loopback whatever its port (OAuth 2.1, 8.4.2)."""
    if not isinstance(uri, str) or not check_redirect(uri):
        return False
    if uri in client.redirect_uris:
        return True
    parts = urlsplit(uri)
    if not _loopback(parts.hostname):
        return False
    for registered in client.redirect_uris:
        known = urlsplit(registered)
        if (known.scheme, known.hostname, known.path, known.query) == (parts.scheme, parts.hostname, parts.path,
                                                                       parts.query):
            return True
    return False


# Authorization (contract S5).

def check_request(params):
    """The scope granted for an authorization request whose client and redirect are already checked. Raises
    OAuthError, to send back to the client."""
    if params.get("response_type") != "code":
        raise OAuthError("unsupported_response_type", "Seul le type de réponse code est pris en charge.")
    if params.get("code_challenge_method") != "S256" or not CHALLENGE.match(params.get("code_challenge", "")):
        raise OAuthError("invalid_request", "PKCE S256 obligatoire.")
    asked = (params.get("scope") or SCOPE).split()
    if not set(asked) <= set(SCOPES):
        raise OAuthError("invalid_scope", "Portée inconnue.")
    if params.get("resource") and not same_resource(params["resource"]):
        raise OAuthError("invalid_target", "Ressource inconnue.")
    return " ".join(scope for scope in SCOPES if scope in asked or scope == SCOPE)


def issue_code(user, client, redirect_uri, challenge, scope):
    code = _secret(CODE_PREFIX)
    AuthorizationCode.objects.create(code_hash=digest(code), user=user, client=client, redirect_uri=redirect_uri,
                                     code_challenge=challenge, scope=scope, expires_at=timezone.now() + CODE_TTL)
    return code


# Token endpoint (contract S2, S3, S6).

def client_from(request):
    """The client authenticated by the request (RFC 6749, 2.3.1). Raises OAuthError invalid_client (401)."""
    refused = OAuthError("invalid_client", "Client inconnu ou mal authentifié.", status=401)
    header = request.headers.get("Authorization", "")
    secret = None
    if header.startswith("Basic "):
        try:
            client_id, _, secret = base64.b64decode(header[6:], validate=True).decode().partition(":")
        except ValueError:
            raise refused from None
        client_id, secret = unquote_plus(client_id), unquote_plus(secret)
    else:
        client_id, secret = request.POST.get("client_id", ""), request.POST.get("client_secret")
    client = Client.objects.filter(client_id=client_id).first() if client_id else None
    if client is None:
        raise refused
    if client.auth_method != Client.AuthMethod.NONE and not (
            secret and constant_time_compare(digest(secret), client.secret_hash)):
        raise refused
    return client


def _pkce_ok(verifier, challenge):
    if not isinstance(verifier, str) or not VERIFIER.match(verifier):
        return False
    computed = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return constant_time_compare(computed, challenge)


def open_grant(user, client, scope):
    """A new connection; past GRANTS_PER_ACCOUNT, the oldest ones go."""
    grant = Grant.objects.create(user=user, client=client, scope=scope)
    keep = Grant.objects.filter(user=user).order_by("-created_at", "-pk").values_list("pk", flat=True)[
        :GRANTS_PER_ACCOUNT]
    Grant.objects.filter(user=user).exclude(pk__in=list(keep)).delete()
    return grant


def issue_tokens(grant):
    now = timezone.now()
    access, refresh = _secret(ACCESS_PREFIX), _secret(REFRESH_PREFIX)
    Token.objects.bulk_create([
        Token(grant=grant, kind=Token.Kind.ACCESS, token_hash=digest(access), expires_at=now + ACCESS_TTL),
        Token(grant=grant, kind=Token.Kind.REFRESH, token_hash=digest(refresh), expires_at=now + REFRESH_TTL)])
    return access, refresh


def token_answer(grant, access, refresh):
    return {"access_token": access, "token_type": "Bearer", "expires_in": int(ACCESS_TTL.total_seconds()),
            "refresh_token": refresh, "scope": grant.scope}


def _invalid_grant():
    return OAuthError("invalid_grant", "Code ou jeton invalide, expiré ou déjà utilisé.")


class _Replayed(Exception):
    """A used code or refresh token came back: its connection is revoked once the transaction is left."""

    def __init__(self, grant_id):
        super().__init__(grant_id)
        self.grant_id = grant_id


def _revoking_replays(function):
    """Run `function` in a transaction; on a replay, revoke the connection outside it (a rollback would undo it)."""
    def wrapped(*args, **kwargs):
        try:
            with transaction.atomic():
                return function(*args, **kwargs)
        except _Replayed as replay:
            if replay.grant_id:
                Grant.objects.filter(pk=replay.grant_id).delete()
                logger.warning("Code or refresh token replayed: connection %s revoked", replay.grant_id)
            raise _invalid_grant() from None
    return wrapped


@_revoking_replays
def exchange_code(client, code, redirect_uri, verifier, target=""):
    row = AuthorizationCode.objects.select_related("user").filter(code_hash=digest(code or "")).first()
    if row is None:
        raise _invalid_grant()
    now = timezone.now()
    if row.used_at is not None:
        raise _Replayed(row.grant_id)
    if (row.expires_at <= now or row.client_id != client.pk or row.redirect_uri != redirect_uri
            or not _pkce_ok(verifier, row.code_challenge) or not row.user.is_active):
        raise _invalid_grant()
    if target and not same_resource(target):
        raise OAuthError("invalid_target", "Ressource inconnue.")
    if not AuthorizationCode.objects.filter(pk=row.pk, used_at=None).update(used_at=now):
        raise _invalid_grant()
    grant = open_grant(row.user, client, row.scope)
    AuthorizationCode.objects.filter(pk=row.pk).update(grant=grant)
    return (grant, *issue_tokens(grant))


@_revoking_replays
def refresh(client, token):
    row = (Token.objects.select_related("grant__user")
           .filter(kind=Token.Kind.REFRESH, token_hash=digest(token or "")).first())
    if row is None:
        raise _invalid_grant()
    grant, now = row.grant, timezone.now()
    if grant.client_id != client.pk:
        raise _invalid_grant()
    if row.used_at is not None:
        raise _Replayed(grant.pk)
    if row.expires_at <= now or not grant.user.is_active:
        raise _invalid_grant()
    if not Token.objects.filter(pk=row.pk, used_at=None).update(used_at=now):
        raise _invalid_grant()
    Grant.objects.filter(pk=grant.pk).update(refreshed_at=now)
    return (grant, *issue_tokens(grant))


def revoke(client, token):
    """RFC 7009: the connection of `token` ends when it is `client`'s; anything else is a silent success."""
    row = Token.objects.select_related("grant").filter(token_hash=digest(token or "")).first()
    if row is not None and row.grant.client_id == client.pk:
        Grant.objects.filter(pk=row.grant_id).delete()


def authenticate(token):
    """The connection of a valid access token, None otherwise (unknown, expired, account inactive)."""
    if not isinstance(token, str) or not token.startswith(ACCESS_PREFIX) or len(token) > 100:
        return None
    row = (Token.objects.select_related("grant__user", "grant__client")
           .filter(kind=Token.Kind.ACCESS, token_hash=digest(token), expires_at__gt=timezone.now(),
                   grant__user__is_active=True).first())
    return row.grant if row else None


# Rate limits (contract S8), counted in the database: two gunicorn workers share nothing else.

def _roll(row, now):
    minute, day = now.replace(second=0, microsecond=0), timezone.localdate(now)
    if row.minute != minute:
        row.minute, row.minute_calls = minute, 0
    if row.day != day:
        row.day, row.day_calls, row.day_messages = day, 0, 0


@transaction.atomic
def take_call(grant):
    """One more request for the connection; False, nothing counted, past CALLS_PER_MINUTE or CALLS_PER_DAY."""
    now = timezone.now()
    row = Grant.objects.select_for_update().get(pk=grant.pk)
    _roll(row, now)
    allowed = row.minute_calls < CALLS_PER_MINUTE and row.day_calls < CALLS_PER_DAY
    if allowed:
        row.minute_calls += 1
        row.day_calls += 1
        row.calls += 1
        row.last_used_at = now
    row.save(update_fields=["minute", "minute_calls", "day", "day_calls", "day_messages", "calls", "last_used_at"])
    return allowed


@transaction.atomic
def take_message(grant):
    """One more message prepared through the connection today; False past MESSAGES_PER_DAY."""
    row = Grant.objects.select_for_update().get(pk=grant.pk)
    _roll(row, timezone.now())
    allowed = row.day_messages < MESSAGES_PER_DAY
    row.day_messages += allowed
    row.save(update_fields=["minute", "minute_calls", "day", "day_calls", "day_messages"])
    return allowed


# Disconnection (contract S10) and purge (section 4).

def disconnect(user, grant_id=None, *, before=None, replay=False):
    """Erase `user`'s connection `grant_id` (all of them when None); True when one went. A person's disconnection
    leaves a line in the account journal, so that a restored backup does not bring the connection back."""
    rows = Grant.objects.filter(user_id=user.pk)
    if grant_id is not None:
        rows = rows.filter(pk=grant_id)
    if before is not None:
        rows = rows.filter(created_at__lt=before)
    erased = bool(rows.delete()[0])
    if erased and not replay:
        journal.record(journal.ASSISTANT_DISCONNECTION, user.pk, user.email)
    return erased


def purge(now, dry_run=False):
    """Expired codes and tokens, connections not refreshed for REFRESH_TTL, clients without a connection after
    CLIENT_UNUSED. Returns {name: count}."""
    groups = {
        "codes": AuthorizationCode.objects.filter(expires_at__lt=now),
        "jetons": Token.objects.filter(expires_at__lt=now),
        "connexions": Grant.objects.filter(refreshed_at__lt=now - REFRESH_TTL),
    }
    counts = {name: rows.count() for name, rows in groups.items()}
    if not dry_run:
        for rows in groups.values():
            rows.delete()
    clients = Client.objects.filter(created_at__lt=now - CLIENT_UNUSED, grants__isnull=True)
    counts["assistants"] = clients.count()  # in a dry run, without the clients the purged connections would free
    if not dry_run:
        clients.delete()
    return counts
