from frappe.tests import UnitTestCase

from smartprocess_navatel.integrations.navatel.events import (
    crm_direction,
    crm_status,
    event_from_payload,
    next_status,
)


class TestCallEvent(UnitTestCase):
    def test_missing_fields_stay_none(self):
        event = event_from_payload({"callID": "a"})
        self.assertEqual(event.provider_call_id, "a")
        self.assertIsNone(event.source)
        self.assertIsNone(event.duration)
        self.assertIsNone(event.queue_id)
        self.assertIsNone(event.recording_path)

    def test_documented_fields_are_copied(self):
        event = event_from_payload(
            {
                "callID": "a",
                "source": "09120000000",
                "destination": "100",
                "direction": "Incoming",
                "linkedId": "L1",
                "buildSeconds": "3",
                "duration": 12,
                "rec_file": "rec/a.wav",
                "eventTime": "2026-10-01 10:00:00",
                "endtime": "2026-10-01 10:00:12",
                "eventType": "Answer",
                "state": "Answered",
                "queueID": "q1",
                "queueName": "Sales",
                "unknown": "kept",
            }
        )
        self.assertEqual(event.direction, "Incoming")
        self.assertEqual(event.event_type, "answer")
        self.assertEqual(event.state, "answered")
        self.assertEqual(event.duration, 12)
        self.assertEqual(event.build_seconds, 3)
        self.assertEqual(event.answered_at, "2026-10-01 10:00:00")
        self.assertEqual(event.raw_payload["unknown"], "kept")

    def test_direction_and_status_maps(self):
        self.assertEqual(crm_direction("incoming"), "Incoming")
        self.assertEqual(crm_direction("outgoing"), "Outgoing")
        self.assertIsNone(crm_direction("inbound"))
        self.assertEqual(crm_status("ringing", None), "Ringing")
        self.assertEqual(crm_status("hangup", "missed"), "No Answer")
        self.assertEqual(crm_status("hangup", "answered"), "Completed")
        self.assertIsNone(crm_status("hangup", None))

    def test_status_does_not_move_backward(self):
        self.assertEqual(next_status("Completed", "Ringing"), "Completed")
        self.assertEqual(next_status("Completed", "No Answer"), "Completed")
        self.assertEqual(next_status("Ringing", "In Progress"), "In Progress")
