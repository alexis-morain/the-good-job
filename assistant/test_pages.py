"""« Brancher votre assistant » and the connections in « Mes données » (plan 2026-11-29, D11 and contract S10)."""
from django.test import TestCase, override_settings

from accounts.testing import make_finished_profile, make_profile
from assistant.models import Grant, Token
from assistant.testing import connect, make_client
from assistant.test_mcp import SITE
from config.testing import PLAIN_STATIC, assert_french_copy, assert_unique_ids


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class PlugPageTests(TestCase):
    def setUp(self):
        self.user = make_finished_profile("nora@example.fr").user
        self.client.force_login(self.user)

    def test_the_page_gives_the_connector_url_and_the_steps(self):
        response = self.client.get("/assistant/")
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertIn(f'value="{SITE}/mcp"', html)
        for text in ("Avec Claude", "Avec ChatGPT", "mode développeur", "OAuth", "n’envoie jamais"):
            self.assertIn(text, html)
        self.assertNotIn("Terminez d’abord le questionnaire", html)
        assert_french_copy(self, html)
        assert_unique_ids(self, html)
        self.assertIn("no-store", response["Cache-Control"])

    def test_signed_out_goes_to_sign_in(self):
        self.client.logout()
        self.assertEqual(self.client.get("/assistant/").status_code, 302)

    def test_an_unfinished_questionnaire_is_told_to_finish_first(self):
        self.client.force_login(make_profile("lea@example.fr").user)
        self.assertContains(self.client.get("/assistant/"), "Terminez d’abord le questionnaire")

    def test_the_connections_are_listed_on_the_page(self):
        connect(self.user, make_client("Claude"))
        html = self.client.get("/assistant/").content.decode()
        self.assertIn("Vos assistants connectés", html)
        self.assertIn("«&nbsp;Claude&nbsp;»", html)


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class MyDataTests(TestCase):
    def setUp(self):
        self.user = make_finished_profile("nora@example.fr").user
        self.client.force_login(self.user)

    def page(self):
        response = self.client.get("/mes-donnees/")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_no_connection(self):
        html = self.page()
        self.assertIn("Assistants connectés", html)
        self.assertIn("Aucun.", html)
        self.assertIn('href="/assistant/"', html)

    def test_a_connection_is_listed_with_its_button(self):
        grant, _, _ = connect(self.user, make_client("ChatGPT"))
        html = self.page()
        self.assertIn("«&nbsp;ChatGPT&nbsp;»", html)
        self.assertIn(f'action="/assistant/deconnecter/{grant.pk}/"', html)
        assert_french_copy(self, html)
        assert_unique_ids(self, html)

    def test_disconnect_erases_the_connection_and_its_tokens(self):
        grant, _, _ = connect(self.user)
        response = self.client.post(f"/assistant/deconnecter/{grant.pk}/")
        self.assertEqual((response.status_code, response["Location"]), (303, "/mes-donnees/"))
        self.assertFalse(Grant.objects.exists())
        self.assertFalse(Token.objects.exists())

    def test_disconnect_from_the_plug_page_goes_back_there(self):
        grant, _, _ = connect(self.user)
        response = self.client.post(f"/assistant/deconnecter/{grant.pk}/", {"retour": "assistant"})
        self.assertEqual(response["Location"], "/assistant/")

    def test_another_account_s_connection_is_a_404_and_stays(self):
        theirs, _, _ = connect(make_finished_profile("autre@example.fr").user)
        self.assertEqual(self.client.post(f"/assistant/deconnecter/{theirs.pk}/").status_code, 404)
        self.assertTrue(Grant.objects.filter(pk=theirs.pk).exists())

    def test_disconnect_is_a_post(self):
        grant, _, _ = connect(self.user)
        self.assertEqual(self.client.get(f"/assistant/deconnecter/{grant.pk}/").status_code, 405)
