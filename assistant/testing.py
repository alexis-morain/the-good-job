"""Test helpers: a PKCE pair, a registered client, a connection made directly (outside the consent screen)."""
import base64
import hashlib
import secrets

from assistant import oauth
from assistant.models import Client

REDIRECT = "https://assistant.example.fr/callback"


def pkce_pair():
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def make_client(name="Assistant fictif", redirect_uris=(REDIRECT,)):
    return Client.objects.create(client_id=oauth.new_client_id(), name=name, redirect_uris=list(redirect_uris))


def connect(user, client=None):
    """A connection of `user` and its tokens, as an exchange would give them: (grant, access, refresh)."""
    client = client or make_client()
    grant = oauth.open_grant(user, client, oauth.SCOPE)
    access, refresh = oauth.issue_tokens(grant)
    return grant, access, refresh
