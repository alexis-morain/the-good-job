from django.db import models
from django.utils import timezone

from accounts.models import User


class CareerProfile(models.Model):
    """« Mon parcours »: what a CV for one offer is built from (career/profile.py has the schema of `data`). Kept on
    the person's consent, deleted with the account (CASCADE) or by « Supprimer mon parcours ». Never registered in
    the admin, never read by the scoring, the summary nor the morning mail."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="career", verbose_name="utilisateur")
    data = models.JSONField("parcours", default=dict, blank=True)
    consented_at = models.DateTimeField("consentement donné le", default=timezone.now)
    # When Claude last filled the lists from a CV; the hand edits leave it.
    filled_from_cv_at = models.DateTimeField("rempli depuis un CV le", null=True, blank=True)
    updated_at = models.DateTimeField("modifié le", auto_now=True)

    class Meta:
        verbose_name = "parcours"
        verbose_name_plural = "parcours"

    def __str__(self):
        return f"Parcours du compte {self.user_id}"
