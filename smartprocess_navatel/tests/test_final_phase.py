"""Final-phase regression tests.

Phone presentation, desk-navigation stability, inline service checks and the
edge cases of the last hardening pass. Everything is hermetic: no HTTP request
leaves the process and no call is placed.
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.integrations.navatel import phonebook
from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient
from smartprocess_navatel.integrations.navatel.crm_sink import _is_internal_leg, _is_short_internal
from smartprocess_navatel.integrations.navatel.events import CallEvent, event_from_payload
from smartprocess_navatel.integrations.navatel.mapping import user_for_extension
from smartprocess_navatel.integrations.navatel.normalization import (
    format_for_display,
    normalize_phone,
)
from smartprocess_navatel.integrations.navatel.states import (
    CONNECTED,
    DISABLED,
    ERROR,
    NOT_CONFIGURED,
    READY,
)
from smartprocess_navatel.integrations.navatel.status import (
    SERVICE_TESTS,
    run_service_test,
    test_missed_calls,
    test_recording_configuration,
    test_sip_configuration,
    test_webhook_configuration,
)
from smartprocess_navatel.navatel_navigation import (
    NAVATEL_NAVIGATION,
    WORKSPACE,
    sync_navatel_sidebars,
)
from smartprocess_navatel.tests.helpers import configure_settings

LOCAL = "09121234567"
BARE_COUNTRY = "989121234567"
E164 = "+989121234567"
FOREIGN = "+14155552671"
EXTENSION = "210"
API_TOKEN = "test-only-token"
WEBHOOK_KEY = "test-webhook-key"


def _http(status: int, body: str = ""):
    """Freeze the Navatel client so no request can leave the process."""
    return patch.object(
        NavatelClient,
        "request",
        autospec=True,
        return_value=HttpResult(status, body, None),
    )


class TestPhonePresentation(IntegrationTestCase):
    """`format_for_display` is presentation only; matching stays canonical."""

    def test_every_equivalent_iranian_shape_displays_the_same_local_number(self):
        for raw in (LOCAL, BARE_COUNTRY, E164, "00989121234567", "+98 912 123 4567"):
            with self.subTest(raw=raw):
                self.assertEqual(format_for_display(raw), LOCAL)

    def test_display_never_changes_the_canonical_matching_value(self):
        self.assertEqual(normalize_phone(LOCAL), E164)
        self.assertEqual(normalize_phone(BARE_COUNTRY), E164)
        self.assertEqual(normalize_phone(E164), E164)

    def test_foreign_number_is_not_corrupted(self):
        self.assertEqual(format_for_display(FOREIGN), FOREIGN)

    def test_extension_is_not_corrupted(self):
        for raw in (EXTENSION, "100", "9001"):
            with self.subTest(raw=raw):
                self.assertEqual(format_for_display(raw), raw)

    def test_malformed_value_is_returned_exactly_as_entered(self):
        for raw in ("not a number", "+98", "0", "98", "1234567890123456789012345"):
            with self.subTest(raw=raw):
                self.assertEqual(format_for_display(raw), raw)

    def test_empty_input_is_an_empty_string_never_none(self):
        for raw in (None, "", "   "):
            with self.subTest(raw=raw):
                self.assertEqual(format_for_display(raw), "")

    def test_a_second_country_is_configured_not_guessed(self):
        self.assertEqual(format_for_display("+14155552671", default_country_code="1"), "04155552671")
        self.assertEqual(format_for_display("14155552671", default_country_code="1"), "04155552671")

    def test_landline_area_code_is_preserved(self):
        self.assertEqual(format_for_display("+982188776655"), "02188776655")


class TestDeskNavigation(IntegrationTestCase):
    """The Navatel menu must be identical wherever the user stands in the module."""

    def test_navigation_lists_the_api_log(self):
        links = [item["link_to"] for item in NAVATEL_NAVIGATION]
        for expected in ("Navatel API Log", "Navatel Settings", "Navatel User Mapping"):
            self.assertIn(expected, links)

    def test_home_entry_points_at_the_workspace(self):
        home = next(item for item in NAVATEL_NAVIGATION if item["label"] == "خانه")
        self.assertEqual(home["link_type"], "Workspace")
        self.assertEqual(home["link_to"], WORKSPACE)

    def test_the_workspace_itself_still_exists_and_is_public(self):
        self.assertTrue(frappe.db.exists("Workspace", WORKSPACE))
        self.assertEqual(frappe.db.get_value("Workspace", WORKSPACE, "public"), 1)

    def test_sidebar_navigation_covers_every_workspace_link(self):
        """Guards against editing the Workspace and forgetting the sidebar."""
        workspace = frappe.get_doc("Workspace", WORKSPACE)
        sidebar_links = {(item["link_to"], item["link_type"]) for item in NAVATEL_NAVIGATION}
        for link in workspace.links:
            if link.type != "Link":
                continue
            with self.subTest(label=link.label):
                self.assertIn((link.link_to, link.link_type), sidebar_links)

    def test_sidebar_sync_is_idempotent_for_both_navigation_rows(self):
        sync_navatel_sidebars()
        self.assertEqual(
            sync_navatel_sidebars(),
            {"Navatel": "unchanged", WORKSPACE: "unchanged"},
        )

    def test_both_navigation_rows_carry_the_same_api_log_entry(self):
        sync_navatel_sidebars()
        rows = {}
        for title in ("Navatel", WORKSPACE):
            rows[title] = [
                (row.label, row.link_to, row.link_type)
                for row in frappe.get_doc("Workspace Sidebar", title).items
                if row.type != "Section Break"
            ]
        self.assertEqual(rows["Navatel"], rows[WORKSPACE])
        self.assertIn(("لاگ تماس‌ها و API", "Navatel API Log", "DocType"), rows["Navatel"])


class TestInlineServiceChecks(IntegrationTestCase):
    """One button per service. A switched-off feature is never reported as an error."""

    def test_every_listed_service_points_at_a_real_status_field(self):
        for service, (status_field, runner) in SERVICE_TESTS.items():
            with self.subTest(service=service):
                self.assertTrue(callable(runner))
                self.assertTrue(
                    frappe.db.exists(
                        "DocField", {"parent": "Navatel Settings", "fieldname": status_field}
                    )
                )

    def test_unknown_service_is_rejected(self):
        with self.assertRaises(frappe.ValidationError):
            run_service_test("no-such-service")

    def test_empty_service_is_rejected(self):
        with self.assertRaises(frappe.ValidationError):
            run_service_test("")

    def test_disabled_service_reports_disabled_not_error(self):
        configure_settings(enabled=0)
        for service in ("rest_api", "cdr", "sip", "webrtc", "webhook"):
            with self.subTest(service=service):
                result = run_service_test(service)
                self.assertEqual(result["status"], DISABLED)
                self.assertNotEqual(result["status"], ERROR)

    def test_missing_fields_report_not_configured(self):
        configure_settings(enabled=1, api_enabled=1, api_token="", tenant="")
        self.assertEqual(run_service_test("authentication")["status"], NOT_CONFIGURED)

    def test_readiness_check_never_claims_connected(self):
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain="pbx.example.test",
            sip_server_host="pbx.example.test",
            sip_port=5060,
            sip_transport="TCP",
            sip_register_expires=120,
        )
        result = test_sip_configuration()
        self.assertEqual(result["status"], READY)
        self.assertNotEqual(result["status"], CONNECTED)

    def test_configured_webhook_is_only_ready_until_a_real_webhook_arrives(self):
        configure_settings(enabled=1, webhook_enabled=1, webhook_api_key=WEBHOOK_KEY)
        self.assertEqual(test_webhook_configuration()["status"], READY)

    def test_recording_readiness_never_starts_a_download(self):
        configure_settings(enabled=1, recording_enabled=1, api_token=API_TOKEN)
        with patch("urllib.request.urlopen") as urlopen:
            self.assertEqual(test_recording_configuration()["status"], READY)
        urlopen.assert_not_called()

    def test_provider_failure_is_reported_as_an_honest_error(self):
        configure_settings(
            enabled=1,
            api_enabled=1,
            api_base_url="https://api.example.test",
            api_token=API_TOKEN,
            tenant="test-tenant",
        )
        with _http(404, "<html>Not Found</html>"):
            result = test_missed_calls()
        self.assertEqual(result["status"], ERROR)
        self.assertIn("404", result["detail"])

    def test_no_secret_reaches_the_status_payload(self):
        configure_settings(
            enabled=1,
            api_enabled=1,
            api_base_url="https://api.example.test",
            api_token=API_TOKEN,
            tenant="test-tenant",
            webhook_enabled=1,
            webhook_api_key=WEBHOOK_KEY,
        )
        with _http(500, "boom"):
            result = test_missed_calls()
        payload = repr(result)
        self.assertNotIn(API_TOKEN, payload)
        self.assertNotIn(WEBHOOK_KEY, payload)


class TestInternalLegsAndOperatorFallback(IntegrationTestCase):
    """Internal PBX legs and the shared operator number never become customer calls."""

    def setUp(self):
        super().setUp()
        configure_settings(enabled=1, default_country_code="98")
        phonebook.invalidate()

    def _mapping(self, extension: str, user: str = "Administrator"):
        # Tests inside one class share a single transaction, so the same extension may
        # already exist by the time another test asks for it. Reuse the row instead of
        # tripping the duplicate-owner guard, which would hide the behaviour under test.
        existing = frappe.db.get_value(
            "Navatel User Mapping", {"user": user, "extension": extension}, "name"
        )
        if existing:
            phonebook.invalidate()
            return existing
        name = frappe.get_doc(
            {
                "doctype": "Navatel User Mapping",
                "user": user,
                "extension": extension,
                "enabled": 1,
            }
        ).insert(ignore_permissions=True).name
        phonebook.invalidate()
        return name

    def test_a_short_number_is_shaped_like_an_extension_and_nothing_more(self):
        """The shape is a hint for one guard, never proof of being one of our numbers."""
        for number in ("210", "308", "100", "9001"):
            with self.subTest(number=number):
                self.assertTrue(_is_short_internal(number))
        for number in (E164, LOCAL, "02188776655", "1234567890"):
            with self.subTest(number=number):
                self.assertFalse(_is_short_internal(number))

    def test_a_numeric_shape_alone_never_makes_a_leg_internal(self):
        """With no mapping, two short numbers are still not «our» numbers."""
        self.assertFalse(_is_internal_leg("210", "308"))

    def test_two_mapped_extensions_are_an_internal_leg(self):
        self._mapping("210")
        self._mapping("308")
        self.assertFalse(_is_internal_leg("210", E164))
        self.assertTrue(_is_internal_leg("210", "308"))

    def test_a_missing_side_is_never_an_internal_leg(self):
        self.assertFalse(_is_internal_leg("", ""))
        self.assertFalse(_is_internal_leg("210", ""))
        self.assertFalse(_is_internal_leg("", "210"))

    def test_a_real_destination_is_not_internal_even_beside_an_extension(self):
        self._mapping("210")
        self.assertFalse(_is_internal_leg("210", E164))
        self.assertFalse(_is_internal_leg(E164, "210"))
        self.assertFalse(_is_internal_leg(LOCAL, FOREIGN))

    def test_operator_number_is_never_used_to_resolve_an_employee(self):
        configure_settings(enabled=1, operator_from="989111111111")
        self.assertIsNone(user_for_extension("989111111111"))


class TestEventMapping(IntegrationTestCase):
    def test_bare_country_code_shape_is_still_accepted(self):
        event = event_from_payload(
            {
                "callID": "final-check-1",
                "source": BARE_COUNTRY,
                "destination": "989121234567",
                "direction": "incoming",
                "eventType": "ringing",
            }
        )
        self.assertIsInstance(event, CallEvent)
        self.assertEqual(event.direction, "incoming")
