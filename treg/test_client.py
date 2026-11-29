"""The treg client (treg/client.py): what it sends, how it reads treg's refusals, and the fake engine. treg is never
reached: the HTTP engine's calls are a mocked httpx2.request."""
import logging
from unittest import mock

import httpx2
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from treg import client

KEY = "treg_CANARY0123456789abcdefABCDEF"  # fictive
URL = "https://treg.to/call/"


def response(status=200, payload=None, headers=None, content=None, endpoint=client.PEOPLE):
    request = httpx2.Request("POST", URL + endpoint)
    if content is not None:
        return httpx2.Response(status, request=request, content=content, headers=headers or {})
    return httpx2.Response(status, request=request, json=payload if payload is not None else {},
                           headers=headers or {})


@override_settings(TREG_ENGINE="http")
class HttpEngineTests(SimpleTestCase):
    def run_call(self, answer=None, side_effect=None, endpoint=client.PEOPLE, quiet=True, **kwargs):
        with mock.patch("treg.client.httpx2.request", return_value=answer, side_effect=side_effect) as sent, \
                mock.patch.object(client.logger, "disabled", quiet):
            result = client.call(KEY, endpoint, **kwargs)
        return result, sent

    def test_post_sends_the_key_in_its_header_and_the_body_as_json(self):
        body = {"where": {"company": {"domain": "acme.fr"}}, "limit": 5}
        result, sent = self.run_call(response(payload={"data": []}, headers={"X-Treg-Cost-Micro": "950",
                                                                               "X-Treg-Call-Id": "c_1"}),
                                     body=body)
        args, kwargs = sent.call_args
        self.assertEqual(args, ("POST", URL + client.PEOPLE))
        self.assertEqual(kwargs["json"], body)
        self.assertEqual(kwargs["headers"]["X-Treg-Token"], KEY)
        self.assertEqual(kwargs["timeout"], 15)
        self.assertFalse(kwargs["follow_redirects"])
        self.assertEqual((result.data, result.cost_micro, result.call_id), ({"data": []}, 950, "c_1"))

    def test_get_sends_query_parameters_and_no_body(self):
        _, sent = self.run_call(response(payload={"data": []}, endpoint=client.DOMAINS), endpoint=client.DOMAINS,
                                query={"company": "Acme"})
        args, kwargs = sent.call_args
        self.assertEqual(args, ("GET", URL + client.DOMAINS))
        self.assertEqual(kwargs["params"], {"company": "Acme"})
        self.assertNotIn("json", kwargs)

    def test_anymailfinder_gets_a_minute_and_the_others_fifteen_seconds(self):
        _, sent = self.run_call(response(payload={}, endpoint=client.DECISION_MAKERS), endpoint=client.DECISION_MAKERS,
                                body={"domain": "acme.fr", "decision_maker_category": ["hr"]})
        self.assertEqual(sent.call_args.kwargs["timeout"], 60)
        for endpoint in (client.DOMAINS, client.PEOPLE, client.EMAIL):
            with self.subTest(endpoint=endpoint):
                _, sent = self.run_call(response(payload={}, endpoint=endpoint), endpoint=endpoint)
                self.assertEqual(sent.call_args.kwargs["timeout"], 15)

    def test_companyenrich_is_not_callable(self):
        with self.assertRaises(ValueError):
            client.call(KEY, "companyenrich.companies.autocomplete", query={"query": "Acme"})

    def test_extra_headers_and_ceiling_are_sent(self):
        _, sent = self.run_call(response(payload={"output": {}}, endpoint=client.EMAIL), endpoint=client.EMAIL,
                                body={"domain": "acme.fr", "full_name": "A B"},
                                headers={"X-Treg-Route-Domain-Match": "strict"}, max_cost="0.10")
        headers = sent.call_args.kwargs["headers"]
        self.assertEqual(headers["X-Treg-Route-Domain-Match"], "strict")
        self.assertEqual(headers["X-Treg-Route-Max-Cost"], "0.10")
        self.assertEqual(headers["X-Treg-Token"], KEY)

    def test_an_unknown_endpoint_is_refused_before_any_call(self):
        with mock.patch("treg.client.httpx2.request") as sent, self.assertRaises(ValueError):
            client.call(KEY, "dataforseo.anything")
        sent.assert_not_called()

    def test_missing_cost_reads_as_zero(self):
        result, _ = self.run_call(response(payload={"data": []}))
        self.assertEqual(result.cost_micro, 0)

    def test_401_from_treg_is_a_rejected_key(self):
        with self.assertRaises(client.KeyRefused) as caught:
            self.run_call(response(401, {"error": "not_authenticated"}, {"X-Treg-Error": "1"}))
        self.assertEqual(caught.exception.kind, client.REJECTED)

    def test_402_insufficient_balance_and_403_funds_required_are_no_credit(self):
        for status, error in ((402, "insufficient_balance"), (403, "funds_required")):
            with self.subTest(error=error), self.assertRaises(client.KeyRefused) as caught:
                self.run_call(response(status, {"error": error, "topup_url": "https://treg.to/x"},
                                       {"X-Treg-Error": "1"}))
            self.assertEqual(caught.exception.kind, client.CREDIT)

    def test_402_route_max_cost_is_not_a_refusal_of_the_key(self):
        with self.assertRaises(client.Unavailable) as caught:
            self.run_call(response(402, {"error": "route_max_cost"}, {"X-Treg-Error": "1"}))
        self.assertNotIsInstance(caught.exception, client.KeyRefused)
        self.assertEqual(caught.exception.code, "max_cost")

    def test_a_provider_error_never_refuses_the_key(self):
        # Without X-Treg-Error the status is the provider's: a provider's 401 says nothing of the person's key.
        for status in (401, 402, 404, 429, 500, 503):
            with self.subTest(status=status), self.assertRaises(client.Unavailable) as caught:
                self.run_call(response(status, {"error": "x"}))
            self.assertNotIsInstance(caught.exception, client.KeyRefused)

    def test_treg_busy_or_limited_is_unavailable(self):
        for status, error in ((429, "share_busy"), (429, "member_spend_cap_reached"), (503, "upstream_busy"),
                              (502, "route_failed")):
            with self.subTest(error=error), self.assertRaises(client.Unavailable) as caught:
                self.run_call(response(status, {"error": error}, {"X-Treg-Error": "1"}))
            self.assertNotIsInstance(caught.exception, client.KeyRefused)
        self.assertEqual(caught.exception.code, "busy")

    def test_a_spend_cap_has_its_own_code(self):
        with self.assertRaises(client.Unavailable) as caught:
            self.run_call(response(429, {"error": "member_spend_cap_reached"}, {"X-Treg-Error": "1"}))
        self.assertEqual(caught.exception.code, "limit")

    def test_timeouts_and_transport_errors_are_unavailable(self):
        for error in (httpx2.ConnectTimeout("boom"), httpx2.ReadTimeout("boom"), httpx2.ConnectError("boom")):
            with self.subTest(error=type(error).__name__), self.assertRaises(client.Unavailable) as caught:
                self.run_call(side_effect=error)
            self.assertEqual(caught.exception.code, "timeout")

    def test_a_pending_or_unreadable_answer_is_unavailable(self):
        for answer in (response(202, {"_treg": {"outcome": "pending"}}), response(200, content=b"<html>"),
                       response(200, content=b"x" * (client.MAX_ANSWER + 1))):
            with self.subTest(status=answer.status_code), self.assertRaises(client.Unavailable):
                self.run_call(answer)

    def test_the_key_and_the_body_never_reach_the_logs(self):
        with self.assertLogs("treg", level=logging.DEBUG) as logs:
            logging.getLogger("treg").debug("start")
            for answer, error in ((response(401, {"error": "not_authenticated", "echo": KEY}, {"X-Treg-Error": "1"}),
                                   None), (None, httpx2.ConnectTimeout("boom " + KEY))):
                try:
                    self.run_call(answer, side_effect=error, quiet=False, body={"full_name": "Camille Secret"})
                except client.TregError:
                    pass
        text = "\n".join(logs.output)
        self.assertNotIn(KEY, text)
        self.assertNotIn("Camille Secret", text)
        self.assertIn(client.PEOPLE, text)

    def test_the_errors_never_carry_the_key(self):
        try:
            self.run_call(side_effect=httpx2.ConnectTimeout("boom " + KEY))
        except client.Unavailable as error:
            self.assertNotIn(KEY, str(error))
            self.assertNotIn(KEY, repr(error))
            # Raised `from None`: a traceback does not carry httpx2's message either.
            self.assertTrue(error.__suppress_context__)


