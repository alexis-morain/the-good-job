import datetime

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from jobs.models import JobOffer
from matching.models import Score


class Command(BaseCommand):
    """Before the site opens to someone else, drop what the Max token wrote (CLAUDE.md, pièges : « bêta ouverte =
    purger résumés et notes »). Run once, after the switch back to the api engine, never under oauth.

    Score has no date: a score counts as written since `--depuis` when its offer was collected since then. A sent
    score keeps its row (deleting it would let the offer be scored and mailed again) and loses its reason."""

    help = ("Efface les résumés d’offres écrits depuis la date, supprime les notes non envoyées des offres collectées "
            "depuis la date et vide la raison des notes déjà envoyées.")

    def add_arguments(self, parser):
        parser.add_argument("--depuis", required=True, help="Date de passage au jeton Max, AAAA-MM-JJ (heure locale).")
        parser.add_argument("--dry-run", action="store_true", help="Compte sans rien écrire.")

    def handle(self, *args, depuis, dry_run=False, **options):
        try:
            day = datetime.date.fromisoformat(depuis)
        except ValueError:
            raise CommandError("--depuis : une date AAAA-MM-JJ.") from None
        if settings.CLAUDE_ENGINE == "oauth" and not dry_run:
            raise CommandError("Le site tourne encore sur le jeton Max : repasser en api avant de purger.")
        since = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))

        summaries = JobOffer.objects.filter(summary_written_at__gte=since)
        recent_scores = Score.objects.filter(offer__collected_at__gte=since)
        unsent = recent_scores.filter(sent_on__isnull=True)
        sent = recent_scores.filter(sent_on__isnull=False)
        counts = (summaries.count(), unsent.count(), sent.count())
        if not dry_run:
            with transaction.atomic():
                summaries.update(summary="", summary_written_at=None)
                unsent.delete()
                sent.update(reason="")
        label = "purge du jeton Max (--dry-run, rien d’écrit)" if dry_run else "purge du jeton Max"
        self.stdout.write(f"{label} : {counts[0]} résumés effacés, {counts[1]} notes supprimées, "
                          f"{counts[2]} raisons effacées")
