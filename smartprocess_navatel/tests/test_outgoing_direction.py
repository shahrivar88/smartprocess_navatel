"""Direction correction for browser-originated calls.

Navatel labels a WebRTC call that leaves an employee's SIP account as ``callType: in``
because the leg enters the PBX. In CRM the employee made that call; these tests pin the
narrow correction that keeps every other shape untouched.
"""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from smartprocess_navatel.integrations.navatel import notify, webhook
from smartprocess_navatel.integrations.navatel.events import CallEvent
from smartprocess_navatel.integrations.navatel.mapping import DEVICE_BROWSER, DEVICE_IP_PHONE


class OutgoingDirectionTest(TestCase):
    def event(self, direction="in", source="989120000001", destination="989120000002"):
        return CallEvent(direction=direction, source=source, destination=destination)

    def test_a_webrtc_source_with_an_unmapped_destination_is_outgoing(self):
        event = self.event()
        with (
            patch.object(webhook.phonebook, "user_of_identity", side_effect=lambda v: "u" if v == event.source else None),
            patch.object(webhook, "device_mode_for_user", return_value=DEVICE_BROWSER),
        ):
            self.assertEqual(webhook._refine_direction(event), "outgoing")

    def test_an_incoming_call_is_never_flipped(self):
        event = self.event(source="989120000099", destination="989120000001")
        with (
            patch.object(webhook.phonebook, "user_of_identity", side_effect=lambda v: "u" if v == event.destination else None),
            patch.object(webhook, "device_mode_for_user", return_value=DEVICE_BROWSER),
        ):
            self.assertEqual(webhook._refine_direction(event), "in")

    def test_an_internal_leg_is_left_to_the_provider(self):
        event = self.event()
        with (
            patch.object(webhook.phonebook, "user_of_identity", side_effect=lambda v: "u" if v == event.source else "v"),
            patch.object(webhook, "device_mode_for_user", return_value=DEVICE_BROWSER),
        ):
            self.assertEqual(webhook._refine_direction(event), "in")

    def test_an_ip_phone_source_keeps_the_provider_direction(self):
        event = self.event()
        with (
            patch.object(webhook.phonebook, "user_of_identity", side_effect=lambda v: "u" if v == event.source else None),
            patch.object(webhook, "device_mode_for_user", return_value=DEVICE_IP_PHONE),
        ):
            self.assertEqual(webhook._refine_direction(event), "in")

    def test_a_provider_outgoing_call_is_not_touched(self):
        event = self.event(direction="out")
        self.assertEqual(webhook._refine_direction(event), "out")

    def test_outgoing_routing_uses_the_source_side(self):
        event = self.event(direction="out")
        candidates = notify.extension_candidates(event, {})
        self.assertEqual(candidates[0], event.source)
        self.assertNotIn(event.destination, candidates)

    def test_incoming_routing_uses_the_destination_side(self):
        event = self.event(direction="in")
        candidates = notify.extension_candidates(event, {})
        self.assertEqual(candidates[0], event.destination)
