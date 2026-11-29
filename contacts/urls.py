from django.urls import re_path

from contacts import views

app_name = "contacts"
# At most 18 digits, as matching's offer ids: a longer key would overflow SQLite's integer.
urlpatterns = [
    re_path(r"^mes-offres/(?P<offer_id>[0-9]{1,18})/qui-recrute/$", views.find, name="find"),
    re_path(r"^mes-offres/(?P<offer_id>[0-9]{1,18})/qui-recrute/etat/$", views.state, name="state"),
    re_path(r"^mes-offres/(?P<offer_id>[0-9]{1,18})/qui-recrute/(?P<contact_id>[0-9]{1,18})/mail/$", views.mail,
            name="mail"),
]
