import datetime
import json
from collections import Counter
from urllib.parse import parse_qsl, urlencode, urlsplit
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from jobs import geo, keys
from jobs.collect import IMPORTED_PREFIX, _text, _url  # the import's own cleaning of third-party text
from jobs.models import JobOffer, Source
from jobs.text import fold_title
from matching.models import SCORE_MIN, Application, Feedback, Score
from onboarding.criteria import format_number

PARIS = ZoneInfo("Europe/Paris")
LEGACY_SOURCE = "Ancien outil"
CONTRACTS = {"SERVICE_CIVIQUE": JobOffer.Contract.SERVICE_CIVIQUE, "CDI": JobOffer.Contract.CDI,
             "CDD": JobOffer.Contract.CDD}
VERDICTS = set(Feedback.Verdict.values)


def _plural(count, one, many=None):
    return f"{format_number(count)} {one if count in (0, 1) else many or one + 's'}"


TRACKING = ("utm_", "fbclid", "gclid", "mc_", "xtor", "at_")


def _normalized(url):
    """The address without its trailing slash and without the tracking parameters of its query (utm_*...), for the
    second try at finding an offer. A query that carries anything else (`?id=5`) stays: it names the offer."""
    parts = urlsplit(url)
    query = [(name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True)
             if not name.lower().startswith(TRACKING)]
    tail = f"?{urlencode(query)}" if query else ""
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}{tail}"