class EngineTests(SimpleTestCase):
    def test_tests_run_on_the_fake_engine(self):
        from django.conf import settings
        self.assertEqual(settings.TREG_ENGINE, "fake")

    def test_manage_py_test_overrides_an_exported_engine(self):
        import os
        import sys

        from llm.tests import load_manage_py
        manage = load_manage_py()
        with mock.patch.dict(os.environ, {"TREG_ENGINE": "http"}), \
                mock.patch.object(sys, "argv", ["manage.py", "test"]), \
                mock.patch("django.core.management.execute_from_command_line"):
            manage.main()
            self.assertEqual(os.environ["TREG_ENGINE"], "fake")

    @override_settings(TREG_ENGINE="")
    def test_an_empty_engine_is_refused(self):
        with self.assertRaises(ImproperlyConfigured):
            client.call(KEY, client.PEOPLE, body={})

    @override_settings(TREG_ENGINE="real")
    def test_an_unknown_engine_is_refused(self):
        with self.assertRaises(ImproperlyConfigured):
            client.call(KEY, client.PEOPLE, body={})

    def test_the_fake_engine_never_opens_a_connection(self):
        with mock.patch("treg.client.httpx2.request") as sent:
            client.call(KEY, client.DOMAINS, query={"company": "Acme"})
        sent.assert_not_called()


