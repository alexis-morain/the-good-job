"""A person's treg key: sealed storage, the call on it, and what a refusal does (plan 2026-11-28, contract 4.1).

Calqued on accounts/openrouter.py. The key spends the person's own money: sealed with MultiFernet, with the Fernet keys
of OPENROUTER_KEYS_FERNET (the first seals, all of them open; one variable seals every key a person gives us), opened
only to make a call, never shown, logged, mailed nor put in the journal. Its SHA-256 is kept beside it and checked at
each opening, so a row copied from another account does not open.

treg has no PKCE: the person pastes the key, `check()` tries it on a free call before it is stored. A 401 or 402 from
treg marks the row refused and no call goes on it until the person checks it again or pastes a new one: nothing is
tried again by itself, no mail goes.
"""
import hashlib
import hmac
import re
from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from accounts import journal
from treg import client
from treg.models import TregKey

# What a pasted key may look like: no space, no accent, a bounded length. treg's own format is not published.
KEY_SHAPE = re.compile(r"[A-Za-z0-9_.:+/=-]{16,300}")
# The free call that checks a key (hunter's domain finder costs nothing).
CHECK_QUERY = {"company": "thegoodjob", "limit": 1}


class NotConnected(Exception):
    """No usable key: none was given, or treg refused it and it was not checked since."""


@dataclass(frozen=True)
class Credential:
    key: str = field(repr=False)
    fingerprint: str
    user_pk: int


@dataclass(frozen=True)
class State:
    """What the pages say of the key: never the key itself."""

    connected: bool
    connected_at: object = None
    refused: str = ""  # "", client.REJECTED or client.CREDIT


def fingerprint_of(key):
    return hashlib.sha256(key.encode()).hexdigest()


def looks_like_a_key(text):
    return bool(KEY_SHAPE.fullmatch(text or ""))


def _fernet():
    keys = settings.OPENROUTER_KEYS_FERNET
    if not keys:
        raise ImproperlyConfigured("OPENROUTER_KEYS_FERNET is not set: it seals the treg keys too.")
    return MultiFernet([Fernet(key) for key in keys])


def state(user):
    row = TregKey.objects.filter(user_id=user.pk).only("connected_at", "refused_kind", "refused_since").first()
    if row is None:
        return State(connected=False)
    return State(True, row.connected_at, row.refused_kind if row.refused_since else "")


@sensitive_variables("key")
def check(key):
    """Try `key` on a free call. Raises client.KeyRefused or client.Unavailable; nothing is stored."""
    client.call(key, client.DOMAINS, query=CHECK_QUERY)


@sensitive_variables("key")
def store(user_pk, key):
    """Seal `key` for the account, replacing any earlier one; a new key ends a refusal."""
    values = {"encrypted_key": _fernet().encrypt(key.encode()).decode(), "fingerprint": fingerprint_of(key),
              "connected_at": timezone.now(), "refused_since": None, "refused_kind": ""}
    TregKey.objects.update_or_create(user_id=user_pk, defaults=values)


@sensitive_variables("key", "plain")
def read(user_pk):
    """The Credential of the account, or None without a key. Raises InvalidToken when the row cannot be opened."""
    row = TregKey.objects.filter(user_id=user_pk).first()
    if row is None:
        return None
    plain = _fernet().decrypt(row.encrypted_key.encode())
    try:
        key = plain.decode()
    except UnicodeDecodeError:
        raise InvalidToken from None
    if not hmac.compare_digest(fingerprint_of(key).encode(), row.fingerprint.encode()):
        raise InvalidToken
    return Credential(key, row.fingerprint, user_pk)


def refuse(credential, kind):
    """Remember treg's refusal of `credential`, only if the row still holds that key."""
    TregKey.objects.filter(user_id=credential.user_pk, fingerprint=credential.fingerprint).update(
        refused_since=timezone.now(), refused_kind=kind)


def clear_refusal(user):
    """The person's key went through a check again (they added credit): calls may go on it."""
    TregKey.objects.filter(user_id=user.pk).update(refused_since=None, refused_kind="")


@sensitive_variables("credential")
def call(user, endpoint, **options):
    """client.call() on the key of `user`. Raises NotConnected without a usable key (none, or refused and not
    checked since), client.KeyRefused (then remembered on the row) or client.Unavailable."""
    if TregKey.objects.filter(user_id=user.pk, refused_since__isnull=False).exists():
        raise NotConnected
    credential = read(user.pk)
    if credential is None:
        raise NotConnected
    try:
        return client.call(credential.key, endpoint, **options)
    except client.KeyRefused as refusal:
        refuse(credential, refusal.kind)
        raise


def disconnect(user, *, before=None, replay=False):
    """Erase the key of `user`; True when there was one. A person's disconnection leaves a line in the account
    journal, so that a restored backup does not bring the key back; its replay leaves none."""
    rows = TregKey.objects.filter(user_id=user.pk)
    if before is not None:
        rows = rows.filter(connected_at__lt=before)
    erased = bool(rows.delete()[0])
    if erased and not replay:
        journal.record(journal.TREG_DISCONNECTION, user.pk, user.email)
    return erased
