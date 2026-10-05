import functools
import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.integrations.navatel import status
from smartprocess_navatel.integrations.navatel.api import read_cdr
from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient
from smartprocess_navatel.integrations.navatel.mapping import resolve_from_number
from smartprocess_navatel.integrations.navatel.states import CONNECTED, DISABLED, ERROR, NOT_CONFIGURED, READY
from smartprocess_navatel.integrations.navatel.webhook import apply_webhook_body
from smartprocess_navatel.integrations.navatel.webrtc import webrtc_state
from smartprocess_navatel.navatel.doctype.navatel_settings.navatel_settings import restore_default_endpoints
from smartprocess_navatel.tests.helpers import configure_settings

STATUS_FIELDS = (
    "api_connectivity_status",
    "api_auth_status",
    "cdr_read_status",
    "missed_calls_status",
    "webhook_status",
    "sip_configuration_status",
    "webrtc_configuration_status",
    "recording_status",
)

API_READY = {
    "enabled": 1,
    "api_enabled": 1,
    "api_token": "tok-SECRET-1",
    "tenant": "tenant.example",
}

URLOPEN = "smartprocess_navatel.integrations.navatel.client.urllib.request.urlopen"


class _Recorder:
    def __init__(self, result: HttpResult):
        self.result = result
        self.calls = []

    def __get__(self, client, owner=None):
        return functools.partial(self, client)

    def __call__(self, client, method, path, body=None, auth=False):
        self.calls.append({"base": client.base_url, "method": method, "path": path, "timeout": client.timeout})
        return self.result