class FakeEngineTests(SimpleTestCase):
    """Deterministic answers in the shape of treg's, for the tests of the chain."""

    def test_domain_finder_turns_a_name_into_domains(self):
        data = client.call(KEY, client.DOMAINS, query={"company": "Atelier Lumière"}).data["data"]
        self.assertEqual(data[0], {"domain": "atelier-lumiere.fr", "company_name": "Atelier Lumière",
                                   "email_count": 12})
        self.assertEqual(client.call(KEY, client.DOMAINS, query={"company": "Inconnu SA"}).data["data"], [])

    def test_people_search_answers_people_of_the_domain(self):
        answer = client.call(KEY, client.PEOPLE, body={"where": {"company": {"domain": "acme.fr"},
                                                                 "person": {"department": ["hr"]}}, "limit": 5})
        self.assertEqual(len(answer.data["data"]), 2)
        self.assertEqual(answer.data["data"][0]["company"]["domain"], "acme.fr")
        self.assertEqual(answer.cost_micro, 1900)
        empty = client.call(KEY, client.PEOPLE, body={"where": {"company": {"domain": "vide.fr"}}, "limit": 5})
        self.assertEqual((empty.data["data"], empty.cost_micro), ([], 0))

    def test_people_search_honours_the_limit(self):
        answer = client.call(KEY, client.PEOPLE, body={"where": {"company": {"domain": "acme.fr"}}, "limit": 1})
        self.assertEqual(len(answer.data["data"]), 1)

    def test_decision_makers_answers_one_person_with_a_valid_mail(self):
        data = client.call(KEY, client.DECISION_MAKERS,
                           body={"domain": "vide.fr", "decision_maker_category": ["hr"]}).data
        self.assertEqual(data["email_status"], "valid")
        self.assertTrue(data["valid_email"].endswith("@vide.fr"))
        none = client.call(KEY, client.DECISION_MAKERS,
                           body={"domain": "personne.fr", "decision_maker_category": ["hr"]}).data
        self.assertEqual(none["email_status"], "not_found")

    def test_email_find_answers_an_address_at_the_domain(self):
        data = client.call(KEY, client.EMAIL, body={"domain": "acme.fr", "full_name": "Camille Martin"}).data
        self.assertEqual(data["output"]["email"], "camille.martin@acme.fr")
        self.assertTrue(data["_treg"]["domain_match"])
        miss = client.call(KEY, client.EMAIL, body={"domain": "acme.fr", "full_name": "Hugo Sansmail"}).data
        self.assertIsNone(miss["output"]["email"])

    def test_fake_keys_say_how_treg_would_refuse(self):
        with self.assertRaises(client.KeyRefused) as rejected:
            client.call("refusee-0123456789", client.DOMAINS, query={"company": "x"})
        self.assertEqual(rejected.exception.kind, client.REJECTED)
        with self.assertRaises(client.KeyRefused) as credit:
            client.call("sanscredit-0123456789", client.DOMAINS, query={"company": "x"})
        self.assertEqual(credit.exception.kind, client.CREDIT)
        with self.assertRaises(client.Unavailable):
            client.call("enpanne-0123456789", client.DOMAINS, query={"company": "x"})
