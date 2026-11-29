"""Early purge of the offers no profile wants (plan of 29/11, decision 4), after the standard purge of
`JobOffer.objects.purge`: an offer collected more than UNMATCHED_DAYS ago that passes the filters of no profile (the
union, per profile, as the pre-pass makes it: selection.offers_to_summarize, but over selection.retained_profiles: an
account paused or without a working key still counts) is deleted. The younger ones, and every offer someone scored,
judged or follows, stay until the 45 days."""
import logging
from datetime import timedelta

from django.db import transaction

from jobs.filters import passing_offers
from jobs.models import OFFER_DAYS, UNMATCHED_DAYS, JobOffer
from matching.selection import BROKEN_CRITERIA, profile_criteria, retained_profiles

CHUNK = 500  # SQLite caps the variables of a query

logger = logging.getLogger(__name__)


def _chunks(pks):
    return [pks[start:start + CHUNK] for start in range(0, len(pks), CHUNK)]


def purge_unmatched(now, dry_run=False):
    """Number of offers deleted (counted, in a dry run); None when nothing may be decided: no profile to keep for
    (a night without one must not empty the stock the first sort of a new account reads) or a profile whose
    criteria do not read (its offers would look unwanted)."""
    profiles = list(retained_profiles())
    if not profiles:
        return None
    cutoff = now - timedelta(days=UNMATCHED_DAYS)
    wanted = set()
    for profile in profiles:
        try:
            # Offers older than OFFER_DAYS are gone by the standard purge, or kept for their feedback.
            offers = passing_offers(profile_criteria(profile), now, profile.domains,
                                    since=now - timedelta(days=OFFER_DAYS))
            wanted.update(offers.filter(collected_at__lt=cutoff).values_list("pk", flat=True))
        except BROKEN_CRITERIA as error:
            logger.error("retention: early purge skipped, the criteria of account %s do not read (%s)",
                         profile.user_id, type(error).__name__)
            return None
    # No score, feedback or application of anyone, cancelled or not.
    free = JobOffer.objects.filter(collected_at__lt=cutoff, scores__isnull=True, feedback__isnull=True,
                                   applications__isnull=True)
    doomed = [pk for pk in free.values_list("pk", flat=True) if pk not in wanted]
    if dry_run:
        return len(doomed)
    deleted = 0
    for chunk in _chunks(doomed):
        with transaction.atomic():
            # The same guard again: a score written since the list was made keeps its offer.
            deleted += free.filter(pk__in=chunk).delete()[1].get(JobOffer._meta.label, 0)
    return deleted
