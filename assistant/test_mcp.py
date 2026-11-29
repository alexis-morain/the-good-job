"""The MCP transport (plan 2026-11-29, D1 to D3, D12 and contract S7, S8): a stateless JSON-RPC endpoint behind a
Bearer token, one application/json answer per POST."""
import json
from unittest import mock

from django.test import Client as TestClient, TestCase, override_settings

from accounts.testing import make_finished_profile
from assistant import mcp, oauth
from assistant.models import Grant
from assistant.testing import connect
from config.testing import PLAIN_STATIC

SITE = "https://thegoodjob.example.fr"


class MCPCase(TestCase):
    def setUp(self):
        super().setUp()
        self.user = make_finished_profile("nora@example.fr").user
        self.grant, self.access, _ = connect(self.user)

    def rpc(self, method, params=None, id=1, token=None, headers=None, client=None):
        body = {"jsonrpc": "2.0", "method": method}
        if id is not None:
            body["id"] = id
        if params is not None:
            body["params"] = params
        return self.post(body, token=token, headers=headers, client=client)

    def post(self, body, token=None, headers=None, client=None):
        extra = {"HTTP_AUTHORIZATION": f"Bearer {token or self.access}", "HTTP_ACCEPT": "application/json, "
                 "text/event-stream", **(headers or {})}
        raw = body if isinstance(body, (str, bytes)) else json.dumps(body)
        return (client or self.client).post("/mcp", raw, content_type="application/json", **extra)

    def call(self, name, arguments=None):
        response = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["result"]


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class AuthenticationTests(MCPCase):
    def test_without_a_token_the_client_learns_where_to_authorize(self):
        response = self.client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response["WWW-Authenticate"],
                         f'Bearer resource_metadata="{SITE}/.well-known/oauth-protected-resource/mcp"')

    def test_a_refused_token_says_invalid_token(self):
        response = self.rpc("initialize", token="tgj_at_faux")
        self.assertEqual(response.status_code, 401)
        self.assertIn('error="invalid_token"', response["WWW-Authenticate"])
        self.assertIn("resource_metadata=", response["WWW-Authenticate"])

    def test_a_refresh_token_is_not_an_access_token(self):
        _, _, refresh = connect(self.user)
        self.assertEqual(self.rpc("initialize", token=refresh).status_code, 401)

    def test_a_session_cookie_is_never_enough(self):
        self.client.force_login(self.user)
        response = self.client.post("/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 401)

    def test_no_csrf_token_is_needed(self):
        client = TestClient(enforce_csrf_checks=True)
        self.assertEqual(self.rpc("ping", client=client).status_code, 200)

    def test_a_foreign_plain_http_origin_is_refused(self):
        self.assertEqual(self.rpc("ping", headers={"HTTP_ORIGIN": "http://evil.example"}).status_code, 403)
        for origin in ("https://claude.ai", "http://localhost:6274"):
            self.assertEqual(self.rpc("ping", headers={"HTTP_ORIGIN": origin}).status_code, 200, origin)

    def test_a_deleted_connection_ends_access(self):
        oauth.disconnect(self.user, self.grant.pk)
        self.assertEqual(self.rpc("ping").status_code, 401)


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class ProtocolTests(MCPCase):
    def test_initialize(self):
        response = self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "essai", "version": "1"}})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/json")
        self.assertNotIn("Mcp-Session-Id", response)
        result = response.json()["result"]
        self.assertEqual(response.json()["id"], 1)
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "the-good-job")
        self.assertIn("tools", result["capabilities"])
        self.assertIn("jamais", result["instructions"])

    def test_an_unknown_version_gets_the_latest(self):
        result = self.rpc("initialize", {"protocolVersion": "1999-01-01"}).json()["result"]
        self.assertEqual(result["protocolVersion"], mcp.VERSIONS[0])

    def test_an_unknown_protocol_header_is_refused(self):
        response = self.rpc("ping", headers={"HTTP_MCP_PROTOCOL_VERSION": "1999-01-01"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.rpc("ping", headers={"HTTP_MCP_PROTOCOL_VERSION": "2025-06-18"}).status_code, 200)

    def test_a_notification_gets_202_and_no_body(self):
        response = self.rpc("notifications/initialized", id=None)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.content, b"")

    def test_ping(self):
        self.assertEqual(self.rpc("ping").json(), {"jsonrpc": "2.0", "id": 1, "result": {}})

    def test_unknown_method(self):
        self.assertEqual(self.rpc("resources/list").json()["error"]["code"], -32601)

    def test_a_body_that_is_not_json(self):
        response = self.post("{")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], -32700)

    def test_a_batch_or_a_bad_request_is_refused(self):
        for body in ([{"jsonrpc": "2.0", "id": 1, "method": "ping"}], {"id": 1, "method": "ping"},
                     {"jsonrpc": "2.0", "id": 1, "method": 3}, {"jsonrpc": "2.0", "id": {}, "method": "ping"}):
            response = self.post(body)
            self.assertEqual(response.status_code, 400, body)
            self.assertEqual(response.json()["error"]["code"], -32600, body)

    def test_a_response_from_the_client_is_accepted(self):
        self.assertEqual(self.post({"jsonrpc": "2.0", "id": 5, "result": {}}).status_code, 202)

    def test_get_and_delete_are_not_offered(self):
        auth = {"HTTP_AUTHORIZATION": f"Bearer {self.access}"}
        self.assertEqual(self.client.get("/mcp", **auth).status_code, 405)
        self.assertEqual(self.client.delete("/mcp", **auth).status_code, 405)

    def test_a_body_too_long_is_refused(self):
        response = self.post({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"x": "a" * mcp.MAX_BODY}})
        self.assertEqual(response.status_code, 413)

    def test_a_content_length_that_is_not_a_number_is_refused(self):
        response = self.post({"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"CONTENT_LENGTH": "abc"})
        self.assertEqual(response.status_code, 400)

    def test_the_trailing_slash_answers_too(self):
        response = self.client.post("/mcp/", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
                                    content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.access}")
        self.assertEqual(response.status_code, 200)

    def test_calls_are_counted_on_the_connection(self):
        self.rpc("ping")
        self.rpc("ping")
        grant = Grant.objects.get(pk=self.grant.pk)
        self.assertEqual(grant.calls, 2)
        self.assertIsNotNone(grant.last_used_at)

    def test_past_the_rate_limit_429(self):
        with mock.patch.object(oauth, "CALLS_PER_MINUTE", 2):
            self.rpc("ping")
            self.rpc("ping")
            response = self.rpc("ping")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["error"]["code"], -32000)
        self.assertIn("Retry-After", response)

    def test_a_crash_in_a_tool_is_an_error_result_without_details(self):
        with mock.patch.dict(mcp.HANDLERS, {"mon_profil": mock.Mock(side_effect=RuntimeError("SECRET"))}), \
                self.assertLogs("assistant.mcp", "ERROR") as logs:
            result = self.call("mon_profil")
        self.assertTrue(result["isError"])
        self.assertNotIn("SECRET", json.dumps(result))
        self.assertNotIn("SECRET", "\n".join(logs.output))


@override_settings(SITE_URL=SITE, STORAGES=PLAIN_STATIC)
class ToolListTests(MCPCase):
    def tools(self):
        return {tool["name"]: tool for tool in self.rpc("tools/list").json()["result"]["tools"]}

    def test_every_tool_is_listed_with_a_schema(self):
        tools = self.tools()
        self.assertEqual(set(tools), {"nouveautes", "chercher_offres", "offre", "mon_profil", "donner_avis", "suivre",
                                      "preparer_message", "trouver_decideur", "voir_mail"})
        for name, tool in tools.items():
            self.assertEqual(tool["inputSchema"]["type"], "object", name)
            self.assertFalse(tool["inputSchema"]["additionalProperties"], name)
            self.assertTrue(tool["description"], name)
            self.assertTrue(tool["annotations"]["title"], name)

    def test_annotations(self):
        tools = self.tools()
        for name in ("nouveautes", "chercher_offres", "offre", "mon_profil"):
            self.assertTrue(tools[name]["annotations"]["readOnlyHint"], name)
            self.assertFalse(tools[name]["annotations"]["openWorldHint"], name)
        for name in ("donner_avis", "suivre", "preparer_message", "trouver_decideur", "voir_mail"):
            self.assertFalse(tools[name]["annotations"]["readOnlyHint"], name)
        self.assertFalse(tools["donner_avis"]["annotations"]["destructiveHint"])
        self.assertTrue(tools["donner_avis"]["annotations"]["idempotentHint"])
        self.assertTrue(tools["suivre"]["annotations"]["destructiveHint"])
        for name in ("preparer_message", "trouver_decideur", "voir_mail"):
            self.assertTrue(tools[name]["annotations"]["openWorldHint"], name)
            self.assertFalse(tools[name]["annotations"]["idempotentHint"], name)

    def test_an_unknown_tool_or_bad_arguments_are_protocol_errors(self):
        for params in ({"name": "envoyer"}, {"name": "offre", "arguments": {}},
                       {"name": "offre", "arguments": {"offre_id": "1"}},
                       {"name": "offre", "arguments": {"offre_id": 1, "autre": 2}},
                       {"name": "offre", "arguments": []}, {"arguments": {}}):
            response = self.rpc("tools/call", params)
            self.assertEqual(response.json()["error"]["code"], -32602, params)
            self.assertNotIn("autre", response.content.decode())
