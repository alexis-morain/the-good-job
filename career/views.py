"""« Mon parcours » (plans/2026-11-29-cv-sur-mesure.md, 2.1): consent, a CV read once or typing by hand, the form,
the export and the deletion."""
import json

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from career import extract, letter, pdf, profile, tailor
from career.forms import ParcoursForm, StartForm, UploadForm
from career.models import CareerProfile
from matching import deck
from matching.models import Feedback
from matching.views import sorter
from onboarding import cv
from onboarding.views import _upload_bytes, discard_uploads


def _career(user):
    return CareerProfile.objects.filter(user_id=user.pk).first()


def _page(request, career, *, form=None, upload_form=None, start_form=None, saved=False, status=200):
    context = {"section": "data", "career": career, "saved": saved,
               "upload_form": upload_form or UploadForm(needs_consent=career is None)}
    if career is None:
        context["start_form"] = start_form or StartForm()
    else:
        data = profile.normalize(career.data)
        context.update(form=form or ParcoursForm(initial_data=data), counts=profile.counts(data),
                       empty=profile.is_empty(data))
    return render(request, "career/parcours.html", context, status=status)


def _new_data(user):
    data = profile.empty()
    data["identity"]["email"] = user.email
    return data


@never_cache
@discard_uploads
@login_required
@require_http_methods(["GET", "POST"])
def parcours(request):
    """GET: the page. POST: « Enregistrer mon parcours »."""
    career = _career(request.user)
    if request.method == "GET" or career is None:
        return _page(request, career, saved=request.GET.get("enregistre") == "1")
    form = ParcoursForm(request.POST, initial_data=profile.normalize(career.data))
    if not form.is_valid():
        return _page(request, career, form=form)
    career.data = form.parcours()
    career.save(update_fields=["data", "updated_at"])
    return redirect(reverse("career:parcours") + "?enregistre=1")


@never_cache
@discard_uploads
@login_required
@require_POST
def start(request):
    """« Remplir à la main »: the parcours created on consent, empty but for the account's address."""
    if _career(request.user) is not None:
        return redirect("career:parcours")
    form = StartForm(request.POST)
    if not form.is_valid():
        return _page(request, None, start_form=form)
    CareerProfile.objects.create(user=request.user, data=_new_data(request.user), consented_at=timezone.now())
    return redirect("career:parcours")


@never_cache
@discard_uploads
@login_required
@require_POST
def upload(request):
    """« Lire mon CV »: the lists replaced by those read from the file; the identity stays. Consent first when
    there is no parcours yet: without it, the file is not read."""
    career = _career(request.user)
    form = UploadForm(request.POST, request.FILES, needs_consent=career is None)
    try:
        data = _upload_bytes(request, form)
        if data is not None:
            lists = extract.analyse(request.user, data)
            now = timezone.now()
            if career is None:
                career = CareerProfile(user=request.user, data=_new_data(request.user), consented_at=now)
            career.data = {**profile.normalize(career.data), **lists}
            career.filled_from_cv_at = now
            career.save()
            return redirect("career:parcours")
    except cv.CVError as error:
        form.refuse(error.code, has_list=career is not None)
    return _page(request, career, upload_form=form)


@never_cache
@login_required
@require_GET
def export(request):
    """« Télécharger mon parcours »: the JSON of the parcours and of its consent (D14)."""
    career = _career(request.user)
    if career is None:
        raise Http404
    body = {"parcours": profile.normalize(career.data), "consentement": career.consented_at.isoformat(),
            "rempli_depuis_un_cv": career.filled_from_cv_at.isoformat() if career.filled_from_cv_at else None,
            "modifie": career.updated_at.isoformat()}
    response = HttpResponse(json.dumps(body, ensure_ascii=False, indent=2), content_type="application/json")
    response["Content-Disposition"] = 'attachment; filename="mon-parcours.json"'
    response["Cache-Control"] = "no-store"
    return response


@never_cache
@login_required
@require_POST
def delete(request):
    """« Supprimer mon parcours »: the consent withdrawn, the row deleted."""
    CareerProfile.objects.filter(user_id=request.user.pk).delete()
    return redirect("career:parcours")


