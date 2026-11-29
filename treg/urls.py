from django.urls import path

from treg import views

app_name = "treg"
urlpatterns = [
    path("treg/", views.connect, name="connect"),
    path("treg/verifier/", views.recheck, name="recheck"),
    path("treg/deconnecter/", views.disconnect, name="disconnect"),
]
