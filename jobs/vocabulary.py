"""The words of the title filter of the night's collection (plans/2026-12-01-collecte-essentielle.md, decisions 3, 4).

The actor keeps a job only when its title holds one of `titleKeywords`, as a whole word. The words come from what
the active profiles can receive: the labels of the ROME codes of their domains, the jobs they typed and the
keywords they require. A word that is common in job titles (« expert », « responsable ») would let a fifth of all
offers in for nothing: it is cut when its share of the reference titles is above `SCRAPER_VOCAB_MAX_SHARE`. The
short words that name a job on their own (`SHORT_JOB_WORDS`: « ia », « seo », « rh »...) always stay.

The share of a word comes from a table shipped with the code, `jobs/data/title-word-share.json.gz` (word -> share of
the titles holding it), built once by `scripts/build_title_word_share.py` on the titles of the database before any
filter. It is never worked out again on the current database: a database already filtered by the vocabulary would
raise the share of the words of the vocabulary and cut them one by one. A word missing from the table is rare, and
stays. The table holds frequencies of words of job titles, no personal data.
"""
import gzip
import json
from collections import Counter
from functools import cache
from pathlib import Path

from jobs import rome_titles
from jobs.text import MIN_WORD_LETTERS, SHORT_JOB_WORDS, STOP_WORDS, fold, strip_marks
from onboarding import criteria, preferences, rome

TABLE = Path(__file__).resolve().parent / "data" / "title-word-share.json.gz"
MIN_SHARE = 0.0005  # the table keeps the words held by at least this part of the titles
# A job word and its English twin, both written in job titles.
ENGLISH = {"ia": "ai", "rh": "hr"}


def words_of(text):
    """The folded words of `text` that may tell a job apart: gender marks dropped, 4 letters at least (or in
    SHORT_JOB_WORDS), not in STOP_WORDS. Written as they are: no plural cut, the actor reads whole words and the
    two genders of a label are two titles."""
    words = set()
    for word in fold(strip_marks(text)).split():
        if word in SHORT_JOB_WORDS or (len(word) >= MIN_WORD_LETTERS and word.isalpha() and word not in STOP_WORDS):
            words.add(word)
    return words


def read_table(path):
    with gzip.open(path, "rt", encoding="utf-8") as data:
        return json.load(data)


@cache
def share_table():
    """{word: share of the reference titles holding it}, the words rarer than MIN_SHARE left out."""
    return read_table(TABLE)


def word_shares(titles, min_share=MIN_SHARE):
    """{word: share} of the titles that hold the word (once each), for the words of `words_of` held by at least
    `min_share` of them. Shares rounded to 5 decimals."""
    titles = list(titles)
    counts = Counter(word for title in titles for word in words_of(title))
    return {word: round(count / len(titles), 5) for word, count in sorted(counts.items())
            if titles and count / len(titles) >= min_share}


def _profile_texts(profile):
    """(texts cut into words, required phrases of several words) of one profile; what does not read gives nothing,
    the rest of the profile still counts."""
    try:
        domains = set(rome.normalize_domains(profile.domains))
    except ValueError:
        domains = set()
    texts = [label for label, code in rome_titles.labels().items() if rome.domain_for_rome(code) in domains]
    texts += [job for job in preferences.postes(profile.weighted_preferences) if isinstance(job, str)]
    phrases = []
    try:
        include = criteria.normalize(profile.hard_criteria).get("keywords", {}).get("include", [])
    except (ValueError, KeyError, TypeError, AttributeError):
        include = []
    for keyword in include:
        (phrases if len(fold(strip_marks(keyword)).split()) > 1 else texts).append(keyword)
    return texts, phrases


def vocabulary(profiles, shares=None, max_share=None):
    """The `titleKeywords` for these profiles: a sorted list of folded words, then the required phrases as they
    fold, without duplicates. `shares` and `max_share` default to the shipped table and the setting."""
    if shares is None:
        shares = share_table()
    if max_share is None:
        from django.conf import settings
        max_share = settings.SCRAPER_VOCAB_MAX_SHARE
    words, phrases = set(), set()
    for profile in profiles:
        texts, own_phrases = _profile_texts(profile)
        for text in texts:
            words |= {word for word in words_of(text)
                      if word in SHORT_JOB_WORDS or shares.get(word, 0) <= max_share}
        phrases |= {" ".join(fold(strip_marks(phrase)).split()) for phrase in own_phrases}
    words |= {ENGLISH[word] for word in words if word in ENGLISH}
    return sorted(words | phrases)
