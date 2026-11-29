"""The people found for one application by « Trouver qui recrute » (plan 2026-11-28, 4.2), the searches and the
daily counts. Contacts go with their application (and so with the account and the offer purge), and on their own
OFFER_DAYS after they were found. Never read by the scoring, never shown to another account."""
from datetime import timedelta

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

from contacts import validate
from jobs.models import OFFER_DAYS
from matching.models import Application


class Contact(models.Model):
    class Reason(models.TextChoices):
        HR = "hr", "Recrutement ou ressources humaines"
        TRADE = "trade", "Encadre le métier de l’offre"
        HEAD = "head", "Dirige la structure"

    class Source(models.TextChoices):
        CRAWL4AI = "crawl4ai", "crawl4ai"
        ANYMAILFINDER = "anymailfinder", "anymailfinder"

    class Mail(models.TextChoices):
        UNKNOWN = "unknown", "Pas encore cherché"
        FOUND = "found", "Trouvé"
        MISSING = "missing", "Introuvable"

    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="contacts",
                                    verbose_name="candidature")
    rank = models.PositiveSmallIntegerField("rang", default=0)
    name = models.CharField("nom", max_length=validate.NAME_MAX)
    job_title = models.CharField("poste", max_length=validate.JOB_TITLE_MAX, blank=True)
    linkedin_url = models.CharField("profil LinkedIn", max_length=200, blank=True, validators=[
        RegexValidator(f"^{validate.LINKEDIN_URL.pattern}$", "Profil LinkedIn public seulement.")])
    email = models.EmailField("mail", max_length=validate.EMAIL_MAX, blank=True)
    mail_state = models.CharField("mail", max_length=10, choices=Mail, default=Mail.UNKNOWN)
    reason = models.CharField("raison", max_length=10, choices=Reason)
    source = models.CharField("source", max_length=20, choices=Source)
    domain = models.CharField("domaine", max_length=253)
    found_at = models.DateTimeField("trouvé le", default=timezone.now)

    class Meta:
        verbose_name = "personne trouvée"
        verbose_name_plural = "personnes trouvées"
        ordering = ["rank", "pk"]

    def __str__(self):
        return f"Personne {self.pk}"  # never the name: the admin list and the logs show no one

    @property
    def first_name(self):
        return self.name.split(" ", 1)[0]


class ContactSearchQuerySet(models.QuerySet):
    def fail_stale(self, now):
        """Searches still running after ContactSearch.STALE_AFTER, failed as stale (their thread died)."""
        return self.filter(state=ContactSearch.State.RUNNING, started_at__lt=now - ContactSearch.STALE_AFTER).update(
            state=ContactSearch.State.FAILED, outcome=ContactSearch.Outcome.STALE, finished_at=now)


class ContactSearch(models.Model):
    """One click: the search of the people (PEOPLE) or of one person's mail (MAIL), run in a thread of the web process.
    Codes and counts only."""

    class Kind(models.TextChoices):
        PEOPLE = "people", "Personnes"
        MAIL = "mail", "Mail"

    class State(models.TextChoices):
        RUNNING = "running", "En cours"
        DONE = "done", "Fait"
        FAILED = "failed", "Échec"

    class Outcome(models.TextChoices):
        PENDING = "", "En attente"
        FOUND = "found", "Trouvé"
        NONE = "none", "Personne de pertinent"
        NO_DOMAIN = "no_domain", "Domaine introuvable"
        KEY = "key", "Clé refusée ou débranchée"
        UNAVAILABLE = "unavailable", "treg indisponible"
        CRASH = "crash", "Erreur imprévue"
        STALE = "stale", "Trop longue"

    STALE_AFTER = timedelta(minutes=3)

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contact_searches",
                             verbose_name="utilisateur")
    application = models.ForeignKey(Application, on_delete=models.CASCADE, related_name="contact_searches",
                                    verbose_name="candidature")
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, null=True, blank=True, related_name="searches",
                                verbose_name="personne")
    kind = models.CharField("type", max_length=10, choices=Kind)
    state = models.CharField("état", max_length=10, choices=State, default=State.RUNNING)
    outcome = models.CharField("résultat", max_length=12, choices=Outcome, blank=True, default=Outcome.PENDING)
    started_at = models.DateTimeField("lancée le", default=timezone.now)
    finished_at = models.DateTimeField("finie le", null=True, blank=True)
    cost_micro = models.PositiveIntegerField("coût (micro-dollars)", default=0)
    # How far a search of people went (contacts.chain): company domains and counts, never a person.
    trace = models.JSONField("trace", default=dict, blank=True)

    objects = ContactSearchQuerySet.as_manager()

    class Meta:
        verbose_name = "recherche de personnes"
        verbose_name_plural = "recherches de personnes"
        ordering = ["-started_at", "-pk"]


class DailyUsage(models.Model):
    """The clicks of one account on one day, for contacts.caps. Only today's row is kept."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="contact_usage",
                             verbose_name="utilisateur")
    date = models.DateField("date")
    searches = models.PositiveSmallIntegerField("recherches", default=0)
    mails = models.PositiveSmallIntegerField("mails", default=0)

    class Meta:
        verbose_name = "usage du jour"
        verbose_name_plural = "usages du jour"
        constraints = [models.UniqueConstraint(fields=["user", "date"], name="contact_usage_unique_per_user_day")]


def purge(now, dry_run=False):
    """The night's part of `purge_offres`: people found more than OFFER_DAYS ago, finished searches as old, past days'
    counts. Returns the number of people erased (counted only with `dry_run`)."""
    limit = now - timedelta(days=OFFER_DAYS)
    contacts = Contact.objects.filter(found_at__lt=limit)
    if dry_run:
        return contacts.count()
    count = contacts.delete()[1].get("contacts.Contact", 0)
    ContactSearch.objects.filter(started_at__lt=limit).exclude(state=ContactSearch.State.RUNNING).delete()
    DailyUsage.objects.filter(date__lt=timezone.localdate(now)).delete()
    return count
