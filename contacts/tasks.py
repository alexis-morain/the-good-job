"""Background runs of contacts.chain (plan 2026-11-28, section 8: a search takes up to a minute). A thread of the web
process, no queue: the state lives in ContactSearch, the page polls it, and a thread that dies leaves a search that
fail_stale() closes after ContactSearch.STALE_AFTER."""
import threading

from django.db import close_old_connections, transaction
from django.utils import timezone

from contacts import caps, chain
from contacts.models import ContactSearch


class AlreadyRunning(Exception):
    """A search of this application is still running."""


class CapReached(Exception):
    """The account has used its searches or mails of the day."""


def _thread(target, *args):
    try:
        target(*args)
    finally:
        close_old_connections()


def spawn(target, *args):
    threading.Thread(target=_thread, args=(target, *args), daemon=True, name="contacts").start()


def running(application):
    """The search of `application` still running, None without one (stale ones closed first)."""
    ContactSearch.objects.filter(application=application).fail_stale(timezone.now())
    return ContactSearch.objects.filter(application=application, state=ContactSearch.State.RUNNING).first()


def begin(user, application, kind, contact=None):
    """Count the click in the day's cap and start the search in a thread once the transaction commits. Raises
    AlreadyRunning or CapReached, then nothing is counted nor started."""
    with transaction.atomic():
        if running(application) is not None:
            raise AlreadyRunning
        if not caps.take(user, caps.MAIL if kind == ContactSearch.Kind.MAIL else caps.SEARCH):
            raise CapReached
        search = ContactSearch.objects.create(user=user, application=application, kind=kind, contact=contact)
        transaction.on_commit(lambda: spawn(chain.run, search.pk))
    return search
