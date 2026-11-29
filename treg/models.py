from django.conf import settings
from django.db import models
from django.utils import timezone


class TregKey(models.Model):
    """A person's treg key, sealed (treg/keys.py, plan 2026-11-28, contract 4.1). Never registered in the admin,
    never shown, logged or mailed: it spends the person's money. Its row goes with the account (CASCADE)."""

    class Refusal(models.TextChoices):
        NONE = "", "Aucun"
        REJECTED = "rejected", "Clé refusée"
        CREDIT = "credit", "Crédit épuisé"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="treg_key",
                                verbose_name="utilisateur")
    # The Fernet token of the key, as text.
    encrypted_key = models.TextField("clé chiffrée", editable=False)
    # SHA-256 hex of the key, checked at each decryption.
    fingerprint = models.CharField("empreinte", max_length=64)
    connected_at = models.DateTimeField("branchée le", default=timezone.now)
    # Set by treg's 401 or 402: no call goes on the key until the person checks it again or pastes a new one.
    refused_since = models.DateTimeField("refusée depuis", null=True, blank=True)
    refused_kind = models.CharField("refus", max_length=10, choices=Refusal, blank=True, default="")

    class Meta:
        verbose_name = "clé treg"
        verbose_name_plural = "clés treg"

    def __str__(self):
        return f"Clé treg du compte {self.user_id}"