def _yes_score(user, offer_id):
    """The person's score of the offer when it is among their « Oui » of « Mes offres », None otherwise."""
    score = deck.judged(user).filter(offer_id=int(offer_id)).first()
    return score if score is not None and score.verdict == Feedback.Verdict.YES else None


def _offer_context(score):
    return {"section": "history", "offer": score.offer, "link": deck.safe_link(score.offer.origin_url)}


def _filename(kind, title):
    return f"{kind}-{slugify(title)[:60] or 'offre'}.pdf"


def _pdf_response(data, filename):
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "no-store"
    return response


@never_cache
@require_POST
@sorter
def offer_cv(request, offer_id):
    """« CV pour cette offre »: one Claude call, the CV shown in this very answer with the choice to send back for
    the PDF; nothing stored. 404 for an offer that is not among the person's « Oui »."""
    score = _yes_score(request.user, offer_id)
    if score is None:
        return HttpResponse(status=404)
    context = _offer_context(score)
    try:
        choice, cv_document = tailor.prepare(request.user, score.offer)
    except tailor.Failed as failure:
        context.update(error=tailor.MESSAGES[failure.code], empty=failure.code == "empty")
    else:
        identity = cv_document["identity"]
        context.update(cv=cv_document, choice=json.dumps(choice, ensure_ascii=False),
                       contact=[identity[name] for name in ("city", "phone", "email", "link") if identity[name]])
    return render(request, "career/offer_cv.html", context)


@never_cache
@require_POST
@sorter
def offer_cv_pdf(request, offer_id):
    """« Télécharger le PDF »: the choice sent back, revalidated and checked again against the parcours of the
    moment (D9). No call to Claude."""
    score = _yes_score(request.user, offer_id)
    if score is None:
        return HttpResponse(status=404)
    try:
        choice = tailor.read_choice(request.POST.get("choix", ""))
        cv_document = tailor.build(choice, tailor.parcours_of(request.user), score.offer)
    except tailor.Failed as failure:
        context = {**_offer_context(score), "error": tailor.MESSAGES[failure.code],
                   "empty": failure.code == "empty"}
        return render(request, "career/offer_cv.html", context, status=400)
    return _pdf_response(pdf.cv_pdf(cv_document), _filename("cv", score.offer.title))


@never_cache
@require_POST
@sorter
def offer_letter(request, offer_id):
    """« Lettre pour cette offre »: one Claude call, the letter and the two answers shown in this very answer,
    editable, stored nowhere. 404 for an offer that is not among the person's « Oui »."""
    score = _yes_score(request.user, offer_id)
    if score is None:
        return HttpResponse(status=404)
    context = _offer_context(score)
    try:
        context["texts"] = letter.prepare(request.user, score.offer)
    except letter.Failed as failure:
        context["error"] = letter.MESSAGES[failure.code]
    context["letter_max"], context["subject_max"] = letter.PDF_LETTER_MAX, letter.PDF_SUBJECT_MAX
    return render(request, "career/offer_letter.html", context)


@never_cache
@require_POST
@sorter
def offer_letter_pdf(request, offer_id):
    """« Télécharger le PDF »: the letter as the person left it in the page (D10), with the details of their
    parcours. No call to Claude."""
    score = _yes_score(request.user, offer_id)
    if score is None:
        return HttpResponse(status=404)
    try:
        subject = letter.person_text(request.POST.get("objet", "").replace("\n", " "), letter.PDF_SUBJECT_MAX)
        body = letter.person_text(request.POST.get("lettre", ""), letter.PDF_LETTER_MAX)
    except letter.Failed as failure:
        context = {**_offer_context(score), "error": letter.MESSAGES[failure.code]}
        return render(request, "career/offer_letter.html", context, status=400)
    career = _career(request.user)
    identity = profile.normalize(career.data)["identity"] if career else profile.empty()["identity"]
    return _pdf_response(pdf.letter_pdf(identity, subject, body), _filename("proposition" if score.offer.is_mission else "lettre", score.offer.title))
