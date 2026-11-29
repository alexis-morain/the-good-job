"""Daily caps of « Trouver qui recrute » per account (plan 2026-11-28, 4.2): each click counts, found or not, so that
a key cannot be drained by a loop. The count lives on the account, not the application: deleting one gives nothing
back."""
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from contacts.models import DailyUsage

SEARCH, MAIL = "searches", "mails"
SEARCHES_PER_DAY = 20
MAILS_PER_DAY = 10
LIMITS = {SEARCH: SEARCHES_PER_DAY, MAIL: MAILS_PER_DAY}


@transaction.atomic
def take(user, kind):
    """One more `kind` for `user` today; False, and nothing counted, once the cap is reached."""
    today = timezone.localdate()
    DailyUsage.objects.filter(user=user, date__lt=today).delete()
    DailyUsage.objects.get_or_create(user=user, date=today)
    return bool(DailyUsage.objects.filter(user=user, date=today, **{f"{kind}__lt": LIMITS[kind]})
                .update(**{kind: F(kind) + 1}))


def left(user):
    """{SEARCH: n, MAIL: n}: what `user` may still ask today."""
    usage = DailyUsage.objects.filter(user=user, date=timezone.localdate()).first()
    return {kind: limit - (getattr(usage, kind) if usage else 0) for kind, limit in LIMITS.items()}
