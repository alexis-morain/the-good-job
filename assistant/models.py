"""OAuth rows of the connector (plan 2026-11-29, contract S1 to S4, S8, S10). Tokens and codes are kept as their
SHA-256 only. A connection (Grant) goes with the account (CASCADE) and takes its tokens with it."""
from django.conf import settings
from django.db import models
from django.utils import timezone


class Client(models.Model):
    """An assistant registered by RFC 7591. Anyone may register one: it can do nothing until a person consents."""

    class AuthMethod(models.TextChoices):
        NONE = "none", "Public"
        POST = "client_secret_post", "Secret dans le corps"
        BASIC = "client_secret_basic", "Secret en en-tête"

    client_id = models.CharField("identifiant", max_length=64, unique=True)
    secret_hash = models.CharField("empreinte du secret", max_length=64, blank=True)
    auth_method = models.CharField("authentification", max_length=20, choices=AuthMethod, default=AuthMethod.NONE)
    name = models.CharField("nom", max_length=60)
    redirect_uris = models.JSONField("adresses de retour", default=list)
    created_at = models.DateTimeField("enregistré le", default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "assistant enregistré"
        verbose_name_plural = "assistants enregistrés"

    def __str__(self):
        return self.name


class Grant(models.Model):
    """One person's connection of one assistant: what « Mes données » lists and « Déconnecter » erases."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="assistant_grants",
                             verbose_name="utilisateur")
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="grants", verbose_name="assistant")
    scope = models.CharField("portée", max_length=100)
    created_at = models.DateTimeField("connecté le", default=timezone.now)
    refreshed_at = models.DateTimeField("dernier rafraîchissement", default=timezone.now)
    last_used_at = models.DateTimeField("dernier appel", null=True, blank=True)
    calls = models.PositiveIntegerField("appels", default=0)
    # Rate counters (S8): the current minute and day, and what was used in each.
    minute = models.DateTimeField("minute en cours", null=True, blank=True)
    minute_calls = models.PositiveIntegerField("appels de la minute", default=0)
    day = models.DateField("jour en cours", null=True, blank=True)
    day_calls = models.PositiveIntegerField("appels du jour", default=0)
    day_messages = models.PositiveIntegerField("messages du jour", default=0)

    class Meta:
        verbose_name = "assistant connecté"
        verbose_name_plural = "assistants connectés"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"Connexion {self.pk}"


class AuthorizationCode(models.Model):
    """The code of one consent, used once within CODE_TTL. `grant` is set by the exchange: a replay revokes it."""

    code_hash = models.CharField("empreinte", max_length=64, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="assistant_codes",
                             verbose_name="utilisateur")
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="codes", verbose_name="assistant")
    redirect_uri = models.CharField("adresse de retour", max_length=500)
    code_challenge = models.CharField("défi PKCE", max_length=128)
    scope = models.CharField("portée", max_length=100)
    expires_at = models.DateTimeField("expire le")
    used_at = models.DateTimeField("utilisé le", null=True, blank=True)
    grant = models.ForeignKey(Grant, on_delete=models.CASCADE, null=True, blank=True, related_name="codes",
                              verbose_name="connexion")

    class Meta:
        verbose_name = "code d'autorisation"
        verbose_name_plural = "codes d'autorisation"


class Token(models.Model):
    class Kind(models.TextChoices):
        ACCESS = "access", "Accès"
        REFRESH = "refresh", "Rafraîchissement"

    grant = models.ForeignKey(Grant, on_delete=models.CASCADE, related_name="tokens", verbose_name="connexion")
    kind = models.CharField("type", max_length=10, choices=Kind)
    token_hash = models.CharField("empreinte", max_length=64, unique=True)
    expires_at = models.DateTimeField("expire le", db_index=True)
    used_at = models.DateTimeField("utilisé le", null=True, blank=True)  # a refresh token, once rotated

    class Meta:
        verbose_name = "jeton"
        verbose_name_plural = "jetons"
