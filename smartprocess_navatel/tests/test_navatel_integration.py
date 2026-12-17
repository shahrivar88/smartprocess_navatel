import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.install import before_uninstall
from smartprocess_navatel.integrations.navatel.api import click_to_dial
from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient
from smartprocess_navatel.integrations.navatel.crm_sink import upsert_call_log
from smartprocess_navatel.integrations.navatel.events import CallEvent
from smartprocess_navatel.integrations.navatel.webhook import apply_webhook_body, receive
from smartprocess_navatel.tests.helpers import configure_settings


def _body(**values) -> bytes:
    payload = {
        "callID": "nav-test-call",
        "source": "09120000000",
        "destination": "100",
        "direction": "incoming",
        "eventType": "ringing",
    }
    payload.update(values)
    return json.dumps(payload).encode()


DIAL_USER = "navatel.dial.user@example.test"


def _give_dial_user_mapping(extension: str = "210") -> str:
    user = _use_dial_user_without_mapping()
    frappe.get_doc(
        {
            "doctype": "Navatel User Mapping",
            "user": user,
            "extension": extension,
            "enabled": 1,
            "default_outgoing": 1,
        }
    ).insert(ignore_permissions=True)
    return user


def _use_dial_user_without_mapping() -> str:
    """Run as a dedicated user who has no Navatel mapping.

    Call-placing paths no longer fall back to ``operator_from``. The test still
    uses a dedicated user so leftover mappings on the site cannot hide a refusal.
    """
    if not frappe.db.exists("User", DIAL_USER):
        frappe.get_doc(
            {
                "doctype": "User",
                "email": DIAL_USER,
                "first_name": "Navatel Dial",
                "send_welcome_email": 0,
                "enabled": 1,
            }
        ).insert(ignore_permissions=True)
    frappe.db.delete("Navatel User Mapping", {"user": DIAL_USER})
    frappe.set_user(DIAL_USER)
    return DIAL_USER


