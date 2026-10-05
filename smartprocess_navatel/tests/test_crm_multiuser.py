"""Multi-user, CRM-facing behaviour of the Navatel integration.

Every test is hermetic: no HTTP request is made and no real call is placed.
``urllib.request.urlopen`` is blocked for the whole class, and each test drives the
code through the same entry points the CRM frontend and Navatel use.
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.integrations.navatel.api import crm_call
from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient
from smartprocess_navatel.integrations.navatel.events import CallEvent
from smartprocess_navatel.integrations.navatel.mapping import (
    REASON_MULTIPLE,
    REASON_NONE,
    REASON_OK,
    is_shared_extension,
    resolve_user_from,
    user_for_extension,
)
from smartprocess_navatel.integrations.navatel.notify import notify_incoming_call
from smartprocess_navatel.integrations.navatel.recording import (
    RecordingPathRejected,
    assert_safe_recording_path,
    assert_trusted_recording_path,
)
from smartprocess_navatel.integrations.navatel.selfservice import (
    disable_my_phone,
    get_my_phone,
    save_my_phone,
)
from smartprocess_navatel.integrations.navatel.states import CONNECTED
from smartprocess_navatel.integrations.navatel.webhook import (
    AUTH_MODE_AUTHORIZATION_HEADER,
    handle_webhook_call,
    is_public_webhook_path,
)
from smartprocess_navatel.tests.helpers import configure_settings

USER_A = "navatel.test.a@example.test"
USER_B = "navatel.test.b@example.test"
EXT_A = "990001"
EXT_A2 = "990003"
EXT_B = "990002"
EXT_SHARED = "990090"
WEBHOOK_KEY = "test-webhook-key"
API_TOKEN = "super-secret-token"
ADMIN_NUMBER = "989120000001"
CONTACT_NUMBER = "+989121234501"
LEAD_NUMBER = "+989121234502"
OUTGOING_NUMBER = "+989121234503"


def _error_text(exc) -> str:
    parts = [str(exc)]
    parts.extend(str(part) for part in (getattr(exc, "messages", None) or []))
    return " ".join(parts)


def _webhook_body(**values) -> bytes:
    payload = {
        "callID": "nav-mu-call",
        "source": "09120000000",
        "destination": "100",
        "direction": "incoming",
        "eventType": "ringing",
    }
    payload.update(values)
    return json.dumps(payload).encode()


def _auth_header(key: str = WEBHOOK_KEY):
    return {"ApiKey": key}.get


def _make_user(email: str, first_name: str) -> str:
    if not frappe.db.exists("User", email):
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": first_name,
                "send_welcome_email": 0,
                "enabled": 1,
            }
        ).insert(ignore_permissions=True)
    return email


MAPPING_OVERRIDE_FIELDS = (
    "sip_domain_override",
    "sip_server_host_override",
    "sip_port_override",
    "sip_transport_override",
    "sip_register_expires_override",
    "outbound_proxy_host_override",
    "outbound_proxy_port_override",
)


def _make_mapping(user: str, extension: str, **values):
    doc = {
        "doctype": "Navatel User Mapping",
        "user": user,
        "extension": extension,
        "enabled": int(values.get("enabled", 1)),
        "default_outgoing": int(values.get("default_outgoing", 0)),
        "shared_extension": int(values.get("shared_extension", 0)),
        "sip_username": values.get("sip_username") or None,
        "sip_enabled": int(values.get("sip_enabled", 0)),
        "sip_password": values.get("sip_password") or None,
    }
    for fieldname in MAPPING_OVERRIDE_FIELDS:
        doc[fieldname] = values.get(fieldname)
    return frappe.get_doc(doc).insert(ignore_permissions=True)


class _FakeRequest:
    """Minimal stand-in for the Werkzeug request the router inspects."""

    def __init__(self, path: str, method: str = "POST", body: bytes = b"", headers=None):
        self.path = path
        self.method = method
        self._body = body
        self.headers = frappe._dict(headers or {})
        self.content_length = len(body)

    def get_data(self, cache: bool = False) -> bytes:
        return self._body


class TestNavatelCrmMultiuser(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        configure_settings(
            enabled=1,
            api_enabled=1,
            admin_phone=ADMIN_NUMBER,
            api_token=API_TOKEN,
            webhook_enabled=1,
            webhook_api_key=WEBHOOK_KEY,
            crm_base_url="https://erp.example.test",
        )
        self.network = patch(
            "smartprocess_navatel.integrations.navatel.client.urllib.request.urlopen",
            side_effect=AssertionError("network is blocked in tests"),
        )
        self.network.start()
        self.addCleanup(self.network.stop)
        self.realtime = patch("frappe.publish_realtime")
        self.realtime_mock = self.realtime.start()
        self.addCleanup(self.realtime.stop)
        self.user_a = _make_user(USER_A, "Navatel A")
        self.user_b = _make_user(USER_B, "Navatel B")

    def tearDown(self):
        frappe.set_user("Administrator")
        self._purge()
        super().tearDown()

    def _purge(self):
        """Keep tests independent: the class transaction rolls back only at the end."""
        users = ("in", (USER_A, USER_B))
        frappe.db.delete("Navatel API Log", {"user": users})
        frappe.db.delete("Navatel User Mapping", {"user": users})

    def _call_log(self, provider_call_id: str):
        name = frappe.db.get_value("CRM Call Log", {"id": provider_call_id}, "name")
        self.assertTrue(name, f"no CRM Call Log for {provider_call_id}")
        return frappe.get_doc("CRM Call Log", name)

    def _webhook_event(self, provider_call_id: str):
        name = frappe.db.get_value(
            "Navatel Webhook Event", {"provider_call_id": provider_call_id}, "name"
        )
        self.assertTrue(name, f"no Navatel Webhook Event for {provider_call_id}")
        return frappe.get_doc("Navatel Webhook Event", name)

    def _navatel_events(self):
        """Only the incoming-call popup events this app publishes, not framework traffic."""
        from smartprocess_navatel.integrations.navatel.notify import REALTIME_POPUP_EVENT

        return [
            call
            for call in self.realtime_mock.call_args_list
            if call.args and call.args[0] == REALTIME_POPUP_EVENT
        ]

    def _navatel_updates(self):
        """The answer/hangup events that update the popup already on screen."""
        from smartprocess_navatel.integrations.navatel.notify import REALTIME_UPDATE_EVENT

        return [
            call
            for call in self.realtime_mock.call_args_list
            if call.args and call.args[0] == REALTIME_UPDATE_EVENT
        ]

    # ---------------------------------------------------------------- settings

    def test_crm_base_url_is_normalised_and_must_be_https(self):
        doc = frappe.get_doc("Navatel Settings")
        doc.crm_base_url = "https://erp.example.test/"
        doc.save()
        self.assertEqual(doc.crm_base_url, "https://erp.example.test")
        self.assertEqual(doc.webhook_public_url, "https://erp.example.test/api/navatel/Voip/Call/")

        for bad in ("http://erp.example.test", "erp.example.test", "https://erp.example.test?x=1"):
            broken = frappe.get_doc("Navatel Settings")
            broken.crm_base_url = bad
            with self.assertRaises(frappe.ValidationError):
                broken.save()

    def test_reconciliation_window_is_validated(self):
        doc = frappe.get_doc("Navatel Settings")
        doc.cdr_reconciliation_lookback_hours = 999
        self.assertRaises(frappe.ValidationError, doc.save)

        fresh = frappe.get_doc("Navatel Settings")
        fresh.cdr_reconciliation_lookback_hours = 0
        fresh.save()
        self.assertEqual(fresh.cdr_reconciliation_lookback_hours, 24)

    def test_webhook_cannot_be_enabled_without_a_key(self):
        doc = frappe.get_doc("Navatel Settings")
        doc.webhook_enabled = 1
        with patch(
            "smartprocess_navatel.navatel.doctype.navatel_settings.navatel_settings.password_present",
            return_value=False,
        ):
            with self.assertRaises(frappe.ValidationError):
                doc.save()

    def test_webhook_path_is_exact(self):
        self.assertTrue(is_public_webhook_path("/api/navatel/Voip/Call/"))
        self.assertTrue(is_public_webhook_path("/api/navatel/Voip/Call"))
        self.assertFalse(is_public_webhook_path("/api/navatel/Voip/Call/extra"))
        self.assertFalse(is_public_webhook_path("/api/method/frappe.client.get_list"))
        self.assertFalse(is_public_webhook_path("/app/crm"))

    # ----------------------------------------------------------- user mapping

    def test_extension_must_be_a_phone_shaped_value(self):
        """Letters would break CRM Call Log.from/to, so they are refused up front."""
        for bad in ("SPNAV9001", "101_softphone", "1" * 21):
            with self.assertRaises(frappe.ValidationError):
                _make_mapping(self.user_a, bad)
        _make_mapping(self.user_a, "+98 912 000 0001", sip_username="whatever")

    def test_extension_cannot_belong_to_two_employees(self):
        _make_mapping(self.user_a, EXT_A)
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(self.user_b, EXT_A)

    def test_one_employee_cannot_have_two_defaults(self):
        _make_mapping(self.user_a, EXT_A, default_outgoing=1)
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(self.user_a, EXT_A2, default_outgoing=1)

    def test_shared_extension_may_be_shared_but_is_never_a_default(self):
        _make_mapping(self.user_a, EXT_SHARED, shared_extension=1)
        _make_mapping(self.user_b, EXT_SHARED, shared_extension=1)
        self.assertTrue(is_shared_extension(EXT_SHARED))
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(self.user_a, "990091", shared_extension=1, default_outgoing=1)

    def test_current_user_from_is_always_their_own_extension(self):
        _make_mapping(self.user_a, EXT_A)
        _make_mapping(self.user_b, EXT_B, default_outgoing=1)

        extension, reason, row = resolve_user_from(self.user_a)
        self.assertEqual((extension, reason), (EXT_A, REASON_OK))
        self.assertEqual(row["extension"], EXT_A)

        extension, reason, _row = resolve_user_from(self.user_b)
        self.assertEqual((extension, reason), (EXT_B, REASON_OK))
        self.assertNotEqual(extension, EXT_A)

    def test_user_without_a_mapping_resolves_to_nothing(self):
        self.assertEqual(resolve_user_from(self.user_b), (None, REASON_NONE, None))

    def test_several_mappings_need_an_explicit_default(self):
        _make_mapping(self.user_a, EXT_A)
        _make_mapping(self.user_a, EXT_A2)
        self.assertEqual(resolve_user_from(self.user_a)[1], REASON_MULTIPLE)

        rows = frappe.get_all(
            "Navatel User Mapping", filters={"user": self.user_a}, order_by="extension asc", pluck="name"
        )
        doc = frappe.get_doc("Navatel User Mapping", rows[0])
        doc.default_outgoing = 1
        doc.save()

        extension, reason, _row = resolve_user_from(self.user_a)
        self.assertEqual(reason, REASON_OK)
        self.assertEqual(extension, doc.extension)

    def test_extension_points_to_the_right_employee_only(self):
        _make_mapping(self.user_a, EXT_A)
        _make_mapping(self.user_b, EXT_B)
        self.assertEqual(user_for_extension(EXT_A), self.user_a)
        self.assertEqual(user_for_extension(EXT_B), self.user_b)
        self.assertIsNone(user_for_extension("SPNAV9999"))

    def test_shared_extension_routes_to_nobody(self):
        _make_mapping(self.user_a, EXT_SHARED, shared_extension=1)
        self.assertIsNone(user_for_extension(EXT_SHARED))

    # ------------------------------------------------------------ click to dial

    def test_crm_call_uses_the_callers_own_extension_and_shared_admin(self):
        _make_mapping(self.user_a, EXT_A)
        _make_mapping(self.user_b, EXT_B)
        bodies = []

        def fake_request(client, method, path, body=None, auth=False):
            bodies.append(body)
            return HttpResult(200, "{}", None)

        frappe.set_user(self.user_a)
        with patch.object(NavatelClient, "request", fake_request):
            result = crm_call(phone="09121112233")

        self.assertTrue(result["ok"])
        self.assertEqual(bodies, [{"from": EXT_A, "to": "989121112233", "admin": ADMIN_NUMBER}])
        self.assertNotIn(EXT_B, json.dumps(result))
        self.assertIn("در حال زنگ خوردن", result["message"])

    def test_a_user_without_a_mapping_cannot_dial(self):
        _make_mapping(self.user_b, EXT_B)
        frappe.set_user(self.user_a)  # A has no mapping
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            with self.assertRaises(frappe.ValidationError) as ctx:
                crm_call(phone="09121112233")
        self.assertIn("داخلی", _error_text(ctx.exception))

    def test_guest_cannot_dial(self):
        frappe.set_user("Guest")
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            self.assertRaises(frappe.PermissionError, crm_call, None, None, "09121112233")

    def test_double_click_is_refused(self):
        _make_mapping(self.user_a, EXT_A)
        calls = []

        def fake_request(client, method, path, body=None, auth=False):
            calls.append(body)
            return HttpResult(200, "{}", None)

        frappe.set_user(self.user_a)
        with patch.object(NavatelClient, "request", fake_request):
            crm_call(phone="09121112233")
            with self.assertRaises(frappe.ValidationError) as ctx:
                crm_call(phone="09121112233")

        self.assertEqual(len(calls), 1)
        self.assertIn("تکراری", _error_text(ctx.exception))

    def test_disabled_integration_blocks_dial(self):
        configure_settings(enabled=0, api_enabled=1, admin_phone=ADMIN_NUMBER, api_token=API_TOKEN)
        _make_mapping(self.user_a, EXT_A)
        frappe.set_user(self.user_a)
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            self.assertRaises(frappe.ValidationError, crm_call, None, None, "09121112233")

    def test_only_crm_reference_doctypes_can_be_dialled(self):
        _make_mapping(self.user_a, EXT_A)
        frappe.set_user(self.user_a)
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            self.assertRaises(frappe.ValidationError, crm_call, "User", frappe.session.user)

    def test_navatel_failure_is_reported_without_the_api_token(self):
        _make_mapping(self.user_a, EXT_A)
        frappe.set_user(self.user_a)
        body = json.dumps({"message": "invalid agent ownership", "token": "***"})
        with patch.object(NavatelClient, "request", lambda *a, **k: HttpResult(400, body, None)):
            with self.assertRaises(frappe.ValidationError) as ctx:
                crm_call(phone="09121112233")
        self.assertIn("invalid agent ownership", _error_text(ctx.exception))
        self.assertNotIn(API_TOKEN, _error_text(ctx.exception))
        logged = json.dumps(
            frappe.get_all("Navatel API Log", fields=["endpoint", "detail", "destination", "user"])
        )
        self.assertNotIn(API_TOKEN, logged)
        self.assertNotIn(API_TOKEN, json.dumps(body))

    # ---------------------------------------------------------------- webhook

    def test_valid_apikey_is_accepted(self):
        payload, status = handle_webhook_call(_webhook_body(callID="nav-mu-ok"), _auth_header())
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(
            frappe.db.get_value("Navatel Settings", "Navatel Settings", "webhook_status"), CONNECTED
        )

    def test_invalid_apikey_is_rejected_without_writing(self):
        payload, status = handle_webhook_call(_webhook_body(callID="nav-mu-bad"), _auth_header("wrong-key"))
        self.assertEqual(status, 401)
        self.assertFalse(payload["ok"])
        self.assertFalse(frappe.db.exists("CRM Call Log", {"id": "nav-mu-bad"}))
        self.assertFalse(frappe.db.exists("Navatel Webhook Event", {"provider_call_id": "nav-mu-bad"}))

    def test_missing_apikey_is_rejected(self):
        payload, status = handle_webhook_call(_webhook_body(callID="nav-mu-none"), {}.get)
        self.assertEqual(status, 401)
        self.assertFalse(payload["ok"])

    def test_authorization_header_mode_is_supported(self):
        configure_settings(
            enabled=1,
            api_enabled=1,
            webhook_enabled=1,
            webhook_api_key=WEBHOOK_KEY,
            webhook_auth_mode=AUTH_MODE_AUTHORIZATION_HEADER,
        )
        payload, status = handle_webhook_call(
            _webhook_body(callID="nav-mu-auth"), {"Authorization": f"Bearer {WEBHOOK_KEY}"}.get
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

    def test_disabled_webhook_refuses_even_a_valid_key(self):
        configure_settings(enabled=1, api_enabled=1, webhook_enabled=0, webhook_api_key=WEBHOOK_KEY)
        payload, status = handle_webhook_call(_webhook_body(callID="nav-mu-off"), _auth_header())
        self.assertEqual(status, 403)
        self.assertFalse(payload["ok"])

    def test_disabled_integration_refuses_the_webhook(self):
        configure_settings(enabled=0, api_enabled=1, webhook_enabled=1, webhook_api_key=WEBHOOK_KEY)
        payload, status = handle_webhook_call(_webhook_body(callID="nav-mu-off2"), _auth_header())
        self.assertEqual(status, 403)
        self.assertFalse(payload["ok"])

    def test_bad_json_is_a_client_error_not_a_crash(self):
        payload, status = handle_webhook_call(b"{not json", _auth_header())
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])

    def test_ringing_answer_hangup_share_one_call_log(self):
        call_id = "nav-mu-lifecycle"
        for event in (
            {"eventType": "ringing"},
            {"eventType": "answer"},
            {"eventType": "hangup", "state": "answered", "duration": 42, "endtime": "2026-10-05 10:05:00"},
        ):
            _payload, status = handle_webhook_call(_webhook_body(callID=call_id, **event), _auth_header())
            self.assertEqual(status, 200)

        names = frappe.get_all("CRM Call Log", filters={"id": call_id}, pluck="name")
        self.assertEqual(len(names), 1)
        log = frappe.get_doc("CRM Call Log", names[0])
        self.assertEqual(log.status, "Completed")
        self.assertEqual(log.duration, 42)
        self.assertEqual(getattr(log, "from"), "09120000000")
        self.assertEqual(log.to, "100")
        self.assertEqual(log.medium, "Navatel")
        self.assertEqual(log.telephony_medium, "Manual")
        self.assertEqual(frappe.db.count("Navatel Webhook Event", {"provider_call_id": call_id}), 3)

    def test_identical_webhook_is_idempotent(self):
        raw = _webhook_body(callID="nav-mu-dup")
        first, first_status = handle_webhook_call(raw, _auth_header())
        second, second_status = handle_webhook_call(raw, _auth_header())
        self.assertEqual((first_status, second_status), (200, 200))
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["event"], second["event"])
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-dup"}), 1)
        self.assertEqual(frappe.db.count("Navatel Webhook Event", {"provider_call_id": "nav-mu-dup"}), 1)

    def test_missed_call_is_recorded(self):
        _payload, status = handle_webhook_call(
            _webhook_body(callID="nav-mu-missed", eventType="hangup", state="missed"), _auth_header()
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            frappe.db.get_value("CRM Call Log", {"id": "nav-mu-missed"}, "status"), "No Answer"
        )

    def test_out_of_order_events_do_not_downgrade_the_status(self):
        handle_webhook_call(
            _webhook_body(callID="nav-mu-order", eventType="hangup", state="answered", duration=5),
            _auth_header(),
        )
        handle_webhook_call(_webhook_body(callID="nav-mu-order", eventType="ringing"), _auth_header())
        self.assertEqual(
            frappe.db.get_value("CRM Call Log", {"id": "nav-mu-order"}, "status"), "Completed"
        )

    def test_unknown_payload_fields_are_kept_for_audit(self):
        _payload, status = handle_webhook_call(
            _webhook_body(
                callID="nav-mu-raw",
                unknownField="keep-me",
                queueID="Q-1",
                queueName="صف فروش",
                buildSeconds=7,
            ),
            _auth_header(),
        )
        self.assertEqual(status, 200)
        event = self._webhook_event("nav-mu-raw")
        self.assertIn("keep-me", event.raw_payload)
        self.assertIn("صف فروش", event.raw_payload)
        self.assertIn("buildSeconds", event.raw_payload)
        self.assertNotIn(WEBHOOK_KEY, event.raw_payload)
        self.assertNotIn(API_TOKEN, event.raw_payload)

    # ------------------------------------------------- incoming-call routing

    def _ring(self, call_id: str, source: str, destination: str, **extra):
        payload, status = handle_webhook_call(
            _webhook_body(callID=call_id, source=source, destination=destination, **extra), _auth_header()
        )
        self.assertEqual(status, 200, payload)
        return payload

    def test_incoming_call_notifies_only_the_mapped_employee(self):
        _make_mapping(self.user_a, EXT_A)
        _make_mapping(self.user_b, EXT_B)

        self._ring("nav-mu-in-a", "09120000001", EXT_A)

        events = self._navatel_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kwargs["user"], self.user_a)
        self.assertEqual(events[0].kwargs["message"]["to_number"], EXT_A)
        self.assertEqual(
            frappe.db.get_value("CRM Call Log", {"id": "nav-mu-in-a"}, "receiver"), self.user_a
        )

    def test_incoming_call_to_another_extension_notifies_that_employee(self):
        _make_mapping(self.user_a, EXT_A)
        _make_mapping(self.user_b, EXT_B)

        self._ring("nav-mu-in-b", "09120000002", EXT_B)

        events = self._navatel_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kwargs["user"], self.user_b)

    def test_incoming_shared_extension_notifies_nobody_but_keeps_the_call(self):
        _make_mapping(self.user_a, EXT_SHARED, shared_extension=1)
        self._ring("nav-mu-in-q", "09120000003", EXT_SHARED)
        self.assertEqual(len(self._navatel_events()), 0)
        self.assertTrue(frappe.db.exists("CRM Call Log", {"id": "nav-mu-in-q"}))

    def test_incoming_unmapped_extension_notifies_nobody_but_keeps_the_call(self):
        self._ring("nav-mu-in-x", "09120000004", "77000")
        self.assertEqual(len(self._navatel_events()), 0)
        self.assertTrue(frappe.db.exists("CRM Call Log", {"id": "nav-mu-in-x"}))

    def test_non_phone_destination_still_creates_a_call_log(self):
        """A provider value CRM cannot store as a phone must not lose the call."""
        self._ring("nav-mu-odd", "09120000009", "EXT-9001-WOAH")
        log = self._call_log("nav-mu-odd")
        self.assertEqual(log.to, "9001")
        raw = self._webhook_event("nav-mu-odd")
        self.assertIn("EXT-9001-WOAH", raw.raw_payload)

    def test_unknown_caller_is_kept_and_named_anonymously(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring("nav-mu-anon", "09129998877", EXT_A)
        message = self._navatel_events()[0].kwargs["message"]
        self.assertEqual(message["caller_name"], "شماره ناشناس")
        self.assertIsNone(message["reference_doctype"])
        self.assertEqual(
            frappe.db.get_value("CRM Call Log", {"id": "nav-mu-anon"}, "from"), "09129998877"
        )

    def test_known_contact_is_matched_for_an_incoming_call(self):
        _make_mapping(self.user_a, EXT_A)
        contact = frappe.get_doc(
            {
                "doctype": "Contact",
                "first_name": "Navatel Caller",
                "phone_nos": [{"phone": CONTACT_NUMBER, "is_primary_phone": 1}],
            }
        ).insert(ignore_permissions=True)

        self._ring("nav-mu-contact", "09121234501", EXT_A)

        message = self._navatel_events()[0].kwargs["message"]
        self.assertEqual(message["reference_doctype"], "Contact")
        self.assertEqual(message["reference_docname"], contact.name)
        self.assertEqual(message["caller_name"], "Navatel Caller")
        log = self._call_log("nav-mu-contact")
        self.assertIn(("Contact", contact.name), [(row.link_doctype, row.link_name) for row in log.links])
        # Contact is not a CRM notification route: the notification is anchored to the
        # CRM Call Log, never to the Contact, so the panel link is never invented.
        self.assertEqual(frappe.db.count("CRM Notification", {"reference_name": contact.name}), 0)
        self.assertEqual(
            frappe.db.count(
                "CRM Notification", {"reference_name": log.name, "to_user": self.user_a}
            ),
            1,
        )

    def test_known_lead_is_matched_and_notified(self):
        _make_mapping(self.user_a, EXT_A)
        lead = frappe.get_doc(
            {
                "doctype": "CRM Lead",
                "naming_series": "CRM-LEAD-.YYYY.-",
                "first_name": "Navatel Lead",
                "mobile_no": LEAD_NUMBER,
            }
        ).insert(ignore_permissions=True)

        self._ring("nav-mu-lead", "09121234502", EXT_A)

        message = self._navatel_events()[0].kwargs["message"]
        self.assertEqual(message["reference_doctype"], "CRM Lead")
        log = self._call_log("nav-mu-lead")
        # The call links the Lead through the Dynamic Link table only (same as CRM's
        # native Twilio/Exotel integrations), so the timeline shows exactly one
        # activity instead of two.
        self.assertIn(("CRM Lead", lead.name), [(row.link_doctype, row.link_name) for row in log.links])
        self.assertFalse(log.reference_docname)
        notifications = frappe.get_all(
            "CRM Notification", filters={"reference_name": lead.name}, fields=["to_user", "type", "read"]
        )
        self.assertEqual(len(notifications), 1)
        self.assertEqual(notifications[0].to_user, self.user_a)
        self.assertEqual(notifications[0].type, "Assignment")
        self.assertFalse(notifications[0].read)

    def test_notifications_can_be_switched_off(self):
        _make_mapping(self.user_a, EXT_A)
        configure_settings(
            enabled=1,
            api_enabled=1,
            webhook_enabled=1,
            webhook_api_key=WEBHOOK_KEY,
            notify_incoming_calls=0,
        )
        self._ring("nav-mu-quiet", "09120000005", EXT_A)
        self.assertEqual(len(self._navatel_events()), 0)
        self.assertTrue(frappe.db.exists("CRM Call Log", {"id": "nav-mu-quiet"}))

    def test_incoming_call_creates_one_crm_notification_anchored_to_the_call_log(self):
        """The CRM panel reacts on every page, so every routed call creates one row."""
        _make_mapping(self.user_a, EXT_A)

        self._ring("nav-mu-panel", "09120000030", EXT_A)

        log = self._call_log("nav-mu-panel")
        rows = frappe.get_all(
            "CRM Notification",
            filters={"to_user": self.user_a, "reference_name": log.name},
            fields=[
                "reference_doctype",
                "reference_name",
                "notification_type_doctype",
                "notification_type_doc",
                "read",
            ],
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].reference_doctype, "CRM Call Log")
        self.assertEqual(rows[0].notification_type_doctype, "CRM Call Log")
        self.assertEqual(rows[0].notification_type_doc, log.name)
        self.assertFalse(rows[0].read)
        # User B never receives this call's notification.
        self.assertEqual(
            frappe.db.count(
                "CRM Notification", {"reference_name": log.name, "to_user": self.user_b}
            ),
            0,
        )

    def test_duplicate_ringing_creates_no_second_crm_notification(self):
        _make_mapping(self.user_a, EXT_A)
        raw = _webhook_body(callID="nav-mu-dup-notif", source="09120000031", destination=EXT_A)

        handle_webhook_call(raw, _auth_header())
        handle_webhook_call(raw, _auth_header())

        log = self._call_log("nav-mu-dup-notif")
        self.assertEqual(
            frappe.db.count("CRM Notification", {"to_user": self.user_a, "reference_name": log.name}),
            1,
        )

    def test_call_that_resolves_to_nobody_creates_no_crm_notification(self):
        self._ring("nav-mu-nonotif", "09120000032", "88999")
        log = self._call_log("nav-mu-nonotif")
        self.assertEqual(frappe.db.count("CRM Notification", {"reference_name": log.name}), 0)

    def test_answered_event_updates_the_popup_instead_of_opening_a_new_one(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring("nav-mu-ans", "09120000006", EXT_A)
        self._ring("nav-mu-ans", "09120000006", EXT_A, eventType="answer")

        # Exactly one popup, and the answer is delivered as an in-place update.
        self.assertEqual(len(self._navatel_events()), 1)
        updates = self._navatel_updates()
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].kwargs["user"], self.user_a)
        self.assertEqual(updates[0].kwargs["message"]["event_type"], "answer")
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-ans"}), 1)

    def test_hangup_updates_the_popup_and_never_opens_a_new_one(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring("nav-mu-end", "09120000010", EXT_A)
        self._ring(
            "nav-mu-end", "09120000010", EXT_A, eventType="hangup", state="answered", duration=12
        )
        self.assertEqual(len(self._navatel_events()), 1)
        self.assertEqual(len(self._navatel_updates()), 1)
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-end"}), 1)

    def test_real_navatel_calltype_payload_creates_the_log_and_notifies(self):
        """Navatel sends ``callType`` ("in"/"out"), not ``direction``."""
        _make_mapping(self.user_a, EXT_A)
        payload, status = handle_webhook_call(
            _webhook_body(
                callID="nav-mu-calltype",
                callType="in",
                direction=None,
                source="989121234567",
                destination=EXT_A,
            ),
            _auth_header(),
        )
        self.assertEqual(status, 200, payload)
        log = self._call_log("nav-mu-calltype")
        self.assertEqual(log.type, "Incoming")
        self.assertEqual(log.status, "Ringing")
        self.assertEqual(log.receiver, self.user_a)
        self.assertEqual(len(self._navatel_events()), 1)

    def test_outbound_calltype_payload_creates_the_log_without_notification(self):
        _make_mapping(self.user_b, EXT_B)
        handle_webhook_call(
            _webhook_body(
                callID="nav-mu-calltype-out",
                callType="out",
                direction=None,
                source=EXT_B,
                destination="09121234599",
            ),
            _auth_header(),
        )
        log = self._call_log("nav-mu-calltype-out")
        self.assertEqual(log.type, "Outgoing")
        self.assertEqual(log.caller, self.user_b)
        self.assertEqual(len(self._navatel_events()), 0)

    def test_a_duplicate_ringing_does_not_open_a_second_popup(self):
        _make_mapping(self.user_a, EXT_A)
        raw = _webhook_body(callID="nav-mu-dup-pop", source="09120000011", destination=EXT_A)
        handle_webhook_call(raw, _auth_header())
        handle_webhook_call(raw, _auth_header())
        self.assertEqual(len(self._navatel_events()), 1)
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-dup-pop"}), 1)

    def test_ambiguous_extension_routes_nobody(self):
        _make_mapping(self.user_a, EXT_A)
        # Bypass the duplicate-owner guard by inserting the second row directly, so
        # the routing layer must decide on its own not to guess.
        frappe.get_doc(
            {
                "doctype": "Navatel User Mapping",
                "user": self.user_b,
                "extension": "990777",
                "enabled": 1,
            }
        ).insert(ignore_permissions=True)
        frappe.db.set_value(
            "Navatel User Mapping", {"user": self.user_b}, "extension", EXT_A, update_modified=False
        )

        self._ring("nav-mu-amb", "09120000012", EXT_A)
        self.assertEqual(len(self._navatel_events()), 0)
        self.assertTrue(frappe.db.exists("CRM Call Log", {"id": "nav-mu-amb"}))

    def test_webhook_event_records_the_full_audit_trail(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring(
            "nav-mu-audit",
            "989121234567",
            EXT_A,
            callType="in",
            direction=None,
            linkedId="link-xyz",
            buildSeconds=7,
        )
        event = self._webhook_event("nav-mu-audit")
        self.assertEqual(event.endpoint, "call")
        self.assertEqual(event.direction, "Incoming")
        self.assertEqual(event.resolved_user, self.user_a)
        self.assertEqual(event.resolved_extension, EXT_A)
        self.assertEqual(event.linked_id, "link-xyz")
        self.assertEqual(event.build_seconds, 7)
        self.assertEqual(event.normalized_source, "+989121234567")

    def test_endcall_endpoint_is_authenticated_and_captured(self):
        _make_mapping(self.user_a, EXT_A)
        body = json.dumps(
            {
                "callID": "nav-mu-endcall",
                "linkedId": "link-endcall",
                "source": "989121234567",
                "destination": EXT_A,
                "callType": "in",
                "eventType": "hangup",
                "state": "answered",
            }
        ).encode()
        payload, status = handle_webhook_call(body, _auth_header(), "endcall")
        self.assertEqual(status, 200, payload)
        event = self._webhook_event("nav-mu-endcall")
        self.assertEqual(event.endpoint, "endcall")
        self.assertEqual(frappe.db.get_value("CRM Call Log", {"id": "nav-mu-endcall"}, "status"), "Completed")

    def test_endcall_without_a_key_is_rejected(self):
        payload, status = handle_webhook_call(b'{"callID": "nav-mu-endcall-bad"}', {}.get, "endcall")
        self.assertEqual(status, 401)
        self.assertFalse(payload["ok"])

    def test_endcall_unknown_fields_are_captured_but_nothing_is_fabricated(self):
        payload, status = handle_webhook_call(
            b'{"unknown": "value", "someId": "abc"}', _auth_header(), "endcall"
        )
        self.assertEqual(status, 200, payload)
        # No provider call id and no type: stored for audit only, no CRM Call Log invented.
        self.assertIsNone(payload["crm_call_log"])
        self.assertFalse(payload["duplicate"])
        captured = frappe.get_all(
            "Navatel Webhook Event",
            filters={"endpoint": "endcall"},
            fields=["raw_payload"],
            order_by="creation desc",
            limit=1,
        )
        self.assertTrue(captured)
        self.assertIn("someId", captured[0].raw_payload)
        self.assertNotIn(WEBHOOK_KEY, captured[0].raw_payload)

    # ------------------------------------------------------------ answer endpoint

    def _answer(self, call_id: str, source: str | None = None, destination: str | None = None, **extra):
        body = {"callID": call_id, "eventType": "answer"}
        if source is not None:
            body["source"] = source
        if destination is not None:
            body["destination"] = destination
        body.update(extra)
        payload, status = handle_webhook_call(json.dumps(body).encode(), _auth_header(), "answer")
        self.assertEqual(status, 200, payload)
        return payload

    def test_answer_missing_key_is_rejected_without_writing(self):
        payload, status = handle_webhook_call(
            _webhook_body(callID="nav-mu-ans-none", eventType="answer"), {}.get, "answer"
        )
        self.assertEqual(status, 401)
        self.assertFalse(payload["ok"])
        self.assertFalse(frappe.db.exists("Navatel Webhook Event", {"provider_call_id": "nav-mu-ans-none"}))

    def test_answer_wrong_key_is_rejected_without_writing(self):
        payload, status = handle_webhook_call(
            _webhook_body(callID="nav-mu-ans-bad", eventType="answer"),
            _auth_header("wrong-key"),
            "answer",
        )
        self.assertEqual(status, 401)
        self.assertFalse(payload["ok"])
        self.assertFalse(frappe.db.exists("Navatel Webhook Event", {"provider_call_id": "nav-mu-ans-bad"}))

    def test_answer_valid_key_is_accepted(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring("nav-mu-ans-ok", "09120000021", EXT_A)
        payload = self._answer("nav-mu-ans-ok", "09120000021", EXT_A)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["duplicate"])
        self.assertEqual(
            frappe.db.get_value(
                "Navatel Webhook Event", {"provider_call_id": "nav-mu-ans-ok", "endpoint": "answer"}, "name"
            )
            is not None,
            True,
        )

    def test_answer_updates_the_same_call_log_and_never_adds_one(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring("nav-mu-ans-upd", "09120000022", EXT_A)
        self._answer("nav-mu-ans-upd", "09120000022", EXT_A)

        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-ans-upd"}), 1)
        log = self._call_log("nav-mu-ans-upd")
        self.assertEqual(log.status, "In Progress")
        self.assertEqual(getattr(log, "from"), "09120000022")
        self.assertEqual(log.receiver, self.user_a)
        # The ringing opened the popup once; the answer only updates it.
        self.assertEqual(len(self._navatel_events()), 1)
        updates = self._navatel_updates()
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].kwargs["user"], self.user_a)
        self.assertEqual(updates[0].kwargs["message"]["event_type"], "answer")

    def test_answer_is_idempotent(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring("nav-mu-ans-dup", "09120000023", EXT_A)
        raw = _webhook_body(
            callID="nav-mu-ans-dup", source="09120000023", destination=EXT_A, eventType="answer"
        )
        first, first_status = handle_webhook_call(raw, _auth_header(), "answer")
        second, second_status = handle_webhook_call(raw, _auth_header(), "answer")
        self.assertEqual((first_status, second_status), (200, 200))
        self.assertFalse(first["duplicate"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-ans-dup"}), 1)
        self.assertEqual(len(self._navatel_updates()), 1)

    def test_answer_without_callid_uses_the_stored_linkedid(self):
        _make_mapping(self.user_a, EXT_A)
        # The ringing event carries both ids, as real production payloads do.
        self._ring("nav-mu-ans-link", "09120000024", EXT_A, linkedId="link-ans-1")
        # The answer callback identifies the call only by linkedId.
        body = json.dumps({"linkedId": "link-ans-1", "callType": "in", "eventType": "answer"}).encode()
        payload, status = handle_webhook_call(body, _auth_header(), "answer")
        self.assertEqual(status, 200, payload)
        self.assertEqual(
            payload["crm_call_log"],
            frappe.db.get_value("CRM Call Log", {"id": "nav-mu-ans-link"}, "name"),
        )
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-ans-link"}), 1)
        log = self._call_log("nav-mu-ans-link")
        self.assertEqual(log.status, "In Progress")
        self.assertEqual(getattr(log, "from"), "09120000024")

    def test_answer_without_direction_inherits_the_stored_direction(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring("nav-mu-ans-nodir", "09120000025", EXT_A)
        payload = self._answer("nav-mu-ans-nodir")
        self.assertTrue(payload["crm_call_log"])
        # The stored Incoming direction and receiver let the update reach the popup.
        updates = self._navatel_updates()
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].kwargs["user"], self.user_a)
        self.assertEqual(updates[0].kwargs["message"]["from_number"], "09120000025")
        self.assertEqual(
            frappe.db.get_value("CRM Call Log", {"id": "nav-mu-ans-nodir"}, "status"), "In Progress"
        )

    def test_answer_for_an_unknown_call_creates_no_call_log(self):
        _make_mapping(self.user_a, EXT_A)
        payload = self._answer("nav-mu-ans-ghost")
        self.assertIsNone(payload["crm_call_log"])
        self.assertFalse(frappe.db.exists("CRM Call Log", {"id": "nav-mu-ans-ghost"}))

    def test_answer_notifies_only_its_own_employee(self):
        _make_mapping(self.user_a, EXT_A)
        _make_mapping(self.user_b, EXT_B)
        self._ring("nav-mu-ans-b", "09120000026", EXT_B)
        self._answer("nav-mu-ans-b", "09120000026", EXT_B)
        updates = self._navatel_updates()
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0].kwargs["user"], self.user_b)
        self.assertNotEqual(updates[0].kwargs["user"], self.user_a)

    def test_call_answer_endcall_share_one_call_log(self):
        _make_mapping(self.user_a, EXT_A)
        self._ring("nav-mu-full", "09120000028", EXT_A)
        self._answer("nav-mu-full", "09120000028", EXT_A)
        body = json.dumps(
            {
                "callID": "nav-mu-full",
                "source": "09120000028",
                "destination": EXT_A,
                "callType": "in",
                "eventType": "hangup",
                "state": "answered",
                "duration": 33,
            }
        ).encode()
        payload, status = handle_webhook_call(body, _auth_header(), "endcall")
        self.assertEqual(status, 200, payload)
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-full"}), 1)
        log = self._call_log("nav-mu-full")
        self.assertEqual(log.status, "Completed")
        self.assertEqual(log.duration, 33)
        # One popup, then answer + hangup updates only.
        self.assertEqual(len(self._navatel_events()), 1)
        self.assertEqual(len(self._navatel_updates()), 2)

    def test_router_serves_the_answer_path(self):
        from smartprocess_navatel.integrations.navatel.router import _ShortCircuit, before_request

        body = json.dumps({"callID": "nav-mu-router-ans", "callType": "in", "eventType": "answer"}).encode()
        request = _FakeRequest("/api/navatel/Voip/Answer/", body=body, headers={"ApiKey": WEBHOOK_KEY})
        with patch.object(frappe.local, "request", request, create=True), patch("frappe.db.commit"):
            with self.assertRaises(_ShortCircuit) as ctx:
                before_request()
        response = ctx.exception.get_response()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(json.loads(response.get_data(as_text=True))["ok"])

    def test_answer_path_is_exact(self):
        self.assertTrue(is_public_webhook_path("/api/navatel/Voip/Answer/"))
        self.assertTrue(is_public_webhook_path("/api/navatel/Voip/Answer"))
        self.assertFalse(is_public_webhook_path("/api/navatel/Voip/Answer/extra"))

    def test_lan_and_domain_headers_do_not_change_webhook_routing(self):
        """The callback is public only on the domain; a LAN Host header is irrelevant."""
        _make_mapping(self.user_a, EXT_A)
        lan_headers = {
            "ApiKey": WEBHOOK_KEY,
            "Host": "192.0.2.10:8080",
            "X-Forwarded-Host": "192.0.2.10:8080",
            "X-Forwarded-Proto": "http",
        }
        payload, status = handle_webhook_call(
            _webhook_body(callID="nav-mu-lan", source="09120000027", destination=EXT_A), lan_headers.get
        )
        self.assertEqual((status, payload["ok"]), (200, True))
        events = self._navatel_events()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kwargs["user"], self.user_a)

    def test_deadlock_retry_only_retries_transient_errors(self):
        from smartprocess_navatel.integrations.navatel import webhook as webhook_module

        attempts = {"n": 0}

        def flaky(*_args):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise frappe.QueryDeadlockError("1213 deadlock")
            return {"ok": True}

        with patch.object(webhook_module, "_apply_body", flaky), patch.object(frappe.db, "rollback"):
            self.assertEqual(webhook_module.apply_webhook_body(b"{}"), {"ok": True})
        self.assertEqual(attempts["n"], 2)

    def test_deadlock_retry_does_not_swallow_other_errors(self):
        from smartprocess_navatel.integrations.navatel import webhook as webhook_module

        def boom(*_args):
            raise frappe.ValidationError("not transient")

        with patch.object(webhook_module, "_apply_body", boom):
            with self.assertRaises(frappe.ValidationError):
                webhook_module.apply_webhook_body(b"{}")

    def test_a_retried_webhook_does_not_create_a_second_call_log(self):
        from smartprocess_navatel.integrations.navatel import webhook as webhook_module

        _make_mapping(self.user_a, EXT_A)
        raw = _webhook_body(callID="nav-mu-retry", source="09120000013", destination=EXT_A)

        calls = {"n": 0}
        real = webhook_module._apply_body

        def once_deadlocked(body, endpoint):
            calls["n"] += 1
            if calls["n"] == 1:
                raise frappe.QueryDeadlockError("1213 deadlock")
            return real(body, endpoint)

        with patch.object(webhook_module, "_apply_body", once_deadlocked), patch.object(frappe.db, "rollback"):
            payload, status = handle_webhook_call(raw, _auth_header())

        self.assertEqual(status, 200, payload)
        self.assertFalse(payload["duplicate"])
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "nav-mu-retry"}), 1)
        self.assertEqual(len(self._navatel_events()), 1)

    def test_router_serves_the_endcall_path(self):
        from smartprocess_navatel.integrations.navatel.router import _ShortCircuit, before_request

        body = json.dumps({"callID": "nav-mu-router-end", "callType": "in", "eventType": "ringing"}).encode()
        request = _FakeRequest(
            "/api/navatel/Voip/EndCall/",
            body=body,
            headers={"ApiKey": WEBHOOK_KEY},
        )
        with patch.object(frappe.local, "request", request, create=True), patch("frappe.db.commit"):
            with self.assertRaises(_ShortCircuit) as ctx:
                before_request()

        response = ctx.exception.get_response()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(json.loads(response.get_data(as_text=True))["ok"])

    def test_router_rejects_an_oversized_body_before_reading_it(self):
        from smartprocess_navatel.integrations.navatel.router import _ShortCircuit, before_request

        request = _FakeRequest("/api/navatel/Voip/Call/", headers={"ApiKey": WEBHOOK_KEY})
        request.content_length = 5_000_000
        with patch.object(frappe.local, "request", request, create=True), patch("frappe.db.commit"):
            with self.assertRaises(_ShortCircuit) as ctx:
                before_request()
        self.assertEqual(ctx.exception.get_response().status_code, 413)

    def test_webhook_path_covers_both_endpoints(self):
        self.assertTrue(is_public_webhook_path("/api/navatel/Voip/EndCall/"))
        self.assertTrue(is_public_webhook_path("/api/navatel/Voip/EndCall"))
        self.assertFalse(is_public_webhook_path("/api/navatel/Voip/EndCall/extra"))

    def test_crm_form_script_template_is_update_safe(self):
        from smartprocess_navatel.integrations.navatel.form_scripts import PREFIX, TARGETS, _template

        template = _template()
        for marker in ("navatel_incoming_call", "navatel_call_update"):
            self.assertIn(marker, template)
        # Caller values must never be rendered as HTML.
        for unsafe in ("innerHTML", "v-html", "document.write"):
            self.assertNotIn(unsafe, template)
        self.assertIn("textContent", template)

        # Every already-synced form script must carry the same safe behaviour.
        checked = 0
        for doctype in TARGETS:
            name = PREFIX + doctype
            if not frappe.db.exists("CRM Form Script", name):
                continue
            script = frappe.db.get_value("CRM Form Script", name, "script") or ""
            self.assertIn("navatel_call_update", script)
            self.assertNotIn("innerHTML", script)
            checked += 1
        self.assertGreaterEqual(checked, 1)

    def test_form_script_binds_the_global_socket_listener_once(self):
        """A reopened form must not stack a second listener on the same socket."""
        from smartprocess_navatel.integrations.navatel.form_scripts import _template

        template = _template()
        self.assertIn("window.__navatelIncomingBound", template)
        guard = template.index("window.__navatelIncomingBound = true")
        first = template.index('socket.on("navatel_incoming_call"')
        second = template.index('socket.on("navatel_call_update"')
        # The guard is set before either listener is registered.
        self.assertLess(guard, first)
        self.assertLess(guard, second)
        # Exactly one registration of each listener in the shipped template.
        self.assertEqual(template.count('socket.on("navatel_incoming_call"'), 1)
        self.assertEqual(template.count('socket.on("navatel_call_update"'), 1)

    def test_outgoing_call_is_not_notified(self):
        _make_mapping(self.user_a, EXT_A)
        handle_webhook_call(
            _webhook_body(
                callID="nav-mu-out", direction="outgoing", source=EXT_A, destination="09121234501"
            ),
            _auth_header(),
        )
        self.assertEqual(len(self._navatel_events()), 0)

    def test_outgoing_call_links_the_customer_and_the_employee(self):
        _make_mapping(self.user_a, EXT_A)
        contact = frappe.get_doc(
            {
                "doctype": "Contact",
                "first_name": "Navatel Outgoing",
                "phone_nos": [{"phone": OUTGOING_NUMBER, "is_primary_phone": 1}],
            }
        ).insert(ignore_permissions=True)

        payload, status = handle_webhook_call(
            _webhook_body(
                callID="nav-mu-out2",
                direction="outgoing",
                source=EXT_A,
                destination="09121234503",
                eventType="hangup",
                state="answered",
                duration=31,
            ),
            _auth_header(),
        )
        self.assertEqual(status, 200, payload)

        log = self._call_log("nav-mu-out2")
        self.assertEqual(log.caller, self.user_a)
        self.assertEqual(log.duration, 31)
        self.assertIn(("Contact", contact.name), [(row.link_doctype, row.link_name) for row in log.links])

    def test_notify_helper_ignores_non_incoming_events(self):
        _make_mapping(self.user_a, EXT_A)
        event = CallEvent(
            provider_call_id="nav-mu-helper",
            source="09120000007",
            destination=EXT_A,
            direction="outgoing",
            event_type="ringing",
        )
        self.assertIsNone(notify_incoming_call(event, None, {}))
        self.assertEqual(len(self._navatel_events()), 0)

    # -------------------------------------------------------------- recording

    def test_recording_paths_must_be_relative_and_trusted(self):
        for bad in (
            "/etc/passwd",
            "rec/../../etc/passwd",
            "http://evil.test/rec.wav",
            "https://evil.test/rec.wav",
            "\\\\server\\share\\rec.wav",
            "rec/a.wav?x=1",
            "",
        ):
            with self.assertRaises(RecordingPathRejected):
                assert_safe_recording_path(bad)

        self.assertEqual(assert_safe_recording_path("rec/2026/a.wav"), "rec/2026/a.wav")
        with self.assertRaises(RecordingPathRejected):
            assert_trusted_recording_path("rec/2026/a.wav", set())

    def test_webhook_never_downloads_a_recording(self):
        files = frappe.db.count("File")
        _payload, status = handle_webhook_call(
            _webhook_body(callID="nav-mu-rec", eventType="hangup", state="answered", rec_file="rec/a.wav"),
            _auth_header(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(frappe.db.count("File"), files)

    # -------------------------------------------------------- user permissions

    def test_a_normal_user_cannot_read_the_shared_settings(self):
        frappe.set_user(self.user_a)
        self.assertFalse(frappe.has_permission("Navatel Settings", "read"))
        self.assertFalse(frappe.has_permission("Navatel User Mapping", "write"))

    def test_self_service_only_touches_the_current_user(self):
        frappe.set_user(self.user_a)
        with patch("frappe.db.commit"):
            mine = save_my_phone(extension="990500", sip_username="a-sip", sip_enabled=1)

        self.assertEqual(mine["extension"], "990500")
        self.assertEqual(mine["resolution"], REASON_OK)
        self.assertEqual(mine["resolution_label"], "داخلی شما آماده است")
        self.assertNotIn(API_TOKEN, json.dumps(mine))
        self.assertNotIn(WEBHOOK_KEY, json.dumps(mine))
        self.assertFalse(frappe.db.exists("Navatel User Mapping", {"user": self.user_b}))

        frappe.set_user(self.user_b)
        with patch("frappe.db.commit"):
            save_my_phone(extension="990501")
        theirs = get_my_phone()
        self.assertEqual(theirs["extension"], "990501")
        self.assertNotIn("990500", json.dumps(theirs))

    def test_self_service_disable_only_disables_own_rows(self):
        _make_mapping(self.user_a, EXT_A, default_outgoing=1)
        _make_mapping(self.user_b, EXT_B, default_outgoing=1)

        frappe.set_user(self.user_a)
        with patch("frappe.db.commit"):
            disable_my_phone()

        self.assertFalse(frappe.db.get_value("Navatel User Mapping", {"user": self.user_a}, "enabled"))
        self.assertTrue(frappe.db.get_value("Navatel User Mapping", {"user": self.user_b}, "enabled"))
        self.assertEqual(resolve_user_from(self.user_b)[0], EXT_B)

    def test_self_service_is_not_available_to_guests(self):
        frappe.set_user("Guest")
        self.assertRaises(frappe.PermissionError, get_my_phone)

    def test_self_service_rejects_a_broken_extension(self):
        frappe.set_user(self.user_a)
        with patch("frappe.db.commit"):
            for bad in ("", "  ", "http://x/dial", "SPNAV9500"):
                with self.assertRaises(frappe.ValidationError):
                    save_my_phone(extension=bad)

    # ----------------------------------------------------------------- router

    def test_router_serves_the_exact_webhook_path(self):
        from smartprocess_navatel.integrations.navatel.router import _ShortCircuit, before_request

        request = _FakeRequest(
            "/api/navatel/Voip/Call/",
            body=_webhook_body(callID="nav-mu-router"),
            headers={"ApiKey": WEBHOOK_KEY},
        )
        with patch.object(frappe.local, "request", request, create=True), patch("frappe.db.commit"):
            with self.assertRaises(_ShortCircuit) as ctx:
                before_request()

        response = ctx.exception.get_response()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(json.loads(response.get_data(as_text=True))["ok"])

    def test_router_rejects_a_bad_key_over_http(self):
        from smartprocess_navatel.integrations.navatel.router import _ShortCircuit, before_request

        request = _FakeRequest(
            "/api/navatel/Voip/Call",
            body=_webhook_body(callID="nav-mu-router-bad"),
            headers={"ApiKey": "nope"},
        )
        with patch.object(frappe.local, "request", request, create=True), patch("frappe.db.commit"):
            with self.assertRaises(_ShortCircuit) as ctx:
                before_request()

        response = ctx.exception.get_response()
        self.assertEqual(response.status_code, 401)
        self.assertFalse(frappe.db.exists("CRM Call Log", {"id": "nav-mu-router-bad"}))

    def test_router_answers_get_with_405(self):
        from smartprocess_navatel.integrations.navatel.router import _ShortCircuit, before_request

        request = _FakeRequest("/api/navatel/Voip/Call/", method="GET")
        with patch.object(frappe.local, "request", request, create=True), patch("frappe.db.commit"):
            with self.assertRaises(_ShortCircuit) as ctx:
                before_request()
        self.assertEqual(ctx.exception.get_response().status_code, 405)

    def test_router_leaves_every_other_path_alone(self):
        from smartprocess_navatel.integrations.navatel.router import before_request

        request = _FakeRequest("/api/method/frappe.client.get_list")
        with patch.object(frappe.local, "request", request, create=True):
            self.assertIsNone(before_request())
        with patch.object(frappe.local, "request", _FakeRequest("/app/crm"), create=True):
            self.assertIsNone(before_request())
