from django import forms
from django.core.exceptions import ValidationError

from treg import keys


class KeyForm(forms.Form):
    """The pasted treg key. Never rendered back: a refused key is not shown again in the field."""

    key = forms.CharField(
        label="Votre clé treg", strip=True, max_length=400,
        widget=forms.PasswordInput(render_value=False, attrs={"class": "input", "autocomplete": "off",
                                                              "spellcheck": "false"}),
        error_messages={"required": "Collez la clé copiée sur treg.to."})

    def clean_key(self):
        key = self.cleaned_data["key"]
        if not keys.looks_like_a_key(key):
            raise ValidationError("Ceci ne ressemble pas à une clé treg : recopiez-la depuis treg.to, sans espace.",
                                  code="shape")
        return key