class TestNavatelIntegration(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        configure_settings()
        self.network = patch(
            "smartprocess_navatel.integrations.navatel.client.urlopen_no_redirect",
            side_effect=AssertionError("network is blocked in tests"),
        )
        self.network.start()

    def tearDown(self):
        self.network.stop()
        frappe.set_user("Administrator")
        super().tearDown()

    def test_settings_validation(self):
        invalid = (
            {"webrtc_enabled": 1, "websocket_url": ""},
            {"websocket_url": "http://example.test/ws"},
            {"webhook_enabled": 1, "webhook_api_key": ""},
            {"api_base_url": "http://navaphone.com"},
            {"recording_base_url": "http://files.example"},
            {"cdr_logs_endpoint": "https://evil.test/{tenant}"},
            {"missed_calls_endpoint": "/missed/{tenant}"},
            {"request_timeout": 500},
            {"outbound_proxy_enabled": 1, "outbound_proxy_host": ""},
        )
        for values in invalid:
            doc = frappe.get_doc("Navatel Settings")
            doc.update(values)
            self.assertRaises(frappe.ValidationError, doc.save)

    def test_webhook_creates_one_call_log_and_ignores_duplicate(self):
        first = apply_webhook_body(_body())
        second = apply_webhook_body(_body())
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["event"], first["event"])
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-test-call"}), 1)
        log = frappe.get_doc("CRM Call Log", first["crm_call_log"])
        self.assertEqual(log.medium, "Navatel")
        self.assertEqual(log.telephony_medium, "Manual")
        self.assertEqual(getattr(log, "from"), "09120000000")
        self.assertEqual(log.status, "Ringing")

    def test_missing_webhook_fields_do_not_create_a_call_log(self):
        result = apply_webhook_body(json.dumps({"eventType": "ringing"}).encode())
        self.assertIsNone(result["crm_call_log"])
        self.assertTrue(result["event"])

    def test_undocumented_direction_does_not_create_a_call_log(self):
        result = apply_webhook_body(_body(callID="nav-inbound", direction="inbound"))
        self.assertIsNone(result["crm_call_log"])

    def test_late_ringing_does_not_downgrade_completed(self):
        apply_webhook_body(
            _body(callID="nav-order", direction="outgoing", eventType="hangup", state="answered", duration=9, destination="09121234501")
        )
        apply_webhook_body(_body(callID="nav-order", direction="outgoing", eventType="ringing", destination="09121234501"))
        self.assertEqual(frappe.db.get_value("CRM Call Log", {"id": "nav-order"}, "status"), "Completed")

    def test_other_medium_is_not_overwritten(self):
        log = frappe.new_doc("CRM Call Log")
        log.id = "nav-other"
        log.medium = "Twilio"
        log.type = "Incoming"
        log.status = "Ringing"
        setattr(log, "from", "1")
        log.to = "2"
        log.insert()
        event = CallEvent(
            provider_call_id="nav-other",
            source="1",
            destination="2",
            direction="incoming",
            event_type="answer",
        )
        self.assertIsNone(upsert_call_log(event))
        self.assertEqual(frappe.db.get_value("CRM Call Log", log.name, "medium"), "Twilio")

    def test_contact_match_uses_normalized_number(self):
        contact = frappe.get_doc(
            {
                "doctype": "Contact",
                "first_name": "Navatel",
                "phone_nos": [{"phone": "+989000000091", "is_primary_phone": 1}],
            }
        ).insert()
        result = apply_webhook_body(_body(callID="nav-contact", source="09000000091", destination="100"))
        log = frappe.get_doc("CRM Call Log", result["crm_call_log"])
        linked = [(row.link_doctype, row.link_name) for row in log.links]
        self.assertIn(("Contact", contact.name), linked)
        contact.reload()
        self.assertEqual(contact.phone_nos[0].phone, "+989000000091")

    def test_lead_match_sets_reference(self):
        from smartprocess_navatel.tests.helpers import require_crm_lead_insert

        require_crm_lead_insert(self)
        lead = frappe.get_doc(
            {
                "doctype": "CRM Lead",
                "naming_series": "CRM-LEAD-.YYYY.-",
                "first_name": "Navatel",
                "mobile_no": "+989000000092",
            }
        ).insert()
        result = apply_webhook_body(_body(callID="nav-lead", source="09000000092", destination="100"))
        log = frappe.get_doc("CRM Call Log", result["crm_call_log"])
        # The call links the Lead through the Dynamic Link table only (same as CRM's
        # native Twilio/Exotel integrations), never through the top-level
        # ``reference_docname`` field, so the timeline shows exactly one activity.
        linked = [(row.link_doctype, row.link_name) for row in log.links]
        self.assertIn(("CRM Lead", lead.name), linked)
        self.assertFalse(log.reference_docname)

    def test_mutating_dial_methods_are_post_only(self):
        from smartprocess_navatel.integrations.navatel import api

        allowed = frappe.allowed_http_methods_for_whitelisted_func
        self.assertEqual(allowed[api.click_to_dial], ["POST"])
        self.assertEqual(allowed[api.crm_call], ["POST"])
        self.assertEqual(allowed[api.call_party], ["POST"])

    def test_execute_without_a_mapping_cannot_use_operator_from(self):
        configure_settings(
            enabled=1, api_enabled=1, admin_phone="100", operator_from="200", api_token="token-value"
        )
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            _use_dial_user_without_mapping()
            self.assertRaises(frappe.ValidationError, click_to_dial, "09120000000", 1)

    def test_dry_run_does_not_call_navatel(self):
        _give_dial_user_mapping()
        result = click_to_dial("09121111111", execute=0)
        self.assertFalse(result["executed"])
        self.assertEqual(result["payload"]["to"], "989121111111")
        self.assertNotIn("api_token", result["payload"])
        self.assertNotIn("admin", result["payload"])
        detail = " ".join(frappe.get_all("Navatel API Log", pluck="detail"))
        self.assertNotIn("Authorization", detail)

    def test_execute_uses_client_once_and_hides_token(self):
        settings = frappe.get_doc("Navatel Settings")
        settings.enabled = 1
        settings.api_enabled = 1
        settings.admin_phone = "100"
        settings.operator_from = "200"
        settings.api_token = "token-value"
        settings.click_to_dial_endpoint = "/custom/dial"
        settings.request_timeout = 9
        settings.save()
        calls = []

        def fake_request(client, method, path, body=None, auth=False):
            calls.append({"method": method, "path": path, "body": body, "auth": auth, "timeout": client.timeout})
            return HttpResult(200, "{}", None)

        with patch.object(NavatelClient, "request", fake_request):
            _give_dial_user_mapping("210")
            result = click_to_dial("09120000000", execute=1)
        self.assertEqual(len(calls), 1)
        self.assertTrue(result["executed"])
        self.assertEqual(calls[0]["body"]["admin"], "100")
        self.assertEqual(calls[0]["body"]["from"], "210")
        self.assertNotEqual(calls[0]["body"]["from"], "200")
        self.assertEqual(calls[0]["path"], "/custom/dial")
        self.assertEqual(calls[0]["timeout"], 9)
        self.assertNotIn("token-value", json.dumps(result))
        logged = json.dumps(frappe.get_all("Navatel API Log", fields=["endpoint", "detail", "destination"]))
        self.assertNotIn("token-value", logged)

    def test_failed_dial_returns_navatel_reason_without_token(self):
        configure_settings(
            enabled=1, api_enabled=1, admin_phone="100", operator_from="200", api_token="token-value"
        )
        body = '{"message": "invalid to number", "echo": "***"}'
        with patch.object(NavatelClient, "request", lambda *args, **kwargs: HttpResult(400, body, None)):
            _give_dial_user_mapping("210")
            result = click_to_dial("09120000000", execute=1)
        self.assertEqual(result["status"], 400)
        self.assertIn("invalid to number", result["error"])
        detail = frappe.get_all("Navatel API Log", filters={"executed": 1}, pluck="detail")
        self.assertIn("invalid to number", detail[0])
        self.assertNotIn("token-value", json.dumps(result))

    def test_execute_is_refused_while_connection_is_disabled(self):
        settings = frappe.get_doc("Navatel Settings")
        settings.enabled = 0
        settings.api_enabled = 1
        settings.admin_phone = "100"
        settings.operator_from = "200"
        settings.api_token = "token-value"
        settings.save()
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            self.assertRaises(frappe.ValidationError, click_to_dial, "09120000000", 1)

    def test_disabled_webhook_rejects_guest(self):
        frappe.set_user("Guest")
        try:
            self.assertRaises(frappe.PermissionError, receive)
        finally:
            frappe.set_user("Administrator")

    def test_uninstall_keeps_crm_call_log(self):
        result = apply_webhook_body(_body(callID="nav-keep"))
        before_uninstall()
        self.assertTrue(frappe.db.exists("CRM Call Log", result["crm_call_log"]))

    def test_webhook_does_not_download_recording(self):
        before = frappe.db.count("File")
        apply_webhook_body(_body(callID="nav-rec", rec_file="rec/a.wav", eventType="hangup", state="answered"))
        self.assertEqual(frappe.db.count("File"), before)

    def test_bare_country_code_number_is_stored_as_e164(self):
        """A bare 98XXXXXXXXXX caller must reach CRM's timeline resolver as E.164,
        otherwise a Lead stored in the national shape shows as Unknown."""
        result = apply_webhook_body(_body(callID="nav-bare", source="989121234567", destination="100"))
        log = frappe.get_doc("CRM Call Log", result["crm_call_log"])
        self.assertEqual(getattr(log, "from"), "+989121234567")

    def test_outgoing_operator_leg_does_not_create_a_call_log(self):
        """The operator leg of a two-leg click2dial reports an internal extension
        (210/308) as the destination, not the customer. It must not become a
        customer-facing 'outgoing call to 210' in the CRM timeline."""
        result = apply_webhook_body(
            _body(callID="0_1000000001@192.0.2.10", direction="outgoing", source="989121234590", destination="210")
        )
        self.assertIsNone(result["crm_call_log"])
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "0_1000000001@192.0.2.10"}), 0)