class TestSettingsAndStatus(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        self.network = patch(URLOPEN, side_effect=AssertionError("network is blocked in tests"))
        self.network.start()

    def tearDown(self):
        self.network.stop()
        frappe.set_user("Administrator")
        super().tearDown()

    def _statuses(self) -> dict:
        return {field: frappe.db.get_single_value("Navatel Settings", field) for field in STATUS_FIELDS}

    def test_everything_is_disabled_by_default(self):
        configure_settings()
        self.assertEqual(set(self._statuses().values()), {DISABLED})

    def test_filled_fields_never_mean_connected(self):
        configure_settings(enabled=1, api_enabled=1)
        values = self._statuses()
        self.assertEqual(values["api_connectivity_status"], READY)
        self.assertEqual(values["api_auth_status"], NOT_CONFIGURED)
        configure_settings(**API_READY)
        values = self._statuses()
        self.assertEqual(values["api_auth_status"], READY)
        self.assertEqual(values["cdr_read_status"], READY)
        self.assertNotIn(CONNECTED, values.values())

    def test_missing_configuration_does_not_call_network(self):
        configure_settings(enabled=1, api_enabled=1)
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            result = status.test_authentication()
        self.assertEqual(result["status"], NOT_CONFIGURED)
        self.assertIn("Tenant", result["detail"])

    def test_disabled_connection_does_not_call_network(self):
        configure_settings(**{**API_READY, "enabled": 0})
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            self.assertEqual(status.test_api_connectivity()["status"], DISABLED)

    def test_connectivity_is_connected_only_after_a_response(self):
        configure_settings(enabled=1, api_enabled=1)
        with patch.object(NavatelClient, "request", _Recorder(HttpResult(None, "", "URLError: down"))):
            self.assertEqual(status.test_api_connectivity()["status"], ERROR)
        with patch.object(NavatelClient, "request", _Recorder(HttpResult(404, "", None))):
            self.assertEqual(status.test_api_connectivity()["status"], CONNECTED)
        self.assertEqual(frappe.db.get_single_value("Navatel Settings", "api_connectivity_status"), CONNECTED)

    def test_authentication_result_and_reset_on_change(self):
        configure_settings(**API_READY)
        with patch.object(NavatelClient, "request", _Recorder(HttpResult(401, "", None))):
            self.assertEqual(status.test_authentication()["status"], ERROR)
        with patch.object(NavatelClient, "request", _Recorder(HttpResult(200, "[]", None))):
            self.assertEqual(status.test_authentication()["status"], CONNECTED)
        settings = frappe.get_single("Navatel Settings")
        settings.inbound_did = "021000"
        settings.save()
        self.assertEqual(settings.api_auth_status, CONNECTED)
        settings.tenant = "other.example"
        settings.save()
        self.assertEqual(settings.api_auth_status, READY)
        with patch.object(NavatelClient, "request", _Recorder(HttpResult(200, "[]", None))):
            self.assertEqual(status.test_authentication()["status"], CONNECTED)
        settings = frappe.get_single("Navatel Settings")
        settings.api_token = "new-token"
        settings.save()
        self.assertEqual(settings.api_auth_status, READY)

    def test_cdr_uses_configured_endpoint_offset_and_timeout(self):
        configure_settings(
            **API_READY,
            cdr_logs_endpoint="/custom/{tenant}/logs/{offset}",
            default_offset=5,
            request_timeout=7,
        )
        recorder = _Recorder(HttpResult(200, json.dumps({"data": [1, 2, 3]}), None))
        with patch.object(NavatelClient, "request", recorder):
            result = status.test_cdr_read()
            read_cdr(offset=40)
        self.assertEqual(result["status"], CONNECTED)
        self.assertIn("3", result["detail"])
        self.assertEqual(recorder.calls[0]["path"], "/custom/tenant.example/logs/5")
        self.assertEqual(recorder.calls[0]["timeout"], 7)
        self.assertEqual(recorder.calls[0]["base"], "https://api.example.test")
        self.assertEqual(recorder.calls[1]["path"], "/custom/tenant.example/logs/40")

    def test_cdr_non_json_is_error(self):
        configure_settings(**API_READY)
        with patch.object(NavatelClient, "request", _Recorder(HttpResult(200, "<html>", None))):
            self.assertEqual(status.test_cdr_read()["status"], ERROR)

    def test_missed_calls(self):
        configure_settings(**API_READY, missed_calls_endpoint="/missed/{offset}")
        recorder = _Recorder(HttpResult(200, "[{}]", None))
        with patch.object(NavatelClient, "request", recorder):
            result = status.test_missed_calls()
        self.assertEqual(result["status"], CONNECTED)
        self.assertEqual(recorder.calls[0]["path"], "/missed/0")
        self.assertEqual(frappe.db.get_single_value("Navatel Settings", "missed_calls_status"), CONNECTED)

    def test_sip_readiness_uses_shared_values_only(self):
        """Register name and password are per-user now, so they gate no shared status."""
        configure_settings(enabled=1, sip_enabled=1, sip_server_host="sip.example.test")
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            self.assertEqual(status.test_sip_configuration()["status"], READY)
        self.assertEqual(frappe.db.get_single_value("Navatel Settings", "sip_configuration_status"), READY)

        # A missing shared SIP value returns the status to «آماده تست», with no per-user input.
        frappe.db.set_single_value("Navatel Settings", "sip_transport", "")
        result = status.test_sip_configuration()
        self.assertEqual(result["status"], NOT_CONFIGURED)
        self.assertIn("Transport", result["detail"])
        self.assertEqual(frappe.db.get_single_value("Navatel Settings", "sip_configuration_status"), NOT_CONFIGURED)

    def test_webrtc_readiness_needs_the_shared_wss_endpoint(self):
        configure_settings(enabled=1, webrtc_enabled=1, websocket_url="wss://ws.example.test")
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            self.assertEqual(status.test_webrtc_configuration()["status"], READY)

        # Per-user SIP credentials live on the mapping, so only the shared WSS endpoint gates WebRTC.
        frappe.db.set_single_value("Navatel Settings", "websocket_url", "")
        self.assertEqual(status.test_webrtc_configuration()["status"], NOT_CONFIGURED)
        self.assertEqual(webrtc_state(frappe.get_single("Navatel Settings"))[0], NOT_CONFIGURED)

    def test_sip_outbound_proxy_is_required_when_enabled(self):
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_server_host="sip.example.test",
            outbound_proxy_enabled=1,
            outbound_proxy_host="proxy.example.test",
            outbound_proxy_port=5070,
        )
        self.assertEqual(frappe.db.get_single_value("Navatel Settings", "sip_configuration_status"), READY)

    def test_recording_status(self):
        configure_settings(enabled=1, recording_enabled=1)
        self.assertEqual(frappe.db.get_single_value("Navatel Settings", "recording_status"), NOT_CONFIGURED)
        configure_settings(enabled=1, recording_enabled=1, api_token="tok")
        self.assertEqual(frappe.db.get_single_value("Navatel Settings", "recording_status"), READY)

    def test_webhook_connected_only_after_accepted_event(self):
        configure_settings(enabled=1, webhook_enabled=1, webhook_api_key="wh-SECRET-2")
        self.assertEqual(frappe.db.get_single_value("Navatel Settings", "webhook_status"), READY)
        apply_webhook_body(json.dumps({"eventType": "ringing", "callID": "nav-status"}).encode())
        settings = frappe.get_single("Navatel Settings")
        self.assertEqual(settings.webhook_status, CONNECTED)
        settings.inbound_did = "021000"
        settings.save()
        self.assertEqual(settings.webhook_status, CONNECTED)
        settings.webhook_api_key = "wh-other"
        settings.save()
        self.assertEqual(settings.webhook_status, READY)

    def test_restore_default_endpoints(self):
        configure_settings(cdr_logs_endpoint="/changed/{offset}", click_to_dial_endpoint="/changed")
        restored = restore_default_endpoints()
        meta = frappe.get_meta("Navatel Settings")
        self.assertEqual(restored["cdr_logs_endpoint"], meta.get_field("cdr_logs_endpoint").default)
        self.assertEqual(
            frappe.db.get_single_value("Navatel Settings", "click_to_dial_endpoint"),
            meta.get_field("click_to_dial_endpoint").default,
        )

    def test_secrets_do_not_leak(self):
        secrets = ("tok-SECRET-1", "wh-SECRET-2", "sip-SECRET-3", "turn-SECRET-4")
        configure_settings(
            **API_READY,
            webhook_enabled=1,
            webhook_api_key=secrets[1],
            sip_password=secrets[2],
            turn_password=secrets[3],
        )
        errors_before = frappe.db.count("Error Log")
        self.network.stop()
        try:
            with patch(URLOPEN, side_effect=OSError("failed " + " ".join(secrets))):
                result = status.test_authentication()
        finally:
            self.network.start()
        self.assertEqual(result["status"], ERROR)
        visible = json.dumps(
            {
                "result": result,
                "last": frappe.db.get_single_value("Navatel Settings", "last_test_result"),
                "logs": frappe.get_all("Navatel API Log", fields=["endpoint", "detail", "destination"]),
                "settings": frappe.get_single("Navatel Settings").as_dict(),
                "messages": getattr(frappe.local, "message_log", []),
            },
            default=str,
        )
        for secret in secrets:
            self.assertNotIn(secret, visible)
        self.assertEqual(frappe.db.count("Error Log"), errors_before)

    def test_user_mapping_default_outgoing_and_fallback(self):
        """The global operator only applies to a user with no usable mapping of their own."""
        configure_settings(operator_from="999")
        user = _make_user_without_mapping()
        self.assertEqual(resolve_from_number(user), "999")
        _mapping(user, "201")
        self.assertEqual(resolve_from_number(user), "201")
        _mapping(user, "202")
        self.assertEqual(resolve_from_number(user), "999")
        _mapping(user, "203", default_outgoing=1)
        self.assertEqual(resolve_from_number(user), "203")
        self.assertRaises(frappe.ValidationError, _mapping, user, "204", default_outgoing=1)
        self.assertRaises(frappe.ValidationError, _mapping, user, "201")


FALLBACK_USER = "navatel.fallback@example.test"


def _make_user_without_mapping() -> str:
    """A dedicated user, so a mapping that exists on the site cannot change the outcome."""
    if not frappe.db.exists("User", FALLBACK_USER):
        frappe.get_doc(
            {
                "doctype": "User",
                "email": FALLBACK_USER,
                "first_name": "Navatel Fallback",
                "send_welcome_email": 0,
                "enabled": 1,
            }
        ).insert(ignore_permissions=True)
    frappe.db.delete("Navatel User Mapping", {"user": FALLBACK_USER})
    return FALLBACK_USER


def _mapping(user: str, extension: str, default_outgoing: int = 0):
    return frappe.get_doc(
        {
            "doctype": "Navatel User Mapping",
            "user": user,
            "extension": extension,
            "enabled": 1,
            "default_outgoing": default_outgoing,
        }
    ).insert()
