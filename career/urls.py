from django.urls import path, re_path

from career import views

app_name = "career"

urlpatterns = [
    path("mon-parcours/", views.parcours, name="parcours"),
    path("mon-parcours/commencer/", views.start, name="start"),
    path("mon-parcours/envoyer-cv/", views.upload, name="upload"),
    path("mon-parcours/telecharger/", views.export, name="export"),
    path("mon-parcours/supprimer/", views.delete, name="delete"),
    re_path(r"^mes-offres/(?P<offer_id>[0-9]{1,18})/cv/$", views.offer_cv, name="offer_cv"),
    re_path(r"^mes-offres/(?P<offer_id>[0-9]{1,18})/cv/pdf/$", views.offer_cv_pdf, name="offer_cv_pdf"),
    re_path(r"^mes-offres/(?P<offer_id>[0-9]{1,18})/lettre/$", views.offer_letter, name="offer_letter"),
    re_path(r"^mes-offres/(?P<offer_id>[0-9]{1,18})/lettre/pdf/$", views.offer_letter_pdf, name="offer_letter_pdf"),
]
