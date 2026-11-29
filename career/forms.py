"""The forms of « Mon parcours »: consent, the CV upload, and the profile itself with the bounds of its schema."""
from django import forms

from career import profile
from onboarding import cv
from onboarding.forms import CVUploadForm

CONSENT_LABEL = ("J’accepte que The Good Job garde mon parcours pour préparer mes candidatures. Je peux le supprimer "
                 "à tout moment.")
CONSENT_REQUIRED = "Cochez la case pour que The Good Job garde votre parcours."


def consent_field(id_):
    return forms.BooleanField(label=CONSENT_LABEL, required=True, error_messages={"required": CONSENT_REQUIRED},
                              widget=forms.CheckboxInput(attrs={"id": id_}))


class StartForm(forms.Form):
    """« Remplir à la main »: the consent only."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["consent"] = consent_field("consent-manual")


class UploadForm(CVUploadForm):
    """The CV, and the consent while there is no parcours yet."""

    def __init__(self, *args, needs_consent=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["cv"].error_messages.update({
            "required": "Choisissez votre CV en PDF ou Word (.docx).",
            "invalid": "Choisissez votre CV en PDF ou Word (.docx)."})
        if needs_consent:
            self.fields["consent"] = consent_field("consent-cv")
            self.order_fields(["consent", "cv"])

    def refuse(self, code, has_list):
        """As on the CV screen, but here the other way is to type the parcours, not to skip a step."""
        self.errors.pop("cv", None)
        self.add_error("cv", cv.message(code, has_list).replace("passez cette étape",
                                                                 "remplissez votre parcours à la main"))


def _line_field(label, limit=profile.SHORT, **attrs):
    return forms.CharField(
        label=label, required=False, max_length=limit,
        widget=forms.TextInput(attrs={"class": "input", "autocomplete": "off", **attrs}),
        error_messages={"max_length": f"Faites plus court : {limit} caractères au plus."})


class LinesField(forms.CharField):
    """A textarea read as one item per line: at most `max_items` lines of `limit` characters, blank lines dropped."""

    def __init__(self, *, max_items, limit=profile.SHORT, rows=4, **kwargs):
        self.max_items, self.limit = max_items, limit
        super().__init__(required=False, widget=forms.Textarea(attrs={"class": "input", "rows": rows}), **kwargs)

    def prepare_value(self, value):
        return "\n".join(value) if isinstance(value, list) else value

    def to_python(self, value):
        return [line.strip() for line in super().to_python(value).splitlines() if line.strip()]

    def validate(self, value):
        if len(value) > self.max_items:
            raise forms.ValidationError(f"{self.max_items} au plus : retirez-en {len(value) - self.max_items}.")
        if any(len(line) > self.limit for line in value):
            raise forms.ValidationError(f"Une ligne est trop longue : {self.limit} caractères au plus par ligne.")


IDENTITY_LABELS = {"name": "Nom et prénom", "city": "Ville", "phone": "Téléphone", "email": "Adresse mail",
                   "link": "Lien (LinkedIn, site, portfolio)"}
IDENTITY_AUTOCOMPLETE = {"name": "name", "city": "address-level2", "phone": "tel", "email": "email", "link": "url"}
EXPERIENCE_LABELS = {"title": "Poste", "employer": "Employeur", "start": "Début", "end": "Fin", "place": "Lieu"}
EDUCATION_LABELS = {"title": "Diplôme ou formation", "school": "Établissement", "year": "Année"}


class Slot:
    """One experience or one education entry of the page: its fields, in order, and its number (from 1)."""

    def __init__(self, form, prefix, index, names):
        self.number = index + 1
        self.fields = [form[f"{prefix}{index}_{name}"] for name in names]


class ParcoursForm(forms.Form):
    """Every field of the profile. Experiences and education have one slot per possible entry; the page shows the
    filled ones and one empty more (`experience_slots`, `education_slots`). A slot without a title is dropped."""

    def __init__(self, *args, initial_data=None, **kwargs):
        data = initial_data or profile.empty()
        initial = {f"identity_{name}": value for name, value in data["identity"].items()}
        for index, item in enumerate(data["experiences"]):
            initial.update({f"exp{index}_{name}": item[name] for name in profile.EXPERIENCE_FIELDS})
            initial[f"exp{index}_achievements"] = item["achievements"]
        for index, item in enumerate(data["education"]):
            initial.update({f"edu{index}_{name}": item[name] for name in profile.EDUCATION_FIELDS})
        initial.update(skills=data["skills"], languages=data["languages"])
        super().__init__(*args, initial=initial, **kwargs)
        for name, label in IDENTITY_LABELS.items():
            self.fields[f"identity_{name}"] = _line_field(label, autocomplete=IDENTITY_AUTOCOMPLETE[name])
        for index in range(profile.MAX_EXPERIENCES):
            for name, label in EXPERIENCE_LABELS.items():
                self.fields[f"exp{index}_{name}"] = _line_field(label)
            self.fields[f"exp{index}_achievements"] = LinesField(
                label="Réalisations, une par ligne", max_items=profile.MAX_ACHIEVEMENTS, limit=profile.ACHIEVEMENT)
        for index in range(profile.MAX_EDUCATION):
            for name, label in EDUCATION_LABELS.items():
                self.fields[f"edu{index}_{name}"] = _line_field(label)
        self.fields["skills"] = LinesField(label="Compétences, une par ligne", max_items=profile.MAX_SKILLS, rows=6)
        self.fields["languages"] = LinesField(label="Langues, une par ligne", max_items=profile.MAX_LANGUAGES, rows=3)
        self._counts = {"exp": len(data["experiences"]), "edu": len(data["education"])}

    def _shown(self, prefix, maximum, minimum):
        if self.is_bound:
            filled = [index for index in range(maximum)
                      if any((self.data.get(key) or "").strip()
                             for key in self.data if key.startswith(f"{prefix}{index}_"))]
            count = filled[-1] + 1 if filled else 0
        else:
            count = self._counts[prefix]
        return min(maximum, max(count + 1, minimum))

    def experience_slots(self):
        names = [*profile.EXPERIENCE_FIELDS, "achievements"]
        return [Slot(self, "exp", index, names) for index in range(self._shown("exp", profile.MAX_EXPERIENCES, 2))]

    def education_slots(self):
        return [Slot(self, "edu", index, profile.EDUCATION_FIELDS)
                for index in range(self._shown("edu", profile.MAX_EDUCATION, 1))]

    def parcours(self):
        """The profile typed, tidied and checked against the schema (only once is_valid())."""
        data = self.cleaned_data
        result = {
            "identity": {name: data[f"identity_{name}"] for name in profile.IDENTITY_FIELDS},
            "experiences": [{**{name: data[f"exp{index}_{name}"] for name in profile.EXPERIENCE_FIELDS},
                             "achievements": data[f"exp{index}_achievements"]}
                            for index in range(profile.MAX_EXPERIENCES)],
            "education": [{name: data[f"edu{index}_{name}"] for name in profile.EDUCATION_FIELDS}
                          for index in range(profile.MAX_EDUCATION)],
            "skills": data["skills"], "languages": data["languages"],
        }
        return profile.normalize(result)
