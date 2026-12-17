"""CDR reconciliation against the captured Navatel ``cdrLogs`` shape.

These tests use the verified keys from production CDR (``cdrs``, ``x_cid``,
``call_type``, ``setup_time``). They never call the provider. A row that has no
matching webhook event must not become a CRM Call Log.
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase

from smartprocess_navatel.integrations.navatel.client import HttpResult
from smartprocess_navatel.integrations.navatel.reconcile import (
    RECORD_LIST_KEYS,
    _reconcile,
    extract_records,
    reconcile_recent_calls,
    record_to_event,
)
from smartprocess_navatel.integrations.navatel.webhook import apply_webhook_body
from smartprocess_navatel.tests.helpers import configure_settings

LINKED = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
CALL_ID = "wh-reconcile-1"
UNKNOWN_XCID = "ffffffff-ffff-ffff-ffff-ffffffffffff"


def _cdr_row(**values):
    row = {
        "id": "aaaaaaaaaaaaaaaaaaaaaaaa",
        "x_cid": LINKED,
        "caller": "09121234001",
        "destination": "100",
        "call_type": "enterprise_did",
        "setup_time": "2026-10-25 12:00:00",
        "duration": 42,
    }
    row.update(values)
    return row


class TestCdrShape(UnitTestCase):
    def test_extract_records_reads_the_navatel_cdrs_envelope(self):
        self.assertIn("cdrs", RECORD_LIST_KEYS)
        rows = extract_records(json.dumps({"totalCnt": 1, "cdrs": [_cdr_row()]}))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["x_cid"], LINKED)

    def test_record_to_event_uses_x_cid_not_the_cdr_row_id(self):
        event = record_to_event(_cdr_row())
        self.assertEqual(event.provider_call_id, LINKED)
        self.assertEqual(event.linked_id, LINKED)
        self.assertEqual(event.direction, "incoming")
        self.assertEqual(event.started_at, "2026-10-25 12:00:00")
        self.assertEqual(event.duration, 42)

    def test_enterprise_out_is_outgoing(self):
        event = record_to_event(_cdr_row(call_type="enterprise_out"))
        self.assertEqual(event.direction, "outgoing")

    def test_cdr_row_id_is_never_used_as_the_provider_id(self):
        event = record_to_event(_cdr_row(x_cid="x-cid-only", id="24charrowidnotacallidxx"))
        self.assertEqual(event.provider_call_id, "x-cid-only")
        self.assertNotEqual(event.provider_call_id, "24charrowidnotacallidxx")


class TestCdrReconcile(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        configure_settings(enabled=1, webhook_enabled=0, cdr_reconciliation_enabled=0)

    def test_disabled_reconciliation_is_a_noop(self):
        result = reconcile_recent_calls()
        self.assertTrue(result["skipped"])
        self.assertEqual(result["reason"], "disabled")

    def test_matched_cdr_updates_duration_and_unmatched_cdr_creates_nothing(self):
        apply_webhook_body(
            json.dumps(
                {
                    "callID": CALL_ID,
                    "linkedId": LINKED,
                    "source": "09121234001",
                    "destination": "100",
                    "direction": "incoming",
                    "eventType": "ringing",
                }
            ).encode()
        )
        before = frappe.db.count("CRM Call Log")
        body = json.dumps(
            {
                "totalCnt": 2,
                "cdrs": [
                    _cdr_row(setup_time=str(frappe.utils.now()), duration=42),
                    _cdr_row(
                        id="bbbbbbbbbbbbbbbbbbbbbbbb",
                        x_cid=UNKNOWN_XCID,
                        caller="09121234002",
                        call_type="enterprise_out",
                        setup_time=str(frappe.utils.now()),
                        duration=10,
                    ),
                ],
            }
        )
        with patch(
            "smartprocess_navatel.integrations.navatel.reconcile.read_cdr",
            return_value=HttpResult(200, body, None),
        ):
            result = _reconcile(24)
        self.assertTrue(result["ok"])
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["created"], 0)
        self.assertEqual(frappe.db.count("CRM Call Log"), before)
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": LINKED}), 0)
        self.assertEqual(frappe.db.count("CRM Call Log", {"id": UNKNOWN_XCID}), 0)
        log = frappe.get_doc("CRM Call Log", {"id": CALL_ID})
        self.assertEqual(int(log.duration or 0), 42)
