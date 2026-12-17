"""Per-user SIP configuration: identity, secrets, overrides and inbound routing.

Hermetic like the other integration tests: ``urllib.request.urlopen`` is blocked for
the whole class, so no HTTP request leaves the process and no SIP device is registered.
Every password used here is a dummy value written by the test itself.
"""

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.integrations.navatel.api import crm_call
from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient
from smartprocess_navatel.integrations.navatel.mapping import MAPPING, user_for_extension
from smartprocess_navatel.integrations.navatel.selfservice import save_my_phone
from smartprocess_navatel.integrations.navatel.sip import (
    SOURCE_SHARED,
    SOURCE_USER,
    effective_sip_config,
    secret_for_user,
)
from smartprocess_navatel.tests.helpers import configure_settings

USER_A = "navatel.sip.a@example.test"
USER_B = "navatel.sip.b@example.test"
USER_C = "navatel.sip.c@example.test"
EXT_A = "991001"
EXT_B = "991002"
EXT_SHARED = "991090"
PASSWORD_A = "dummy-secret-a"
PASSWORD_B = "dummy-secret-b"
SHARED_HOST = "sip.shared.test"
OVERRIDE_HOST = "sip.a-only.test"
API_TOKEN = "sip-account-test-token"

MAPPING_OVERRIDE_FIELDS = (
    "sip_domain_override",
    "sip_server_host_override",
    "sip_port_override",
    "sip_transport_override",
    "sip_register_expires_override",
    "outbound_proxy_host_override",
    "outbound_proxy_port_override",
)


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


def _make_mapping(user: str, extension: str, **values):
    doc = {
        "doctype": MAPPING,
        "user": user,
        "extension": extension,
        "enabled": int(values.get("enabled", 1)),
        "default_outgoing": int(values.get("default_outgoing", 0)),
        "shared_extension": int(values.get("shared_extension", 0)),
        "sip_enabled": int(values.get("sip_enabled", 0)),
        "sip_username": values.get("sip_username") or None,
        "sip_password": values.get("sip_password") or None,
    }
    for fieldname in MAPPING_OVERRIDE_FIELDS:
        doc[fieldname] = values.get(fieldname)
    return frappe.get_doc(doc).insert(ignore_permissions=True)