def _moment(value):
    """An aware datetime of an ISO date or date and time (read in UTC without a zone), None when it does not read."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed.replace(tzinfo=datetime.timezone.utc) if parsed.tzinfo is None else parsed


class Command(BaseCommand):
    """Brings the verdicts a person gave in the earlier tool (veille-emploi/) into The Good Job: the scoring learns
    from them (matching/scoring.py::_examples, matching/learned.py) and « Mes offres » shows them.

    An offer not yet in the database is created from the V0 row alone (no text, no summary), expired from the start
    so that no selection, mail or sort deck ever takes it up, and kept by the purges because it carries a verdict. A
    Score (note SCORE_MIN, discarded, already « sent ») is written next to the verdict: « Mes offres » and the
    follow-up start from the scores. Nothing is sent to Claude; nothing is shared with another account."""

    help = ("Importe l’historique d’avis d’une personne venu de l’ancien outil (fichier JSON) : offres, avis, notes "
            "neutres et candidatures, sans doublon ni écrasement.")

    def add_arguments(self, parser):
        parser.add_argument("file", help="Fichier JSON de l’ancien outil.")
        parser.add_argument("--email", required=True, help="Compte qui reçoit l’historique.")
        parser.add_argument("--dry-run", action="store_true", help="Compte sans rien écrire.")

    def handle(self, *args, file, email, dry_run=False, **options):
        user = User.objects.filter(email__iexact=email.strip()).first()
        if user is None:
            raise CommandError(f"Aucun compte pour {email}.")
        try:
            with open(file, encoding="utf-8") as handle:
                rows = json.load(handle)
        except (OSError, ValueError) as error:
            raise CommandError(f"Fichier illisible : {type(error).__name__}.") from None
        if not isinstance(rows, list):
            raise CommandError("Le fichier doit contenir une liste d’avis.")

        counts = Counter()
        with transaction.atomic():
            self._import(user, rows, counts)
            if dry_run:
                transaction.set_rollback(True)  # the same run, counted to the end, written nowhere
        self._report(counts, dry_run)

    def _import(self, user, rows, counts):
        now = timezone.now()
        valid = [row for row in rows if self._readable(row)]
        counts["ignored"] = len(rows) - len(valid)
        exact, normalized = self._known_offers({_url(row["url"]) for row in valid})
        sources = {source.actor_source: source
                   for source in Source.objects.filter(kind=Source.Kind.ACTOR).exclude(actor_source="")}
        legacy = None
        reused, created = set(), set()
        for row in valid:
            url = _url(row["url"])
            pk = exact.get(url) or normalized.get(_normalized(url))
            if pk is None:
                source = sources.get(row.get("source_v0"))
                if source is None:
                    legacy = legacy or Source.objects.get_or_create(
                        name=LEGACY_SOURCE, kind=Source.Kind.MODULE, state=Source.State.DISABLED)[0]
                    source = legacy
                pk = self._create_offer(row, url, source, now).pk
                exact[url] = normalized[_normalized(url)] = pk
                created.add(pk)
            elif pk not in created:
                reused.add(pk)
            self._give(user, row, pk, now, counts)
        counts["found"], counts["to_create"] = len(reused), len(created)

    @staticmethod
    def _readable(row):
        return bool(isinstance(row, dict) and isinstance(row.get("v0_id"), (int, str)) and _url(row.get("url"))
                    and _text(row.get("titre")) and row.get("avis") in VERDICTS)

    @staticmethod
    def _known_offers(urls):
        """({address: pk}, {address without query and slash: pk}) of the offers already in the database that match
        one of `urls`: the exact address first, the lowest pk when several share the short one."""
        wanted = {_normalized(url) for url in urls}
        exact, normalized = {}, {}
        for pk, url in JobOffer.objects.order_by("pk").values_list("pk", "url").iterator(chunk_size=5000):
            if url in urls:
                exact.setdefault(url, pk)
            short = _normalized(url)
            if short in wanted:
                normalized.setdefault(short, pk)
        return exact, normalized

    @staticmethod
    def _create_offer(row, url, source, now):
        title = _text(row["titre"], JobOffer._meta.get_field("title").max_length)
        employer = _text(row.get("structure"), JobOffer._meta.get_field("employer").max_length)
        location = _text(row.get("lieu"), JobOffer._meta.get_field("location").max_length)
        country = _text(row.get("pays")).upper()
        country = country if len(country) == 2 and country.isalpha() else ""
        # Abroad, a French place would be a false one (as in jobs.collect).
        place = geo.place_for(location) if country in ("", "FR") else geo.Place("", "", "", "")
        contract_type = CONTRACTS.get(row.get("contrat"), "")
        collected_at = min(_moment(row.get("first_seen")) or now, now)
        offer = JobOffer.objects.create(
            source=source, external_id=f"{IMPORTED_PREFIX}{row['v0_id']}"[:JobOffer._meta.get_field("external_id").max_length],
            title=title, title_folded=fold_title(title), employer=employer, location=location,
            contract=JobOffer.Contract(contract_type).label if contract_type else "", contract_type=contract_type,
            offer_type=JobOffer.OfferType.JOB, published_at=_moment(row.get("date_publication")),
            # Expired from the start: no selection reads it (matching/selection.py), the purges keep it for its verdict.
            expires_at=min(collected_at, now - datetime.timedelta(minutes=1)),
            url=url, summary="", summary_written_at=now, full_text="",
            insee=place.insee, zone_postal_code=place.zone_postal_code, department_code=place.department,
            region_code=place.region, country=country, match_key=keys.match_key(title, employer, place.insee))
        JobOffer.objects.filter(pk=offer.pk).update(collected_at=collected_at)  # auto_now_add
        return offer

    @staticmethod
    def _given_at(row, now):
        day = row.get("sent_on")
        try:
            sent = datetime.datetime.combine(datetime.date.fromisoformat(day), datetime.time(12), tzinfo=PARIS)
        except (TypeError, ValueError):
            sent = _moment(row.get("first_seen")) or now
        return min(sent, now)

    def _give(self, user, row, offer_id, now, counts):
        if Feedback.objects.filter(user=user, offer_id=offer_id).exists():  # cancelled or not: never brought back
            counts["feedback_present"] += 1
        else:
            given_at = self._given_at(row, now)
            feedback = Feedback.objects.create(user=user, offer_id=offer_id, verdict=row["avis"])
            Feedback.objects.filter(pk=feedback.pk).update(created_at=given_at)  # auto_now_add
            counts["feedback_created"] += 1
            # « Mes offres » and the follow-up start from the scores; neutral and already « sent », so it is never
            # mailed nor shown in the deck.
            _, new = Score.objects.get_or_create(user=user, offer_id=offer_id, defaults={
                "score": SCORE_MIN, "category": Score.Category.DISCARDED,
                "sent_on": timezone.localdate(given_at, PARIS), "imported": True})
            counts["score_created"] += new
        if row.get("postule") is True:
            _, new = Application.objects.get_or_create(user=user, offer_id=offer_id,
                                                       defaults={"status": Application.Status.APPLIED})
            counts["application_created"] += new

    def _report(self, counts, dry_run):
        title = "importer_avis_v0 (--dry-run, rien d’écrit)" if dry_run else "importer_avis_v0"
        will = "seraient" if dry_run else "sont"
        lines = [
            title,
            f"  {_plural(counts['found'], 'offre déjà en base', 'offres déjà en base')} (retrouvées par l’adresse)",
            f"  {_plural(counts['to_create'], 'offre à créer', 'offres à créer')}",
            f"  {_plural(counts['feedback_created'], 'avis à créer', 'avis à créer')}",
            f"  {_plural(counts['feedback_present'], 'avis déjà présent', 'avis déjà présents')} (laissés tels quels)",
            f"  {_plural(counts['score_created'], 'note neutre à créer', 'notes neutres à créer')} (pour « Mes offres »)",
            f"  {_plural(counts['application_created'], 'candidature à créer', 'candidatures à créer')}",
        ]
        if counts["ignored"]:
            lines.append(f"  {_plural(counts['ignored'], 'ligne ignorée', 'lignes ignorées')} "
                         "(adresse, titre ou avis illisible)")
        if dry_run:
            lines.append(f"  Rien de tout cela n’a été écrit : ces écritures {will} faites sans --dry-run.")
        self.stdout.write("\n".join(lines))
