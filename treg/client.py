"""The one place The Good Job talks to treg (https://treg.to), always on the key of the person it works for.

`call(key, endpoint, ...)` sends one request to https://treg.to/call/<endpoint> and gives back an Answer: the body as
treg relayed it, what it cost (X-Treg-Cost-Micro, micro-dollars) and its call id. Only the endpoints of ENDPOINTS can
be called. Bounded delays (TIMEOUTS), no redirection, no retry: each call may spend the person's money, so a failure goes back to
them rather than being tried again.

Whose refusal it is: treg stamps its own with `X-Treg-Error: 1`; without it the status is the provider's and says
nothing of the person's key (https://treg.to/skill.md, "When a call fails"). Only treg's 401 (the key is no good),
402 insufficient_balance and 403 funds_required (no credit) refuse the key (KeyRefused); everything else is
Unavailable, with a short code for the message shown.

Neither the key nor the body sent or received ever reaches a log line or an error message: the log names the
endpoint, the status and treg's error code, nothing else.

settings.TREG_ENGINE: "http" calls treg, "fake" (forced by `manage.py test`) answers by treg/fake.py.
"""
import logging
from dataclasses import dataclass, field

import httpx2
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.views.decorators.debug import sensitive_variables

logger = logging.getLogger(__name__)

BASE_URL = "https://treg.to/call/"
# Seconds per call. The searches run in a background thread (contacts/tasks.py), not in the request: anymailfinder
# answers in 12.7 s at the median and 59 s at p95 (probe of 28/11), the others in well under a second.
TIMEOUT = 15.0
SLOW_TIMEOUT = 60.0
# Bytes: past it the answer is refused unread.
MAX_ANSWER = 512_000

# Free: a company name to its domains, [{domain, company_name, email_count}] in `data`. companyenrich's autocomplete
# answered nothing for 20 French employers out of 20 (probe of 28/11), so it is not used.
DOMAINS = "hunter.x.domain-finder"
PEOPLE = "crawl4ai.people.search"
DECISION_MAKERS = "anymailfinder.people.decision_makers"
EMAIL = "treg.people.email.find"
ENDPOINTS = {DOMAINS: "GET", PEOPLE: "POST", DECISION_MAKERS: "POST", EMAIL: "POST"}
TIMEOUTS = {DECISION_MAKERS: SLOW_TIMEOUT}

# KeyRefused.kind: the key is no good (401), there is no credit behind it (402, 403 funds_required).
REJECTED, CREDIT = "rejected", "credit"
CREDIT_ERRORS = {"insufficient_balance", "funds_required", "own_key_required"}
# Unavailable.code for treg's own refusals that are not the key's.
LIMIT_ERRORS = {"member_spend_cap_reached", "trial_allowance_reached", "tag_spend_cap_reached"}


class TregError(Exception):
    """Base of the client's errors. Its message is a fixed code, never anything treg or the provider sent."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class KeyRefused(TregError):
    """treg refused the person's key: `kind` is REJECTED or CREDIT."""

    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


class Unavailable(TregError):
    """No answer to use: `code` is "timeout", "busy", "limit", "max_cost", "provider" or "bad_answer"."""


@dataclass(frozen=True)
class Answer:
    data: object = field(repr=False)
    cost_micro: int = 0
    call_id: str = ""


@sensitive_variables("key")
def call(key, endpoint, *, query=None, body=None, headers=None, max_cost=None):
    """One call of `endpoint` on `key`. `query` for a GET, `body` (JSON) for a POST, `headers` added to the
    request (X-Treg-Route-* options), `max_cost` in dollars as X-Treg-Route-Max-Cost. Raises ValueError for an
    endpoint outside ENDPOINTS, KeyRefused or Unavailable."""
    if endpoint not in ENDPOINTS:
        raise ValueError("endpoint not allowed")
    engine = settings.TREG_ENGINE
    if engine == "fake":
        from treg import fake
        return fake.answer(key, endpoint, query or {}, body or {}, headers or {})
    if engine != "http":
        raise ImproperlyConfigured("TREG_ENGINE must be http or fake.")
    return _http(key, endpoint, query, body, headers, max_cost)


@sensitive_variables("key", "sent_headers")
def _http(key, endpoint, query, body, headers, max_cost):
    method = ENDPOINTS[endpoint]
    sent_headers = {**(headers or {}), "X-Treg-Token": key, "Accept": "application/json",
                    "User-Agent": "TheGoodJob"}
    if max_cost is not None:
        sent_headers["X-Treg-Route-Max-Cost"] = str(max_cost)
    options = {"headers": sent_headers, "timeout": TIMEOUTS.get(endpoint, TIMEOUT), "follow_redirects": False}
    if method == "GET":
        options["params"] = query or {}
    else:
        options["json"] = body or {}
    try:
        response = httpx2.request(method, BASE_URL + endpoint, **options)
    except httpx2.HTTPError as error:
        logger.warning("treg %s: no answer (%s)", endpoint, type(error).__name__)
        raise Unavailable("timeout") from None
    return _read(endpoint, response)


def _read(endpoint, response):
    status = response.status_code
    if len(response.content) > MAX_ANSWER:
        logger.warning("treg %s: answer too large (status %s)", endpoint, status)
        raise Unavailable("bad_answer")
    try:
        data = response.json()
    except ValueError:
        data = None
    if 200 <= status < 300 and status != 202:
        if data is None:
            logger.warning("treg %s: unreadable answer (status %s)", endpoint, status)
            raise Unavailable("bad_answer")
        return Answer(data, _cost(response), response.headers.get("X-Treg-Call-Id", "")[:100])
    error = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), str) else ""
    error = error[:60]
    ours = response.headers.get("X-Treg-Error") == "1"
    logger.warning("treg %s: refused (status %s, %s%s)", endpoint, status, "treg" if ours else "provider",
                   f", {error}" if ours and error.isascii() and error.replace("_", "").isalnum() else "")
    if status == 202:
        raise Unavailable("busy")
    if not ours:
        raise Unavailable("provider")
    if status == 401:
        raise KeyRefused(REJECTED)
    if error in CREDIT_ERRORS and status in (402, 403):
        raise KeyRefused(CREDIT)
    if error == "route_max_cost":
        raise Unavailable("max_cost")
    if error in LIMIT_ERRORS:
        raise Unavailable("limit")
    raise Unavailable("busy")


def _cost(response):
    try:
        return max(0, int(response.headers.get("X-Treg-Cost-Micro", "0")))
    except ValueError:
        return 0