class TestNavatelSipAccount(IntegrationTestCase):
    def setUp(self):
        super().setUp()
        frappe.db.delete(MAPPING, {"user": ("in", (USER_A, USER_B, USER_C))})
        configure_settings(
            enabled=1,
            api_enabled=1,
            api_token=API_TOKEN,
            admin_phone="989121234567",
            sip_enabled=1,
            sip_domain=SHARED_HOST,
            sip_server_host=SHARED_HOST,
            sip_port=5060,
            sip_transport="TCP",
            sip_register_expires=3600,
        )
        self.network = patch(
            "smartprocess_navatel.integrations.navatel.client.urlopen_no_redirect",
            side_effect=AssertionError("network is blocked in tests"),
        )
        self.network.start()
        self.addCleanup(self.network.stop)
        self.user_a = _make_user(USER_A, "Sip A")
        self.user_b = _make_user(USER_B, "Sip B")
        self.user_c = _make_user(USER_C, "Sip C")

    def tearDown(self):
        frappe.set_user("Administrator")
        self._purge()
        super().tearDown()

    def _purge(self):
        users = ("in", (USER_A, USER_B, USER_C))
        frappe.db.delete("Navatel API Log", {"user": users})
        frappe.db.delete(MAPPING, {"user": users})

    # ------------------------------------------------------------- identity

    def test_user_without_a_mapping_has_no_identity(self):
        config = effective_sip_config(self.user_b)
        self.assertIsNone(config.mapping)
        self.assertIsNone(config.extension)
        self.assertIsNone(config.sip_username)
        self.assertFalse(config.has_password)
        self.assertFalse(config.complete)
        self.assertEqual(
            [config.sources[field] for field in ("sip_server_host", "sip_port")],
            [SOURCE_SHARED, SOURCE_SHARED],
        )

    def test_each_employee_resolves_their_own_identity(self):
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username="reg-a",
            sip_password=PASSWORD_A,
            default_outgoing=1,
        )
        _make_mapping(
            self.user_b,
            EXT_B,
            sip_enabled=1,
            sip_username="reg-b",
            sip_password=PASSWORD_B,
            default_outgoing=1,
        )

        config_a = effective_sip_config(self.user_a)
        config_b = effective_sip_config(self.user_b)
        self.assertEqual((config_a.extension, config_a.sip_username), (EXT_A, "reg-a"))
        self.assertEqual((config_b.extension, config_b.sip_username), (EXT_B, "reg-b"))
        self.assertEqual(config_a.sip_password, PASSWORD_A)
        self.assertEqual(config_b.sip_password, PASSWORD_B)
        self.assertTrue(config_a.complete and config_b.complete)

    def test_one_employees_credentials_are_never_visible_to_another(self):
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username="reg-a",
            sip_password=PASSWORD_A,
            default_outgoing=1,
        )
        _make_mapping(
            self.user_b,
            EXT_B,
            sip_enabled=1,
            sip_username="reg-b",
            sip_password=PASSWORD_B,
            default_outgoing=1,
        )

        view_a = effective_sip_config(self.user_a)
        self.assertNotIn(PASSWORD_B, json.dumps(view_a.as_dict()))
        self.assertNotIn(EXT_B, json.dumps(view_a.as_dict()))
        self.assertNotIn(PASSWORD_A, json.dumps(view_a.as_dict()))
        self.assertNotIn(PASSWORD_A, repr(effective_sip_config(self.user_a)))
        self.assertNotIn(PASSWORD_A, secret_for_user(effective_sip_config(self.user_b).mapping))

    # ------------------------------------------------------------ overrides

    def test_shared_default_applies_when_there_is_no_override(self):
        _make_mapping(self.user_a, EXT_A, sip_enabled=1, sip_username="reg-a")
        config = effective_sip_config(self.user_a)
        self.assertEqual(config.settings["sip_server_host"], SHARED_HOST)
        self.assertEqual(config.settings["sip_port"], 5060)
        self.assertEqual(config.sources["sip_server_host"], SOURCE_SHARED)

    def test_per_user_override_beats_the_shared_default(self):
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username="reg-a",
            sip_server_host_override=OVERRIDE_HOST,
        )
        _make_mapping(self.user_b, EXT_B, sip_enabled=1, sip_username="reg-b")

        config_a = effective_sip_config(self.user_a)
        config_b = effective_sip_config(self.user_b)
        self.assertEqual(config_a.settings["sip_server_host"], OVERRIDE_HOST)
        self.assertEqual(config_a.sources["sip_server_host"], SOURCE_USER)
        self.assertEqual(config_b.settings["sip_server_host"], SHARED_HOST)
        self.assertEqual(config_b.sources["sip_server_host"], SOURCE_SHARED)

    def test_override_only_replaces_the_field_it_names(self):
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username="reg-a",
            sip_port_override=5090,
        )
        config = effective_sip_config(self.user_a)
        self.assertEqual(config.settings["sip_port"], 5090)
        self.assertEqual(config.sources["sip_port"], SOURCE_USER)
        self.assertEqual(config.settings["sip_server_host"], SHARED_HOST)
        self.assertEqual(config.sources["sip_server_host"], SOURCE_SHARED)
        self.assertEqual(config.settings["sip_transport"], "TCP")

    def test_enabled_sip_requires_a_register_name(self):
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(self.user_a, EXT_A, sip_enabled=1)

    def test_override_values_are_validated(self):
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(
                self.user_a, EXT_A, sip_enabled=1, sip_username="r", sip_server_host_override="https://bad/x"
            )
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(self.user_a, EXT_A, sip_enabled=1, sip_username="r", sip_port_override=70000)
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(
                self.user_a, EXT_A, sip_enabled=1, sip_username="r", sip_register_expires_override=-1
            )

    # -------------------------------------------------------------- secrets

    def test_stored_password_survives_a_normal_document_save(self):
        row = _make_mapping(
            self.user_a, EXT_A, sip_enabled=1, sip_username="reg-a", sip_password=PASSWORD_A
        )
        self.assertEqual(secret_for_user(row.name), PASSWORD_A)

        doc = frappe.get_doc(MAPPING, row.name)
        self.assertEqual(set(doc.sip_password), {"*"})
        doc.save(ignore_permissions=True)

        self.assertEqual(secret_for_user(row.name), PASSWORD_A)

    def test_self_service_reports_the_password_without_returning_it(self):
        frappe.set_user(self.user_a)
        with patch("frappe.db.commit"):
            result = save_my_phone(
                extension=EXT_A,
                sip_username="reg-a",
                sip_enabled=1,
                sip_password=PASSWORD_A,
            )

        self.assertTrue(result["sip_password_set"])
        self.assertNotIn(PASSWORD_A, json.dumps(result))
        self.assertNotIn("sip_password", result)
        self.assertTrue(
            secret_for_user(result["row"]["name"]), "the password must be stored server-side"
        )

    def test_self_service_save_does_not_erase_an_untouched_password(self):
        frappe.set_user(self.user_a)
        with patch("frappe.db.commit"):
            save_my_phone(
                extension=EXT_A, sip_username="reg-a", sip_enabled=1, sip_password=PASSWORD_A
            )
            # A later save with an empty or masked field must keep the stored secret.
            after_empty = save_my_phone(extension=EXT_A, sip_username="reg-a", sip_enabled=1)
            after_mask = save_my_phone(
                extension=EXT_A,
                sip_username="reg-a",
                sip_enabled=1,
                sip_password="*" * len(PASSWORD_A),
            )

        self.assertTrue(after_empty["sip_password_set"])
        self.assertTrue(after_mask["sip_password_set"])
        self.assertEqual(secret_for_user(after_mask["row"]["name"]), PASSWORD_A)

    def test_self_service_can_clear_the_password_explicitly(self):
        frappe.set_user(self.user_a)
        with patch("frappe.db.commit"):
            save_my_phone(
                extension=EXT_A, sip_username="reg-a", sip_enabled=1, sip_password=PASSWORD_A
            )
            cleared = save_my_phone(
                extension=EXT_A, sip_username="reg-a", sip_enabled=1, clear_sip_password=1
            )

        self.assertFalse(cleared["sip_password_set"])
        self.assertFalse(secret_for_user(cleared["row"]["name"]))

    # ------------------------------------------------------------ inbound

    def test_inbound_routing_matches_extension_then_sip_identity(self):
        _make_mapping(self.user_a, EXT_A, sip_enabled=1, sip_username="reg-a")
        _make_mapping(self.user_b, EXT_B, sip_enabled=1, sip_username="reg-b")
        self.assertEqual(user_for_extension(EXT_A), self.user_a)
        self.assertEqual(user_for_extension("reg-b"), self.user_b)
        self.assertIsNone(user_for_extension("reg-missing"))

    def test_ambiguous_inbound_value_routes_to_nobody(self):
        _make_mapping(self.user_a, EXT_A)
        _make_mapping(self.user_b, EXT_B, sip_enabled=1, sip_username=EXT_A)
        self.assertIsNone(user_for_extension(EXT_A))

    def test_two_employees_cannot_share_an_active_sip_username(self):
        _make_mapping(self.user_a, EXT_A, sip_enabled=1, sip_username="reg-shared")
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(self.user_b, EXT_B, sip_enabled=1, sip_username="reg-shared")

    def test_shared_extension_is_never_a_direct_inbound_owner(self):
        _make_mapping(self.user_a, EXT_SHARED, shared_extension=1)
        self.assertIsNone(user_for_extension(EXT_SHARED))

    # ------------------------------------------------------- click to dial

    def test_click_to_call_never_requires_a_sip_password(self):
        """The REST Click-to-Dial path must keep working before any SIP password exists."""
        _make_mapping(
            self.user_a, EXT_A, sip_enabled=1, sip_username="reg-a", default_outgoing=1
        )
        self.assertFalse(effective_sip_config(self.user_a).has_password)

        bodies = []

        def fake_request(client, method, path, body=None, auth=False):
            bodies.append(body)
            return HttpResult(200, "{}", None)

        frappe.set_user(self.user_a)
        with patch.object(NavatelClient, "request", fake_request):
            result = crm_call(phone="09121112233")

        self.assertTrue(result["ok"])
        self.assertEqual(result["from"], EXT_A)
        self.assertEqual(bodies[0]["from"], EXT_A)

    def test_global_operator_is_never_used_for_a_crm_call(self):
        configure_settings(
            enabled=1,
            api_enabled=1,
            api_token=API_TOKEN,
            admin_phone="989121234567",
            operator_from="989000000000",
            sip_enabled=1,
            sip_domain=SHARED_HOST,
            sip_server_host=SHARED_HOST,
        )
        _make_mapping(self.user_a, EXT_A, default_outgoing=1)

        frappe.set_user(self.user_b)
        with patch.object(NavatelClient, "request", side_effect=AssertionError("must not dial")):
            with self.assertRaises(frappe.ValidationError):
                crm_call(phone="09121112233")

        bodies = []

        def fake_request(client, method, path, body=None, auth=False):
            bodies.append(body)
            return HttpResult(200, "{}", None)

        frappe.set_user(self.user_a)
        with patch.object(NavatelClient, "request", fake_request):
            crm_call(phone="09121113344")
        self.assertEqual(bodies[0]["from"], EXT_A)
        self.assertNotIn("989000000000", json.dumps(bodies))

    # ---------------------------------------------------------- deprecated

    def test_deprecated_shared_sip_credentials_are_hidden_from_the_ui(self):
        meta = frappe.get_meta("Navatel Settings")
        for fieldname in ("sip_username", "sip_password"):
            field = meta.get_field(fieldname)
            self.assertIsNotNone(field, fieldname)
            self.assertTrue(field.hidden, f"{fieldname} must stay hidden in the shared settings")

    def test_sip_identity_lives_on_the_mapping_not_on_the_shared_settings(self):
        meta = frappe.get_meta(MAPPING)
        password_field = meta.get_field("sip_password")
        self.assertIsNotNone(password_field)
        self.assertEqual(password_field.fieldtype, "Password")
        self.assertFalse(password_field.in_list_view)
        self.assertTrue(password_field.no_copy)
        self.assertIsNotNone(meta.get_field("sip_username"))
        for fieldname in MAPPING_OVERRIDE_FIELDS:
            self.assertIsNotNone(meta.get_field(fieldname), fieldname)
