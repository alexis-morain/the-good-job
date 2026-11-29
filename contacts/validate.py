"""Strict checks of every text treg brings back about a person (plan 2026-11-28, 4.2): what fails is dropped, never
repaired. These texts come from third-party sites through treg's providers: they are data, never instructions."""
import re
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator

from matching.text import clean_text

NAME_MAX = 120
JOB_TITLE_MAX = 120
EMAIL_MAX = 254
LINKEDIN_PREFIX = "https://www.linkedin.com/in/"
# A public profile's handle: letters, digits, « - », « _ » and percent escapes, 3 to 100 characters.
HANDLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_%-]{2,99}")
LINKEDIN_URL = re.compile(re.escape(LINKEDIN_PREFIX) + HANDLE.pattern + "/")
_NAME = re.compile(r"[^\W\d_](?:[^\W\d_]|[ ’'.\-])*", re.UNICODE)


def _text(value):
    return " ".join(value.split()) if isinstance(value, str) else ""


def name(value):
    """A person's name, its spaces normalized, "" when it is not one: letters, spaces, apostrophes, dots and hyphens
    only, two letters at least, NAME_MAX characters at most, no domain."""
    text = _text(value)
    if len(text) > NAME_MAX or sum(char.isalpha() for char in text) < 2 or not _NAME.fullmatch(text):
        return ""
    return clean_text(text, NAME_MAX)


def job_title(value):
    """A job title as matching.text.clean_text keeps it, cut at JOB_TITLE_MAX characters."""
    return clean_text(_text(value), JOB_TITLE_MAX) if _text(value) else ""


def linkedin(value):
    """A public LinkedIn profile, always as https://www.linkedin.com/in/<handle>/, "" for anything else. A bare
    handle (crawl4ai's answer) is read as one."""
    text = value.strip() if isinstance(value, str) else ""
    if HANDLE.fullmatch(text):
        return f"{LINKEDIN_PREFIX}{text}/"
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or parts.port is not None or parts.username or parts.password:
        return ""
    if host != "linkedin.com" and not host.endswith(".linkedin.com"):
        return ""
    match = re.fullmatch(r"/in/([^/]+)/?", parts.path)
    if not match or not HANDLE.fullmatch(match.group(1)):
        return ""
    return f"{LINKEDIN_PREFIX}{match.group(1)}/"


def email(value, domain):
    """A mail address at `domain` or under it, lowercase, "" when it is not a valid one there."""
    text = value.strip().lower() if isinstance(value, str) else ""
    domain = (domain or "").lower()
    # A quoted local part ("a@evil.fr"@acme.fr) is valid mail but never a work address: refused.
    if not text or not domain or len(text) > EMAIL_MAX or '"' in text:
        return ""
    try:
        EmailValidator()(text)
    except ValidationError:
        return ""
    host = text.rsplit("@", 1)[1]
    return text if host == domain or host.endswith("." + domain) else ""
