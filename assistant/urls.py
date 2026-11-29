from django.urls import path

from assistant import mcp, views

app_name = "assistant"
urlpatterns = [
    path(".well-known/oauth-authorization-server", views.authorization_server, name="as_metadata"),
    # RFC 9728: at the root and with the resource's path inserted (clients try the second first).
    path(".well-known/oauth-protected-resource", views.protected_resource, name="pr_metadata"),
    path(".well-known/oauth-protected-resource/mcp", views.protected_resource),
    path("oauth/register", views.register, name="register"),
    path("oauth/authorize", views.authorize, name="authorize"),
    path("oauth/accord/", views.consent, name="consent"),
    path("oauth/token", views.token, name="token"),
    path("oauth/revoke", views.revoke, name="revoke"),
    path("mcp", mcp.endpoint, name="mcp"),
    path("mcp/", mcp.endpoint),
    path("assistant/", views.plug, name="plug"),
    path("assistant/deconnecter/<int:grant_id>/", views.disconnect, name="disconnect"),
]
