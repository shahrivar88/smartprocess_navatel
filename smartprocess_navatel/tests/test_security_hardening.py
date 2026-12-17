"""Adversarial checks for the 1.1.1 security gate.

Hermetic: the HTTP client is blocked and no real call is placed.
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.integrations.navatel.api import click_to_dial, crm_call
from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient
from smartprocess_navatel.integrations.navatel.permissions import may_read_call_log
from smartprocess_navatel.integrations.navatel.selfservice import save_my_phone
from smartprocess_navatel.integrations.navatel.webhook import handle_webhook_call
from smartprocess_navatel.tests.helpers import configure_settings
from smartprocess_navatel.tests.test_crm_multiuser import (
    API_TOKEN,
    EXT_A,
    EXT_B,
    USER_A,
    USER_B,
    WEBHOOK_KEY,
    _auth_header,
    _make_mapping,
    _make_user,
    _webhook_body,
)


class TestSecurityHardening(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        configure_settings(
            enabled=1,
            api_enabled=1,
            api_token=API_TOKEN,
            admin_phone="100",
            operator_from="200",
            webhook_enabled=1,
            webhook_api_key=WEBHOOK_KEY,
        )
        self.network = patch(
            "smartprocess_navatel.integrations.navatel.client.urlopen_no_redirect",
            side_effect=AssertionError("network is blocked in tests"),
        )
        self.network.start()
        self.addCleanup(self.network.stop)
        self.user_a = _make_user(USER_A, "Sec A", roles=("Sales User",))
        self.user_b = _make_user(USER_B, "Sec B", roles=("Sales User",))

    def tearDown(self):
        frappe.set_user("Administrator")
        frappe.db.delete("Navatel User Mapping", {"user": ("in", (USER_A, USER_B))})
        super().tearDown()

    def test_guest_cannot_place_or_preview_a_call(self):
        frappe.set_user("Guest")
        self.assertRaises(frappe.PermissionError, click_to_dial, "09121111111", 0)
        self.assertRaises(frappe.PermissionError, crm_call, None, None, "09121111111")
        self.assertRaises(frappe.PermissionError, save_my_phone, "990001")

    def test_empty_or_wrong_webhook_key_is_unauthorized(self):
        for headers in ({}.get, {"ApiKey": ""}.get, {"ApiKey": "wrong"}.get):
            payload, status = handle_webhook_call(_webhook_body(callID="sec-bad-key"), headers)
            self.assertEqual(status, 401)
            self.assertFalse(payload["ok"])
        self.assertFalse(frappe.db.exists("CRM Call Log", {"id": "sec-bad-key"}))
        self.assertFalse(frappe.db.exists("Navatel Webhook Event", {"provider_call_id": "sec-bad-key"}))

    def test_oversized_or_malformed_webhook_is_refused(self):
        from smartprocess_navatel.integrations.navatel.webhook import MAX_BODY

        too_big, status = handle_webhook_call(b"x" * (MAX_BODY + 1), _auth_header())
        self.assertEqual(status, 413)
        self.assertFalse(too_big["ok"])
        bad, bad_status = handle_webhook_call(b"{not-json", _auth_header())
        self.assertEqual(bad_status, 400)
        self.assertFalse(bad["ok"])
        self.assertFalse(frappe.db.exists("Navatel Webhook Event", {"provider_call_id": "sec-bad-json"}))

    def test_identical_webhook_is_replay_safe(self):
        raw = _webhook_body(callID="sec-replay", source="09120000001", destination=EXT_A)
        _make_mapping(self.user_a, EXT_A)
        _first, first_status = handle_webhook_call(raw, _auth_header())
        second, second_status = handle_webhook_call(raw, _auth_header())
        self.assertEqual(first_status, 200)
        self.assertEqual(second_status, 200)
        self.assertTrue(second["duplicate"])
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": "sec-replay"}), 1)

    def test_ordinary_user_cannot_dial_as_operator_from(self):
        frappe.set_user(self.user_a)
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not call")):
            with self.assertRaises(frappe.ValidationError):
                click_to_dial("09121111111", execute=1)

    def test_mapped_user_dials_only_their_own_extension(self):
        _make_mapping(self.user_a, EXT_A, default_outgoing=1)
        _make_mapping(self.user_b, EXT_B, default_outgoing=1)
        seen = []

        def fake_request(client, method, path, body=None, auth=False):
            seen.append(body)
            return HttpResult(200, "{}", None)

        frappe.set_user(self.user_a)
        with patch.object(NavatelClient, "request", fake_request):
            click_to_dial("09121111111", execute=1)
        self.assertEqual(seen[0]["from"], EXT_A)
        self.assertNotEqual(seen[0]["from"], EXT_B)
        self.assertNotEqual(seen[0]["from"], "200")

    def test_self_service_cannot_take_over_another_mapping(self):
        theirs = _make_mapping(self.user_b, EXT_B, default_outgoing=1).name
        frappe.set_user(self.user_a)
        save_my_phone(extension="990777", sip_username="sec-a")
        mine = frappe.db.get_value(
            "Navatel User Mapping", {"user": self.user_a, "enabled": 1}, "name"
        )
        self.assertNotEqual(mine, theirs)
        self.assertEqual(frappe.db.get_value("Navatel User Mapping", theirs, "user"), self.user_b)
        self.assertEqual(frappe.db.get_value("Navatel User Mapping", theirs, "extension"), EXT_B)
        self.assertEqual(
            int(frappe.db.get_value("Navatel User Mapping", mine, "shared_extension") or 0), 0
        )

    def test_ordinary_user_cannot_read_a_colleagues_call_log(self):
        _make_mapping(self.user_a, EXT_A)
        payload, status = handle_webhook_call(
            _webhook_body(callID="sec-privacy", source="09120000002", destination=EXT_A),
            _auth_header(),
        )
        self.assertEqual(status, 200)
        name = payload["crm_call_log"]
        frappe.set_user(self.user_b)
        self.assertFalse(may_read_call_log(name, user=self.user_b))
        self.assertTrue(may_read_call_log(name, user=self.user_a))
