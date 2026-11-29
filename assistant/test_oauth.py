"""OAuth 2.1 of the connector (plan 2026-11-29, D5 and contract S1 to S6): metadata, registration, consent,
exchange, refresh, revocation."""
import base64
import json
from datetime import timedelta
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from django.test import Client as TestClient, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import auth
from accounts.models import User
from accounts.testing import make_finished_profile, make_login_code, make_profile
from assistant import oauth
from assistant.models import AuthorizationCode, Client, Grant, Token
from assistant.testing import REDIRECT, connect, make_client, pkce_pair
from config.testing import PLAIN_STATIC, assert_french_copy

SITE = "https://thegoodjob.example.fr"
RESOURCE = f"{SITE}/mcp"


def query(url):
    return {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class MetadataTests(TestCase):
    def test_authorization_server_metadata(self):
        response = self.client.get("/.well-known/oauth-authorization-server")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["issuer"], SITE)
        self.assertEqual(data["authorization_endpoint"], f"{SITE}/oauth/authorize")
        self.assertEqual(data["token_endpoint"], f"{SITE}/oauth/token")
        self.assertEqual(data["registration_endpoint"], f"{SITE}/oauth/register")
        self.assertEqual(data["revocation_endpoint"], f"{SITE}/oauth/revoke")
        self.assertEqual(data["response_types_supported"], ["code"])
        self.assertEqual(data["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(set(data["grant_types_supported"]), {"authorization_code", "refresh_token"})
        self.assertIn("none", data["token_endpoint_auth_methods_supported"])
        self.assertEqual(set(data["scopes_supported"]), {"candidatures", "offline_access"})
        self.assertTrue(data["authorization_response_iss_parameter_supported"])

    def test_protected_resource_metadata_at_both_places(self):
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            data = self.client.get(path).json()
            self.assertEqual(data["resource"], RESOURCE)
            self.assertEqual(data["authorization_servers"], [SITE])
            self.assertEqual(data["bearer_methods_supported"], ["header"])
            self.assertIn("candidatures", data["scopes_supported"])

    def test_metadata_is_readable_from_a_browser_client(self):
        response = self.client.get("/.well-known/oauth-authorization-server")
        self.assertEqual(response["Access-Control-Allow-Origin"], "*")


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class RegistrationTests(TestCase):
    def register(self, **metadata):
        body = {"client_name": "Claude", "redirect_uris": [REDIRECT], **metadata}
        return self.client.post("/oauth/register", json.dumps(body), content_type="application/json")

    def test_a_public_client_is_registered(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        data = response.json()
        self.assertTrue(data["client_id"])
        self.assertNotIn("client_secret", data)
        self.assertEqual(data["redirect_uris"], [REDIRECT])
        self.assertEqual(data["token_endpoint_auth_method"], "none")
        self.assertEqual(data["grant_types"], ["authorization_code", "refresh_token"])
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(Client.objects.get(client_id=data["client_id"]).name, "Claude")

    def test_a_confidential_client_gets_a_secret_kept_hashed(self):
        data = self.register(token_endpoint_auth_method="client_secret_post").json()
        secret = data["client_secret"]
        row = Client.objects.get(client_id=data["client_id"])
        self.assertNotIn(secret, row.secret_hash)
        self.assertEqual(data["client_secret_expires_at"], 0)

    def test_registration_needs_no_csrf_token(self):
        client = TestClient(enforce_csrf_checks=True)
        response = client.post("/oauth/register", json.dumps({"redirect_uris": [REDIRECT]}),
                               content_type="application/json")
        self.assertEqual(response.status_code, 201)

    def test_loopback_http_is_accepted(self):
        for uri in ("http://localhost:3000/cb", "http://127.0.0.1/cb", "http://[::1]:8080/cb"):
            self.assertEqual(self.register(redirect_uris=[uri]).status_code, 201, uri)

    def test_unsafe_redirects_are_refused(self):
        for uris in ([], ["javascript:alert(1)"], ["http://assistant.example.fr/cb"], [f"{REDIRECT}#frag"],
                     ["https://user:pass@assistant.example.fr/cb"], ["claude://callback"], ["https:///cb"],
                     [REDIRECT] * 6, "https://assistant.example.fr/cb", [42]):
            response = self.register(redirect_uris=uris)
            self.assertEqual(response.status_code, 400, uris)
            self.assertEqual(response.json()["error"], "invalid_redirect_uri", uris)
        self.assertFalse(Client.objects.exists())

    def test_unsupported_metadata_is_refused(self):
        for metadata in ({"grant_types": ["client_credentials"]}, {"response_types": ["token"]},
                         {"token_endpoint_auth_method": "private_key_jwt"}):
            response = self.register(**metadata)
            self.assertEqual(response.status_code, 400, metadata)
            self.assertEqual(response.json()["error"], "invalid_client_metadata")

    def test_a_body_that_is_not_json_is_refused(self):
        response = self.client.post("/oauth/register", "{", content_type="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_client_metadata")

    def test_the_name_is_cleaned_and_cut(self):
        data = self.register(client_name="Cla​ude <b>" + "x" * 100).json()
        name = Client.objects.get(client_id=data["client_id"]).name
        self.assertTrue(name.startswith("Claude b"))
        self.assertLessEqual(len(name), oauth.NAME_MAX)
        self.assertNotIn("<", name)

    def test_no_name_gets_a_neutral_one(self):
        data = self.register(client_name="").json()
        self.assertEqual(Client.objects.get(client_id=data["client_id"]).name, "Assistant sans nom")

    def test_registrations_are_capped_for_the_site(self):
        for _ in range(oauth.REGISTRATIONS_PER_HOUR):
            make_client()
        response = self.register()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(Client.objects.count(), oauth.REGISTRATIONS_PER_HOUR)


class AuthorizeMixin:
    def setUp(self):
        super().setUp()
        self.oauth_client = make_client()
        self.verifier, self.challenge = pkce_pair()

    def params(self, **changes):
        params = {"response_type": "code", "client_id": self.oauth_client.client_id, "redirect_uri": REDIRECT,
                  "code_challenge": self.challenge, "code_challenge_method": "S256", "state": "etat-123",
                  "scope": "candidatures offline_access", "resource": RESOURCE}
        params.update(changes)
        return {key: value for key, value in params.items() if value is not None}

    def authorize(self, **changes):
        return self.client.get("/oauth/authorize", self.params(**changes))

    def consent(self, decision="accorder"):
        """Open the consent page and answer it: the response of the POST."""
        page = self.client.get(reverse("assistant:consent"))
        return self.client.post(reverse("assistant:consent"),
                                {"demande": page.context["request_id"], "decision": decision})

    def code_for(self, user):
        self.client.force_login(user)
        self.authorize()
        return query(self.consent()["Location"])["code"]

    def exchange(self, code, **changes):
        body = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
                "client_id": self.oauth_client.client_id, "code_verifier": self.verifier, "resource": RESOURCE}
        body.update(changes)
        return self.client.post("/oauth/token", {k: v for k, v in body.items() if v is not None})

    def refresh(self, token, **changes):
        body = {"grant_type": "refresh_token", "refresh_token": token, "client_id": self.oauth_client.client_id}
        body.update(changes)
        return self.client.post("/oauth/token", body)


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class AuthorizeTests(AuthorizeMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = make_finished_profile("nora@example.fr").user

    def test_an_unknown_client_gets_a_page_never_a_redirect(self):
        response = self.authorize(client_id="inconnu")
        self.assertEqual(response.status_code, 400)
        assert_french_copy(self, response.content.decode())

    def test_an_unregistered_redirect_gets_a_page_never_a_redirect(self):
        for uri in ("https://autre.example.fr/callback", None):
            self.assertEqual(self.authorize(redirect_uri=uri).status_code, 400, uri)

    def assert_error(self, response, error):
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(REDIRECT + "?"))
        params = query(response["Location"])
        self.assertEqual(params["error"], error)
        self.assertEqual(params["state"], "etat-123")
        self.assertEqual(params["iss"], SITE)

    def test_pkce_is_required_in_s256(self):
        self.assert_error(self.authorize(code_challenge=None), "invalid_request")
        self.assert_error(self.authorize(code_challenge_method="plain"), "invalid_request")
        self.assert_error(self.authorize(code_challenge="court"), "invalid_request")

    def test_other_errors_go_back_to_the_client(self):
        self.assert_error(self.authorize(response_type="token"), "unsupported_response_type")
        self.assert_error(self.authorize(scope="admin"), "invalid_scope")
        self.assert_error(self.authorize(resource="https://autre.example.fr/mcp"), "invalid_target")

    def test_the_resource_may_carry_a_final_slash_or_be_absent(self):
        for resource in (f"{RESOURCE}/", None):
            self.assertRedirects(self.authorize(resource=resource), reverse("assistant:consent"),
                                 fetch_redirect_response=False)

    def test_signed_out_goes_through_sign_in_then_back_to_consent(self):
        self.assertRedirects(self.authorize(), reverse("assistant:consent"), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("assistant:consent")), reverse("accounts:home"),
                             fetch_redirect_response=False)
        _, code = make_login_code("nora@example.fr")
        session = self.client.session
        session[auth.SESSION_EMAIL] = "nora@example.fr"
        session.save()
        response = self.client.post(reverse("accounts:code"), {"code": code})
        self.assertRedirects(response, reverse("assistant:consent"), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("assistant:consent")), "Assistant fictif")

    def test_the_consent_page_names_the_client_and_where_it_goes_back(self):
        self.client.force_login(self.user)
        self.authorize()
        page = self.client.get(reverse("assistant:consent"))
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        assert_french_copy(self, html)
        self.assertIn("Assistant fictif", html)
        self.assertIn("assistant.example.fr", html)
        self.assertIn('value="accorder"', html)
        self.assertEqual(page["Cache-Control"], "no-store")
        self.assertEqual(page["Referrer-Policy"], "strict-origin")

    def test_an_unfinished_questionnaire_cannot_consent(self):
        other = make_profile("lea@example.fr").user
        self.client.force_login(other)
        self.authorize()
        page = self.client.get(reverse("assistant:consent"))
        self.assertNotContains(page, 'value="accorder"')
        self.assertContains(page, "questionnaire")
        response = self.client.post(reverse("assistant:consent"), {"demande": "x", "decision": "accorder"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(AuthorizationCode.objects.exists())

    def test_consent_gives_a_code_bound_to_the_request(self):
        self.client.force_login(self.user)
        self.authorize()
        response = self.consent()
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(REDIRECT + "?"))
        params = query(response["Location"])
        self.assertEqual(params["state"], "etat-123")
        self.assertEqual(params["iss"], SITE)
        self.assertTrue(params["code"].startswith("tgj_code_"))
        row = AuthorizationCode.objects.get()
        self.assertEqual(row.user, self.user)
        self.assertNotIn(params["code"], row.code_hash)
        # The request is used up: a second POST has nothing to answer.
        self.assertEqual(self.client.post(reverse("assistant:consent"), {"demande": "x", "decision": "accorder"})
                         .status_code, 400)

    def test_refusal_goes_back_with_access_denied(self):
        self.client.force_login(self.user)
        self.authorize()
        self.assert_error(self.consent("refuser"), "access_denied")
        self.assertFalse(AuthorizationCode.objects.exists())

    def test_consent_answers_only_the_request_shown(self):
        self.client.force_login(self.user)
        self.authorize()
        response = self.client.post(reverse("assistant:consent"), {"demande": "autre", "decision": "accorder"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(AuthorizationCode.objects.exists())

    def test_consent_needs_the_csrf_token(self):
        client = TestClient(enforce_csrf_checks=True)
        client.force_login(self.user)
        client.get("/oauth/authorize", self.params())
        request_id = client.get(reverse("assistant:consent")).context["request_id"]
        response = client.post(reverse("assistant:consent"), {"demande": request_id, "decision": "accorder"})
        self.assertEqual(response.status_code, 403)

    def test_a_stale_request_expires(self):
        self.client.force_login(self.user)
        self.authorize()
        later = timezone.now() + oauth.REQUEST_TTL + timedelta(seconds=1)
        with mock.patch("django.utils.timezone.now", return_value=later):
            page = self.client.get(reverse("assistant:consent"))
        self.assertNotContains(page, 'value="accorder"', status_code=400)
        self.assertContains(page, "expiré", status_code=400)

    def test_a_loopback_redirect_may_change_its_port(self):
        self.oauth_client.redirect_uris = ["http://127.0.0.1/callback"]
        self.oauth_client.save()
        self.client.force_login(self.user)
        self.authorize(redirect_uri="http://127.0.0.1:53682/callback")
        self.assertTrue(self.consent()["Location"].startswith("http://127.0.0.1:53682/callback?"))


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class TokenTests(AuthorizeMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = make_finished_profile("nora@example.fr").user

    def test_exchange_gives_short_access_and_a_refresh_token(self):
        response = self.exchange(self.code_for(self.user))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response["Cache-Control"], "no-store")
        data = response.json()
        self.assertEqual(data["token_type"], "Bearer")
        self.assertEqual(data["expires_in"], 3600)
        self.assertTrue(data["access_token"].startswith("tgj_at_"))
        self.assertTrue(data["refresh_token"].startswith("tgj_rt_"))
        self.assertEqual(set(data["scope"].split()), {"candidatures", "offline_access"})
        grant = Grant.objects.get()
        self.assertEqual((grant.user, grant.client), (self.user, self.oauth_client))
        self.assertEqual(oauth.authenticate(data["access_token"]), grant)
        for row in Token.objects.all():
            self.assertNotIn(data["access_token"], row.token_hash)
            self.assertNotIn(data["refresh_token"], row.token_hash)

    def test_the_token_endpoint_needs_no_csrf_token(self):
        code = self.code_for(self.user)
        client = TestClient(enforce_csrf_checks=True)
        response = client.post("/oauth/token", {
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": self.oauth_client.client_id, "code_verifier": self.verifier})
        self.assertEqual(response.status_code, 200)

    def assert_invalid_grant(self, response):
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_grant")

    def test_a_wrong_verifier_redirect_or_client_is_refused(self):
        code = self.code_for(self.user)
        other = make_client(name="Autre")
        self.assert_invalid_grant(self.exchange(code, code_verifier=pkce_pair()[0]))
        self.assert_invalid_grant(self.exchange(code, code_verifier=None))
        self.assert_invalid_grant(self.exchange(code, redirect_uri="https://assistant.example.fr/autre"))
        self.assert_invalid_grant(self.exchange(code, client_id=other.client_id))
        self.assertEqual(self.exchange(code).status_code, 200)

    def test_a_wrong_resource_is_refused(self):
        response = self.exchange(self.code_for(self.user), resource="https://autre.example.fr/mcp")
        self.assertEqual(response.json()["error"], "invalid_target")

    def test_an_expired_code_is_refused(self):
        code = self.code_for(self.user)
        later = timezone.now() + oauth.CODE_TTL + timedelta(seconds=1)
        with mock.patch("django.utils.timezone.now", return_value=later):
            self.assert_invalid_grant(self.exchange(code))

    def test_a_replayed_code_revokes_the_connection(self):
        code = self.code_for(self.user)
        access = self.exchange(code).json()["access_token"]
        self.assert_invalid_grant(self.exchange(code))
        self.assertFalse(Grant.objects.exists())
        self.assertIsNone(oauth.authenticate(access))

    def test_refresh_rotates_the_pair(self):
        first = self.exchange(self.code_for(self.user)).json()
        response = self.refresh(first["refresh_token"])
        self.assertEqual(response.status_code, 200)
        second = response.json()
        self.assertNotEqual(second["refresh_token"], first["refresh_token"])
        self.assertIsNotNone(oauth.authenticate(second["access_token"]))
        self.assertIsNotNone(oauth.authenticate(first["access_token"]))  # still valid until it expires

    def test_a_replayed_refresh_token_revokes_the_connection(self):
        first = self.exchange(self.code_for(self.user)).json()
        second = self.refresh(first["refresh_token"]).json()
        self.assert_invalid_grant(self.refresh(first["refresh_token"]))
        self.assertFalse(Grant.objects.exists())
        self.assertIsNone(oauth.authenticate(second["access_token"]))

    def test_a_refresh_token_of_another_client_is_refused(self):
        first = self.exchange(self.code_for(self.user)).json()
        other = make_client(name="Autre")
        self.assert_invalid_grant(self.refresh(first["refresh_token"], client_id=other.client_id))
        self.assertTrue(Grant.objects.exists())

    def test_an_expired_refresh_token_is_refused(self):
        first = self.exchange(self.code_for(self.user)).json()
        later = timezone.now() + oauth.REFRESH_TTL + timedelta(seconds=1)
        with mock.patch("django.utils.timezone.now", return_value=later):
            self.assert_invalid_grant(self.refresh(first["refresh_token"]))

    def test_an_access_token_expires(self):
        access = self.exchange(self.code_for(self.user)).json()["access_token"]
        later = timezone.now() + oauth.ACCESS_TTL + timedelta(seconds=1)
        with mock.patch("django.utils.timezone.now", return_value=later):
            self.assertIsNone(oauth.authenticate(access))

    def test_an_inactive_account_has_no_valid_token(self):
        access = self.exchange(self.code_for(self.user)).json()["access_token"]
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertIsNone(oauth.authenticate(access))

    def test_unsupported_grant_type(self):
        response = self.client.post("/oauth/token", {"grant_type": "password", "client_id": "x"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "unsupported_grant_type")

    def test_the_error_never_echoes_the_value_sent(self):
        response = self.exchange("tgj_code_CANARY")
        self.assertNotIn("CANARY", response.content.decode())

    def test_a_confidential_client_must_authenticate(self):
        self.oauth_client, secret = oauth.register({"redirect_uris": [REDIRECT],
                                                    "token_endpoint_auth_method": "client_secret_basic"})
        code = self.code_for(self.user)
        response = self.exchange(code)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["error"], "invalid_client")
        basic = base64.b64encode(f"{self.oauth_client.client_id}:{secret}".encode()).decode()
        response = self.client.post("/oauth/token", {
            "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "code_verifier": self.verifier}, HTTP_AUTHORIZATION=f"Basic {basic}")
        self.assertEqual(response.status_code, 200, response.content)

    def test_a_wrong_secret_is_refused(self):
        self.oauth_client, _ = oauth.register({"redirect_uris": [REDIRECT],
                                               "token_endpoint_auth_method": "client_secret_post"})
        response = self.exchange(self.code_for(self.user), client_secret="faux")
        self.assertEqual(response.status_code, 401)

    def test_connections_are_capped_per_account(self):
        grants = [connect(self.user)[0] for _ in range(oauth.GRANTS_PER_ACCOUNT)]
        connect(self.user)
        self.assertEqual(Grant.objects.filter(user=self.user).count(), oauth.GRANTS_PER_ACCOUNT)
        self.assertFalse(Grant.objects.filter(pk=grants[0].pk).exists())


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class RevocationTests(AuthorizeMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = make_finished_profile("nora@example.fr").user

    def revoke(self, token, client_id=None):
        return self.client.post("/oauth/revoke", {"token": token,
                                                  "client_id": client_id or self.oauth_client.client_id})

    def test_revoking_a_token_ends_the_connection(self):
        for kind in ("access_token", "refresh_token"):
            data = self.exchange(self.code_for(self.user)).json()
            response = self.revoke(data[kind])
            self.assertEqual(response.status_code, 200)
            self.assertFalse(Grant.objects.exists(), kind)
            self.assertIsNone(oauth.authenticate(data["access_token"]))

    def test_an_unknown_token_is_a_success(self):
        self.assertEqual(self.revoke("tgj_rt_inconnu").status_code, 200)

    def test_another_clients_token_is_left(self):
        data = self.exchange(self.code_for(self.user)).json()
        other = make_client(name="Autre")
        self.assertEqual(self.revoke(data["refresh_token"], other.client_id).status_code, 200)
        self.assertTrue(Grant.objects.exists())

    def test_revocation_needs_no_csrf_token(self):
        client = TestClient(enforce_csrf_checks=True)
        response = client.post("/oauth/revoke", {"token": "x", "client_id": self.oauth_client.client_id})
        self.assertEqual(response.status_code, 200)
