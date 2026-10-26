"""Browser softphone (WebRTC): who may register, with which identity, and what may leak.

Hermetic like the other integration tests: no socket is opened, no browser registers and
no call is placed. ``urllib.request.urlopen`` is blocked for the whole module, and the SIP
identity used here is written by the test itself.

What these tests protect, in one line each:

* the browser softphone is optional and off by default, and a user whose device mode is
  «تلفن IP» is never allowed to register;
* a browser always resolves the signed-in user's own mapping, never a colleague's and
  never a shared fallback;
* the SIP password leaves the server exactly once, over POST, to its own owner;
* no password reaches a status response, a log, an error or a settings dump.
"""

import json
import os
import re
import types
from typing import ClassVar
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.integrations.navatel import phonebook, renderers, selfservice, webrtc_softphone
from smartprocess_navatel.integrations.navatel.api import click_to_dial
from smartprocess_navatel.integrations.navatel.mapping import (
    DEVICE_BROWSER,
    DEVICE_DEFAULT,
    DEVICE_IP_PHONE,
    DEVICE_MODES,
    MAPPING,
)
from smartprocess_navatel.integrations.navatel.normalization import (
    DIAL_FORMAT_AS_ENTERED,
    DIAL_FORMAT_E164,
    lookup_keys,
)
from smartprocess_navatel.integrations.navatel.notify import UNKNOWN_CALLER_SHORT, resolve_caller
from smartprocess_navatel.integrations.navatel.sip import effective_sip_config
from smartprocess_navatel.integrations.navatel.states import (
    AVAILABLE,
    CONNECTING,
    DISABLED,
    DISCONNECTED,
    FAILED,
    MEDIA_ERROR,
    NOT_CONFIGURED,
    READY,
    REGISTERED,
    REGISTERING,
    REGISTRATION_ERROR,
    WEBRTC_SESSION_CODES,
    webrtc_lifecycle_vocabulary,
    webrtc_session_vocabulary,
)
from smartprocess_navatel.integrations.navatel.webrtc import (
    effective_websocket_url,
    validate_websocket_url,
)
from smartprocess_navatel.integrations.navatel.webrtc_softphone import (
    REASON_CONFIG_INCOMPLETE,
    REASON_DEVICE_IP_PHONE,
    REASON_NO_MAPPING,
    REASON_OK,
    REASON_PASSWORD_MISSING,
    REASON_SETTINGS_DISABLED,
    REASON_SIP_DISABLED,
    REASON_USERNAME_MISSING,
    REASON_WEBRTC_DISABLED,
    STATE_CHECK_SECONDS,
    access_state,
    client_config,
    credentials,
    describe_incoming_caller,
    dial_target,
    get_dial_target,
    get_my_softphone_credentials,
    get_my_softphone_state,
)
from smartprocess_navatel.tests.guard import assert_test_environment
from smartprocess_navatel.tests.helpers import configure_settings, purge_test_users
from smartprocess_navatel.www import navatel_softphone

USER_A = "navatel.webrtc.a@example.test"
USER_B = "navatel.webrtc.b@example.test"
USER_C = "navatel.webrtc.c@example.test"
EXT_A = "992001"
EXT_B = "992002"
EXT_C = "992003"
REGISTER_A = "989120000001"
REGISTER_B = "989120000002"
REGISTER_C = "989120000003"
PASSWORD_A = "dummy-webrtc-secret-a"
PASSWORD_B = "dummy-webrtc-secret-b"
TURN_PASSWORD = "dummy-turn-secret"
API_TOKEN = "webrtc-softphone-test-token"

WSS_URL = "wss://voice.navaphone.com:6061"
SIP_DOMAIN = "voice.navaphone.com"
SIP_HOST = "voice.navaphone.com"


def _make_user(email: str, first_name: str, roles: tuple = ()) -> str:
    """One user, with the roles this test needs. Idempotent.

    A user that already exists still receives the roles: a committed leftover from an
    earlier run has no Desk role, and a missing Desk role silently hides every Contact
    from the call popup, which would look like a bug in the code under test.
    """
    assert_test_environment()
    if not frappe.db.exists("User", email):
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": first_name,
                "send_welcome_email": 0,
                "enabled": 1,
                "roles": [{"role": role} for role in roles],
            }
        ).insert(ignore_permissions=True)
        return email
    missing = [role for role in roles if role not in frappe.get_roles(email)]
    if missing:
        user = frappe.get_doc("User", email)
        for role in missing:
            user.append("roles", {"role": role})
        user.save(ignore_permissions=True)
    return email


def _make_mapping(user: str, extension: str, **values):
    """Insert one mapping. The SIP password here is always a dummy written by the test."""
    doc = {
        "doctype": MAPPING,
        "user": user,
        "extension": extension,
        "enabled": int(values.get("enabled", 1)),
        "default_outgoing": int(values.get("default_outgoing", 1)),
        "sip_enabled": int(values.get("sip_enabled", 0)),
        "sip_username": values.get("sip_username") or None,
        "sip_password": values.get("sip_password") or None,
    }
    if values.get("device_mode") is not None:
        doc["device_mode"] = values["device_mode"]
    return frappe.get_doc(doc).insert(
        ignore_permissions=True,
        ignore_mandatory=bool(values.get("ignore_mandatory")),
    )


class _WebRtcTestCase(IntegrationTestCase):
    """Shared fixtures: three users, two real mappings, an isolated block of settings."""

    # The Desk role a real operator holds. Contact, CRM Lead and CRM Deal are readable
    # through it, which is what the caller popup displays. Empty for pure gate tests.
    OPERATOR_ROLES: tuple = ()

    def setUp(self):
        super().setUp()
        frappe.db.delete(MAPPING, {"user": ("in", (USER_A, USER_B, USER_C))})
        configure_settings(
            enabled=1,
            api_enabled=1,
            api_token=API_TOKEN,
            admin_phone="989121234567",
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            sip_port=5060,
            sip_transport="TCP",
            webrtc_enabled=1,
            websocket_url=WSS_URL,
        )
        self.network = patch(
            "smartprocess_navatel.integrations.navatel.client.urlopen_no_redirect",
            side_effect=AssertionError("network is blocked in tests"),
        )
        self.network.start()
        self.addCleanup(self.network.stop)
        self.user_a = _make_user(USER_A, "WebRtc A", roles=self.OPERATOR_ROLES)
        self.user_b = _make_user(USER_B, "WebRtc B", roles=self.OPERATOR_ROLES)
        self.user_c = _make_user(USER_C, "WebRtc C", roles=self.OPERATOR_ROLES)

    @classmethod
    def tearDownClass(cls):
        # Definitive cleanup. A commit during the run can make these users permanent, so
        # the delete is committed on its own instead of relying on the class rollback --
        # which would only undo the delete and keep the leftover.
        try:
            purge_test_users(USER_A, USER_B, USER_C)
        finally:
            super().tearDownClass()

    def tearDown(self):
        frappe.set_user("Administrator")
        self._purge()
        super().tearDown()

    def _purge(self):
        users = ("in", (USER_A, USER_B, USER_C))
        frappe.db.delete("Navatel API Log", {"user": users})
        frappe.db.delete(MAPPING, {"user": users})


class TestNavatelWebRtcAccess(_WebRtcTestCase):
    # ------------------------------------------------- per-user device mode

    def test_a_mapping_without_a_device_mode_stays_an_ip_phone(self):
        """Migration default: an existing row must not silently become a browser phone."""
        row = _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
        )
        self.assertEqual(frappe.db.get_value(MAPPING, row.name, "device_mode"), DEVICE_IP_PHONE)
        self.assertEqual(_make_mapping(self.user_b, EXT_B).device_mode, DEVICE_DEFAULT)

    def test_ip_phone_mode_is_never_allowed_to_register(self):
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
        )
        state = access_state(self.user_a)
        self.assertFalse(state["allowed"])
        self.assertEqual(state["reason"], REASON_DEVICE_IP_PHONE)
        self.assertEqual(state["state"], NOT_CONFIGURED)
        self.assertIsNone(state["sip_username"])

    def test_both_devices_at_once_is_not_offered(self):
        """Navatel has not confirmed forking, so a simultaneous mode must not exist."""
        self.assertEqual(list(DEVICE_MODES), [DEVICE_IP_PHONE, DEVICE_BROWSER])
        meta = frappe.get_meta(MAPPING)
        options = (meta.get_field("device_mode").options or "").splitlines()
        self.assertNotIn("هر دو", options)
        self.assertEqual(options, [DEVICE_IP_PHONE, DEVICE_BROWSER])

    def test_an_unsupported_device_mode_is_refused(self):
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(self.user_a, EXT_A, device_mode="هر دو")

    def test_browser_mode_without_a_password_is_still_refused(self):
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            device_mode=DEVICE_BROWSER,
        )
        state = access_state(self.user_a)
        self.assertFalse(state["allowed"])
        self.assertEqual(state["reason"], REASON_PASSWORD_MISSING)
        self.assertFalse(state["sip_password_set"])

    def test_an_enabled_sip_account_must_have_a_register_name(self):
        """Without a register name there is nothing a browser could register."""
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(self.user_a, EXT_A, sip_enabled=1, sip_password=PASSWORD_A)

    def test_a_mapping_without_an_extension_is_refused(self):
        """An identity always carries an extension, so a nameless operator cannot exist."""
        with self.assertRaises(frappe.ValidationError):
            _make_mapping(
                self.user_a,
                "",
                sip_enabled=1,
                sip_username=REGISTER_A,
                sip_password=PASSWORD_A,
                device_mode=DEVICE_BROWSER,
                ignore_mandatory=True,
            )

    # ------------------------------------------------------------ the gates

    def _browser_ready_mapping(self, user: str = USER_A, extension=EXT_A, register=REGISTER_A):
        return _make_mapping(
            user,
            extension,
            sip_enabled=1,
            sip_username=register,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
        )

    def test_browser_mode_with_a_full_identity_is_allowed(self):
        self._browser_ready_mapping()
        state = access_state(self.user_a)
        self.assertTrue(state["allowed"])
        self.assertEqual(state["reason"], REASON_OK)
        self.assertEqual(state["state"], READY)
        self.assertEqual(state["sip_username"], REGISTER_A)
        self.assertTrue(state["sip_password_set"])

    def test_disabled_navatel_connection_blocks_registration(self):
        configure_settings(enabled=0, webrtc_enabled=1, websocket_url=WSS_URL, sip_domain=SIP_DOMAIN)
        self._browser_ready_mapping()
        state = access_state(self.user_a)
        self.assertEqual(state["reason"], REASON_SETTINGS_DISABLED)
        self.assertEqual(state["state"], DISABLED)
        self.assertFalse(state["allowed"])

    def test_disabled_webrtc_never_registers_anybody(self):
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            webrtc_enabled=0,
            websocket_url=WSS_URL,
        )
        self._browser_ready_mapping()
        state = access_state(self.user_a)
        self.assertEqual(state["reason"], REASON_WEBRTC_DISABLED)
        self.assertEqual(state["state"], DISABLED)
        self.assertFalse(state["allowed"])

    def test_incomplete_infrastructure_reports_not_configured(self):
        """The gates are checked in order, so an unusable infrastructure is reported first.

        The inconsistent state is written straight to the database on purpose: the form
        refuses to save WebRTC enabled without a SIP domain, and this test needs the state
        a misconfigured deployment could be left in.
        """
        self._browser_ready_mapping()
        frappe.db.set_single_value("Navatel Settings", "sip_domain", "")
        frappe.clear_document_cache("Navatel Settings", "Navatel Settings")
        state = access_state(self.user_a)
        self.assertEqual(state["reason"], REASON_CONFIG_INCOMPLETE)
        self.assertEqual(state["state"], NOT_CONFIGURED)
        self.assertFalse(state["allowed"])

    def test_a_user_without_a_mapping_never_registers(self):
        self._browser_ready_mapping(user=USER_A)
        state = access_state(self.user_c)
        self.assertEqual(state["reason"], REASON_NO_MAPPING)
        self.assertFalse(state["allowed"])

    def test_a_disabled_sip_account_never_registers(self):
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            sip_enabled=0,
            device_mode=DEVICE_BROWSER,
        )
        state = access_state(self.user_a)
        self.assertEqual(state["reason"], REASON_SIP_DISABLED)
        self.assertFalse(state["allowed"])

    def test_a_disabled_mapping_row_is_ignored_entirely(self):
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            sip_enabled=1,
            enabled=0,
            device_mode=DEVICE_BROWSER,
        )
        self.assertEqual(access_state(self.user_a)["reason"], REASON_NO_MAPPING)

    def test_an_ambiguous_identity_is_not_guessed(self):
        """Two usable mappings and no default: no identity, so no registration."""
        _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
            default_outgoing=0,
        )
        _make_mapping(
            self.user_a,
            EXT_C,
            sip_enabled=1,
            sip_username=REGISTER_B,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
            default_outgoing=0,
        )
        self.assertEqual(access_state(self.user_a)["reason"], REASON_NO_MAPPING)

    def test_the_server_never_reports_a_live_browser_state(self):
        """«در حال ثبت» و «ثبت شده» فقط در مرورگر دیده می‌شوند، نه در پاسخ سرور."""
        self._browser_ready_mapping()
        allowed = access_state(self.user_a)
        refused = access_state(self.user_c)
        self.assertEqual(allowed["state_code"], "ready")
        self.assertEqual(refused["state_code"], "not_configured")
        for state in (allowed, refused):
            self.assertNotIn(
                state["state"],
                (REGISTERING, REGISTERED, REGISTRATION_ERROR, MEDIA_ERROR),
            )

    # ----------------------------------------------------- identity of others

    def test_one_employee_can_never_resolve_another_identity(self):
        self._browser_ready_mapping(USER_A, EXT_A, REGISTER_A)
        _make_mapping(
            USER_B,
            EXT_B,
            sip_enabled=1,
            sip_username=REGISTER_B,
            sip_password=PASSWORD_B,
            device_mode=DEVICE_BROWSER,
        )
        state_a = access_state(self.user_a)
        self.assertEqual(state_a["sip_username"], REGISTER_A)
        blob = json.dumps(state_a)
        self.assertNotIn(REGISTER_B, blob)
        self.assertNotIn(EXT_B, blob)
        self.assertNotIn(PASSWORD_A, blob)

    def test_a_legacy_shared_register_name_is_never_a_fallback(self):
        """The deprecated global register name must not become anybody's identity."""
        legacy = "989120009999"
        frappe.db.set_single_value("Navatel Settings", "sip_username", legacy)
        frappe.clear_document_cache("Navatel Settings", "Navatel Settings")
        self._browser_ready_mapping(USER_A, EXT_A, REGISTER_A)

        config = effective_sip_config(self.user_c)
        self.assertIsNone(config.mapping)
        self.assertIsNone(config.sip_username)

        state = access_state(self.user_c)
        self.assertFalse(state["allowed"])
        self.assertEqual(state["reason"], REASON_NO_MAPPING)
        self.assertNotIn(legacy, json.dumps(state))

    # ----------------------------------------------------------- the settings

    def test_the_wss_address_and_sip_domain_are_the_navatel_values(self):
        meta = frappe.get_meta("Navatel Settings")
        self.assertEqual(meta.get_field("websocket_url").default, WSS_URL)
        self.assertEqual(meta.get_field("sip_domain").default, SIP_DOMAIN)
        self.assertEqual(meta.get_field("webrtc_enabled").default, "0")
        self.assertEqual(meta.get_field("ice_stun_server").default, None)
        self.assertEqual(meta.get_field("turn_server").default, None)
        self.assertEqual(meta.get_field("turn_password").fieldtype, "Password")

    def test_the_declared_codec_and_dtmf_follow_the_navatel_guide(self):
        meta = frappe.get_meta("Navatel Settings")
        codec = meta.get_field("webrtc_preferred_codec")
        self.assertEqual(codec.default, "g711 ulaw")
        self.assertEqual(set(codec.options.splitlines()), {"g711 ulaw", "G711 a-law", "opus"})
        dtmf = meta.get_field("dtmf_mode")
        self.assertEqual(dtmf.default, "SIP INFO")
        self.assertEqual(dtmf.options, "SIP INFO")

    def test_the_deprecated_websocket_fields_stay_hidden(self):
        meta = frappe.get_meta("Navatel Settings")
        for fieldname in ("websocket_port", "webrtc_sip_uri", "sip_username", "sip_password"):
            self.assertTrue(meta.get_field(fieldname).hidden, fieldname)

    def test_a_bad_wss_address_is_refused(self):
        for bad in ("https://voice.navaphone.com", "voice.navaphone.com", "wss://a b"):
            with self.assertRaises(frappe.ValidationError, msg=bad):
                validate_websocket_url(bad)
        for good in (WSS_URL, "ws://127.0.0.1:6061"):
            self.assertEqual(validate_websocket_url(good), good)
        self.assertEqual(validate_websocket_url(None), "")

    def test_webrtc_cannot_be_enabled_without_a_wss_address(self):
        with self.assertRaises(frappe.ValidationError):
            configure_settings(enabled=1, webrtc_enabled=1, websocket_url="")

    def test_saved_address_always_beats_the_documented_default(self):
        settings = frappe.get_single("Navatel Settings")
        self.assertEqual(effective_websocket_url(settings), WSS_URL)
        configured = configure_settings(
            enabled=1,
            webrtc_enabled=0,
            websocket_url="ws://127.0.0.1:6061",
            sip_domain=SIP_DOMAIN,
        )
        self.assertEqual(effective_websocket_url(configured), "ws://127.0.0.1:6061")
        # An empty field falls back to the Navatel default without writing to the database.
        emptied = configure_settings(enabled=1, webrtc_enabled=0, websocket_url="", sip_domain=SIP_DOMAIN)
        self.assertEqual(effective_websocket_url(emptied), WSS_URL)

    def test_client_configuration_carries_no_secret(self):
        settings = configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            webrtc_enabled=1,
            websocket_url=WSS_URL,
            turn_server="turn:navatel.test:3478",
            turn_username="turn-user",
            turn_password=TURN_PASSWORD,
        )
        config = client_config(settings)
        self.assertEqual(config["wss_url"], WSS_URL)
        self.assertEqual(config["sip_domain"], SIP_DOMAIN)
        self.assertEqual(config["transport"], "WSS")
        self.assertEqual(config["dtmf_mode"], "SIP INFO")
        self.assertEqual(config["preferred_codec"], "g711 ulaw")
        self.assertTrue(config["turn_configured"])
        self.assertFalse(config["stun_configured"])
        self.assertEqual(config["ice_server_count"], 1)
        self.assertNotIn(TURN_PASSWORD, json.dumps(config))
        self.assertNotIn("credential", json.dumps(config))

    def test_no_stun_or_turn_server_is_invented(self):
        """Navatel supplied neither, so the browser gets an empty ICE list."""
        _make_mapping(
            USER_A,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
        )
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            webrtc_enabled=1,
            websocket_url=WSS_URL,
            ice_stun_server="",
            turn_server="",
        )
        config = client_config()
        self.assertFalse(config["stun_configured"])
        self.assertFalse(config["turn_configured"])
        self.assertEqual(config["ice_server_count"], 0)
        self.assertEqual(credentials(self.user_a)["pc_config"], {"iceServers": []})


class TestNavatelWebRtcCredentials(_WebRtcTestCase):
    """The one POST that carries the SIP password. Everything else must stay clean."""

    def setUp(self):
        super().setUp()
        _make_mapping(
            USER_A,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
        )
        _make_mapping(
            USER_B,
            EXT_B,
            sip_enabled=1,
            sip_username=REGISTER_B,
            sip_password=PASSWORD_B,
            device_mode=DEVICE_BROWSER,
        )

    def test_a_user_receives_their_own_credentials_over_post(self):
        frappe.set_user(self.user_a)
        payload = get_my_softphone_credentials()
        self.assertEqual(payload["sip_username"], REGISTER_A)
        self.assertEqual(payload["sip_password"], PASSWORD_A)
        self.assertEqual(payload["sip_domain"], SIP_DOMAIN)
        self.assertEqual(payload["wss_url"], WSS_URL)
        self.assertEqual(payload["dtmf_mode"], "SIP INFO")
        self.assertEqual(payload["preferred_codec"], "g711 ulaw")
        self.assertIn("pc_config", payload)
        self.assertTrue(payload["register_expires"])

    def test_another_employees_credentials_are_unreachable(self):
        frappe.set_user(self.user_a)
        payload = get_my_softphone_credentials()
        self.assertNotIn(PASSWORD_B, json.dumps(payload))
        self.assertNotIn(REGISTER_B, json.dumps(payload))

        frappe.set_user(self.user_b)
        other = get_my_softphone_credentials()
        self.assertEqual(other["sip_password"], PASSWORD_B)
        self.assertNotIn(PASSWORD_A, json.dumps(other))

    def test_credentials_are_refused_for_an_ip_phone_user(self):
        _make_mapping(
            USER_C,
            EXT_C,
            sip_enabled=1,
            sip_username=REGISTER_C,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_IP_PHONE,
        )
        frappe.set_user(self.user_c)
        with self.assertRaises(frappe.ValidationError):
            get_my_softphone_credentials()

    def test_credentials_are_refused_without_a_mapping(self):
        frappe.set_user(self.user_c)
        with self.assertRaises(frappe.ValidationError):
            get_my_softphone_credentials()

    def test_credentials_are_refused_for_a_guest_session(self):
        frappe.set_user("Guest")
        with self.assertRaises(frappe.PermissionError):
            get_my_softphone_credentials()
        with self.assertRaises(frappe.PermissionError):
            get_my_softphone_state()

    def test_the_credentials_endpoint_is_post_only(self):
        allowed = frappe.allowed_http_methods_for_whitelisted_func
        methods = allowed.get(get_my_softphone_credentials) or allowed.get(
            getattr(get_my_softphone_credentials, "__wrapped__", None)
        )
        self.assertEqual(methods, ["POST"])

    def test_the_plain_function_that_returns_a_password_is_not_reachable_by_api(self):
        self.assertNotIn(credentials, frappe.whitelisted)
        self.assertNotIn(access_state, frappe.whitelisted)

    def test_the_state_endpoint_never_carries_the_password(self):
        frappe.set_user(self.user_a)
        state = get_my_softphone_state()
        self.assertTrue(state["allowed"])
        self.assertNotIn(PASSWORD_A, json.dumps(state))
        self.assertNotIn(PASSWORD_B, json.dumps(state))
        self.assertTrue(state["sip_password_set"])

    def test_fetching_a_credential_writes_nothing_to_a_log(self):
        frappe.set_user(self.user_a)
        with patch("frappe.log_error") as log_error:
            with patch("frappe.logger") as logger:
                get_my_softphone_state()
                get_my_softphone_credentials()
        log_error.assert_not_called()
        logger.assert_not_called()

    def test_fetching_a_credential_creates_no_audit_row(self):
        frappe.set_user(self.user_a)
        before = frappe.db.count("Navatel API Log", {"user": self.user_a})
        get_my_softphone_credentials()
        self.assertEqual(frappe.db.count("Navatel API Log", {"user": self.user_a}), before)

    def test_the_settings_document_never_holds_a_sip_password_plaintext(self):
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            webrtc_enabled=1,
            websocket_url=WSS_URL,
        )
        blob = json.dumps(frappe.get_single("Navatel Settings").as_dict())
        self.assertNotIn(PASSWORD_A, blob)
        self.assertNotIn(PASSWORD_B, blob)

    def test_turn_credentials_reach_only_the_credentials_response(self):
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            webrtc_enabled=1,
            websocket_url=WSS_URL,
            turn_server="turn:navatel.test:3478",
            turn_username="turn-user",
            turn_password=TURN_PASSWORD,
        )
        frappe.set_user(self.user_a)
        payload = get_my_softphone_credentials()
        servers = payload["pc_config"]["iceServers"]
        self.assertEqual(len(servers), 1)
        self.assertEqual(servers[0]["username"], "turn-user")
        self.assertEqual(servers[0]["credential"], TURN_PASSWORD)
        self.assertNotIn(TURN_PASSWORD, json.dumps(get_my_softphone_state()))
        self.assertNotIn(TURN_PASSWORD, json.dumps(client_config()))
        self.assertNotIn(TURN_PASSWORD, json.dumps(frappe.get_single("Navatel Settings").as_dict()))


class TestNavatelSoftphonePage(_WebRtcTestCase):
    """The page renders state. It never registers on load, and never prints a password."""

    def _context(self):
        return types.SimpleNamespace()

    def test_the_page_renders_the_state_without_any_password(self):
        _make_mapping(
            USER_A,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
        )
        frappe.set_user(self.user_a)
        context = self._context()
        navatel_softphone.get_context(context)
        self.assertEqual(context.title, "تلفن مرورگری نواتل")
        self.assertEqual(context.no_cache, 1)
        self.assertTrue(context.softphone["allowed"])
        self.assertNotIn(PASSWORD_A, json.dumps(context.softphone))
        self.assertEqual(len(context.session_states), len(WEBRTC_SESSION_CODES))

    def test_the_page_offers_the_full_state_vocabulary(self):
        expected = [
            DISABLED,
            NOT_CONFIGURED,
            READY,
            REGISTERING,
            REGISTERED,
            REGISTRATION_ERROR,
            MEDIA_ERROR,
        ]
        vocabulary = webrtc_session_vocabulary()
        self.assertEqual([row["state"] for row in vocabulary], expected)
        self.assertEqual([row["code"] for row in vocabulary], list(WEBRTC_SESSION_CODES))
        self.assertEqual(WEBRTC_SESSION_CODES["registered"], REGISTERED)
        self.assertEqual(WEBRTC_SESSION_CODES["media_error"], MEDIA_ERROR)

    def test_the_page_redirects_a_guest_to_the_login_form(self):
        frappe.set_user("Guest")
        with self.assertRaises(frappe.Redirect):
            navatel_softphone.get_context(self._context())
        self.assertTrue(frappe.local.flags.redirect_location.startswith("/login"))
        self.assertIn(navatel_softphone.ROUTE, frappe.local.flags.redirect_location)


class TestNavatelSoftphoneAssets(IntegrationTestCase):
    """The browser has to find JsSIP and the page controller. A missing file is silent."""

    def test_the_softphone_assets_exist_and_are_wired_together(self):
        import os

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(navatel_softphone.__file__)))
        bundle = os.path.join(app_root, "public", "js", "vendor", "jssip-3.13.8.min.js")
        script = os.path.join(app_root, "public", "js", "navatel_softphone.js")
        page = os.path.join(app_root, "www", "navatel_softphone.html")
        for path in (bundle, script, page):
            self.assertTrue(os.path.exists(path), path)
        self.assertGreater(os.path.getsize(bundle), 100_000)

        html = open(page, encoding="utf-8").read()
        self.assertIn("/assets/smartprocess_navatel/js/vendor/jssip-3.13.8.min.js", html)
        self.assertIn("/assets/smartprocess_navatel/js/navatel_softphone.js", html)

    def test_the_client_never_stores_or_prints_a_credential(self):
        import os

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(navatel_softphone.__file__)))
        source = open(
            os.path.join(app_root, "public", "js", "navatel_softphone.js"), encoding="utf-8"
        ).read()
        # Comments are allowed to name these APIs; executable lines are not.
        code = "\n".join(
            line for line in source.splitlines() if not line.strip().startswith("//")
        )
        for forbidden in (
            "localStorage",
            "sessionStorage",
            "indexedDB",
            "console.log",
            "console.error",
            "console.warn",
            "console.debug",
        ):
            self.assertNotIn(forbidden, code, forbidden)
        self.assertIn("JsSIP.debug.disable", code)
        self.assertIn('type: "POST"', code)


# ---------------------------------------------------------------------------
# The single browser phone: lifecycle, the call popup, the destinations it may
# dial, and the two shells it has to reach. Static structure is asserted where
# only a browser can prove runtime behaviour; the report says which is which.
# ---------------------------------------------------------------------------


def _app_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(navatel_softphone.__file__)))


def _client_source() -> str:
    with open(
        os.path.join(_app_root(), "public", "js", "navatel_softphone.js"), encoding="utf-8"
    ) as handle:
        return handle.read()


def _executable_lines() -> str:
    """The client without its comments: a comment may name an API, a line may not."""
    return "\n".join(
        line for line in _client_source().splitlines() if not line.strip().startswith("//")
    )


class TestNavatelBrowserPhoneLifecycle(_WebRtcTestCase):
    """One vocabulary, four words, and only the browser may report three of them."""

    def _ready(self):
        return _make_mapping(
            USER_A,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
        )

    def test_the_lifecycle_is_the_four_operator_facing_words(self):
        vocabulary = webrtc_lifecycle_vocabulary()
        self.assertEqual([row["state"] for row in vocabulary], [CONNECTING, AVAILABLE, DISCONNECTED, FAILED])
        self.assertEqual([row["code"] for row in vocabulary], ["connecting", "available", "disconnected", "error"])

    def test_an_eligible_user_starts_at_connecting(self):
        """The browser reports «آماده تماس» itself: the server cannot see a registration."""
        self._ready()
        state = access_state(self.user_a)
        self.assertTrue(state["allowed"])
        self.assertEqual(state["lifecycle"], CONNECTING)
        self.assertNotEqual(state["lifecycle"], AVAILABLE)

    def test_a_refusal_is_reported_as_an_error_not_as_connecting(self):
        self._ready()
        for configure, expected in (
            ({"enabled": 0, "webrtc_enabled": 1, "websocket_url": WSS_URL, "sip_domain": SIP_DOMAIN}, FAILED),
            ({"enabled": 1, "webrtc_enabled": 0, "websocket_url": WSS_URL}, FAILED),
        ):
            configure_settings(**configure)
            self.assertEqual(access_state(self.user_a)["lifecycle"], expected)

    def test_the_standalone_page_is_advertised_to_the_browser(self):
        self._ready()
        self.assertEqual(access_state(self.user_a)["standalone_route"], navatel_softphone.ROUTE)

    def test_diagnostics_are_offered_to_a_system_manager_only(self):
        self._ready()
        frappe.set_user("Administrator")
        self.assertTrue(get_my_softphone_state()["can_diagnose"])
        frappe.set_user(self.user_a)
        self.assertFalse(get_my_softphone_state()["can_diagnose"])

    def test_the_notification_setting_decides_whether_a_desktop_alert_is_offered(self):
        self._ready()
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            webrtc_enabled=1,
            websocket_url=WSS_URL,
            notify_incoming_calls=1,
        )
        self.assertTrue(access_state(self.user_a)["browser_notifications"])
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            webrtc_enabled=1,
            websocket_url=WSS_URL,
            notify_incoming_calls=0,
        )
        self.assertFalse(access_state(self.user_a)["browser_notifications"])


class _PopupCase(_WebRtcTestCase):
    """A browser-ready user, and the shared normalisation switched on explicitly."""

    # A real operator holds a Desk role: without it Frappe's Contact permission hook
    # hides every record and the popup would report «ناشناس» for a known caller.
    OPERATOR_ROLES = ("Sales User",)

    def setUp(self):
        super().setUp()
        configure_settings(
            enabled=1,
            api_enabled=1,
            api_token=API_TOKEN,
            admin_phone="989121234567",
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            sip_port=5060,
            sip_transport="TCP",
            webrtc_enabled=1,
            websocket_url=WSS_URL,
            phone_normalization_enabled=1,
            default_country_code="98",
        )
        self.mapping = _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
        )


class TestNavatelCallPopup(_PopupCase):
    """Who the popup says is calling, and what it refuses to guess."""

    CALLER = "989120001111"
    LOCAL = "09120001111"

    def _contact(self, phone="+989120001111", first_name="Navatel", last_name="Caller", clear=True):
        """One Contact holding ``phone`` on its own phone child row.

        ``clear`` forgets every other record that holds the same number first: a class
        level integration test runs inside a single transaction, so a Contact created by
        an earlier test in this class is still visible here. A test that asserts on one
        caller therefore starts from a phonebook holding only what it created.
        """
        if clear:
            self._clear_caller_records(phone)
        return frappe.get_doc(
            {
                "doctype": "Contact",
                "first_name": first_name,
                "last_name": last_name,
                "phone_nos": [{"phone": phone, "is_primary_phone": 1}],
            }
        ).insert(ignore_permissions=True)

    def _clear_caller_records(self, *phones):
        """Delete every Contact that holds one of ``phones``, in any shape."""
        keys = []
        for phone in phones:
            for key in lookup_keys(phone, phonebook.settings()["country"]):
                if key not in keys:
                    keys.append(key)
        names = set()
        for doctype, fieldname in (("Contact", "phone"), ("Contact", "mobile_no")):
            names.update(frappe.get_all(doctype, filters={fieldname: ["in", keys]}, pluck="name"))
        names.update(
            frappe.get_all("Contact Phone", filters={"phone": ["in", keys]}, pluck="parent")
        )
        for name in sorted(names):
            if frappe.db.exists("Contact", name):
                frappe.delete_doc("Contact", name, ignore_permissions=True, force=True)

    def test_the_popup_shows_the_local_number_and_keeps_the_sip_value_intact(self):
        frappe.set_user(self.user_a)
        caller = describe_incoming_caller(self.CALLER)
        self.assertEqual(caller["from_number"], self.CALLER)
        self.assertEqual(caller["from_number_display"], self.LOCAL)

    def test_one_match_names_the_caller(self):
        contact = self._contact()
        frappe.set_user(self.user_a)
        caller = describe_incoming_caller(self.CALLER)
        self.assertEqual(caller["caller_name"], contact.full_name)
        self.assertEqual(caller["reference_doctype"], "Contact")
        self.assertEqual(caller["reference_docname"], contact.name)
        self.assertFalse(caller["ambiguous"])

    def test_no_match_is_named_unknown_without_inventing_a_record(self):
        self._clear_caller_records(self.CALLER)
        frappe.set_user(self.user_a)
        caller = describe_incoming_caller(self.CALLER)
        self.assertEqual(caller["caller_name"], UNKNOWN_CALLER_SHORT)
        self.assertIsNone(caller["reference_doctype"])
        self.assertIsNone(caller["reference_docname"])
        self.assertFalse(caller["ambiguous"])

    def test_two_different_matches_are_reported_as_ambiguous_and_never_guessed(self):
        """Two unrelated people on one number: the popup names neither of them."""
        self._contact(first_name="Navatel First", last_name="Caller")
        second = self._contact(first_name="Navatel Second", last_name="Caller", clear=False)
        self.assertNotEqual(second.name, "")
        frappe.set_user(self.user_a)
        caller = describe_incoming_caller(self.CALLER)
        self.assertTrue(caller["ambiguous"])
        self.assertEqual(caller["caller_name"], UNKNOWN_CALLER_SHORT)
        self.assertIsNone(caller["reference_doctype"])
        self.assertIsNone(caller["reference_docname"])

    def test_one_record_found_twice_is_not_ambiguous(self):
        """One person reached through two of their own numbers is one party."""
        contact = self._contact()
        # The same number is also on an Address linked to this Contact: a second source
        # that describes the same counterparty, not a second one.
        frappe.get_doc(
            {
                "doctype": "Address",
                "address_title": "Navatel Caller",
                "address_line1": "Test Road",
                "city": "Test",
                "phone": "+989120001111",
                "links": [{"link_doctype": "Contact", "link_name": contact.name}],
            }
        ).insert(ignore_permissions=True, ignore_mandatory=True)
        frappe.set_user(self.user_a)
        caller = describe_incoming_caller(self.CALLER)
        self.assertFalse(caller["ambiguous"])
        self.assertEqual(caller["reference_docname"], contact.name)
        self.assertEqual(caller["reference_doctype"], "Contact")

    def test_a_record_the_operator_may_not_read_is_withheld(self):
        contact = self._contact()
        frappe.set_user(self.user_a)
        # The number really resolves to a Contact: what withholds it is the permission
        # check, not a failed lookup.
        self.assertEqual(phonebook.resolve(self.CALLER)["docname"], contact.name)
        with patch(
            "smartprocess_navatel.integrations.navatel.notify.caller_is_readable",
            return_value=False,
        ):
            caller = describe_incoming_caller(self.CALLER)
        self.assertEqual(caller["caller_name"], UNKNOWN_CALLER_SHORT)
        self.assertIsNone(caller["reference_doctype"])
        self.assertIsNone(caller["reference_docname"])

    def test_an_empty_caller_number_is_reported_as_unknown(self):
        frappe.set_user(self.user_a)
        for empty in (None, "", "   "):
            caller = describe_incoming_caller(empty)
            self.assertEqual(caller["caller_name"], UNKNOWN_CALLER_SHORT)
            self.assertEqual(caller["from_number"], "")
            self.assertEqual(caller["from_number_display"], "")

    def test_an_untrusted_caller_number_is_length_limited(self):
        frappe.set_user(self.user_a)
        caller = describe_incoming_caller("9" * 500)
        self.assertEqual(len(caller["from_number"]), 64)

    def test_the_popup_payload_never_carries_a_secret(self):
        self._contact()
        frappe.set_user(self.user_a)
        blob = json.dumps(describe_incoming_caller(self.CALLER), ensure_ascii=False)
        self.assertNotIn(PASSWORD_A, blob)
        self.assertNotIn(REGISTER_A, blob)
        self.assertNotIn("sip_password", blob)

    def test_a_guest_and_an_ineligible_user_are_both_refused(self):
        frappe.set_user("Guest")
        with self.assertRaises(frappe.PermissionError):
            describe_incoming_caller(self.CALLER)
        frappe.set_user(self.user_c)
        with self.assertRaises(frappe.ValidationError):
            describe_incoming_caller(self.CALLER)

    def test_looking_up_a_caller_writes_no_log(self):
        frappe.set_user(self.user_a)
        with patch("frappe.log_error") as log_error:
            with patch("frappe.logger") as logger:
                describe_incoming_caller(self.CALLER)
        log_error.assert_not_called()
        logger.assert_not_called()


class TestNavatelDialDestination(_PopupCase):
    """The destination the browser dials is the shared dial format, not a local rule."""

    NUMBER = "09120002222"
    CANONICAL = "989120002222"

    def _settings(self, dial_number_format=None):
        values = {
            "enabled": 1,
            "api_enabled": 1,
            "api_token": API_TOKEN,
            "admin_phone": "989121234567",
            "sip_enabled": 1,
            "sip_domain": SIP_DOMAIN,
            "sip_server_host": SIP_HOST,
            "webrtc_enabled": 1,
            "websocket_url": WSS_URL,
            "phone_normalization_enabled": 1,
            "default_country_code": "98",
        }
        if dial_number_format:
            values["dial_number_format"] = dial_number_format
        return configure_settings(**values)

    def test_a_local_number_becomes_the_canonical_navatel_destination(self):
        self._settings()
        frappe.set_user(self.user_a)
        target = get_dial_target(self.NUMBER)
        self.assertEqual(target["dial_target"], self.CANONICAL)
        self.assertEqual(target["sip_uri"], f"sip:{self.CANONICAL}@{SIP_DOMAIN}")
        self.assertTrue(target["changed"])

    def test_a_canonical_number_is_left_alone(self):
        self._settings()
        frappe.set_user(self.user_a)
        target = get_dial_target(self.CANONICAL)
        self.assertEqual(target["dial_target"], self.CANONICAL)
        self.assertFalse(target["changed"])

    def test_the_format_setting_decides_the_shape(self):
        self._settings(DIAL_FORMAT_E164)
        frappe.set_user(self.user_a)
        self.assertEqual(get_dial_target(self.NUMBER)["dial_target"], "+" + self.CANONICAL)
        # Navatel Settings is written as Administrator; only the dial is user-scoped.
        frappe.set_user("Administrator")
        self._settings(DIAL_FORMAT_AS_ENTERED)
        frappe.set_user(self.user_a)
        self.assertEqual(get_dial_target(self.NUMBER)["dial_target"], self.NUMBER)

    def test_the_browser_and_click_to_dial_shape_a_number_identically(self):
        """One helper, two callers: no Iran-specific rule lives inside the softphone."""
        for mode in (None, DIAL_FORMAT_E164, DIAL_FORMAT_AS_ENTERED):
            frappe.set_user("Administrator")
            self._settings(mode)
            frappe.set_user(self.user_a)
            expected = click_to_dial(self.NUMBER, execute=0)["payload"]["to"]
            target = get_dial_target(self.NUMBER)
            self.assertEqual(target["dial_target"], expected, mode)
            self.assertEqual(target["sip_uri"], f"sip:{expected}@{SIP_DOMAIN}", mode)

    def test_an_empty_destination_produces_no_sip_uri(self):
        self._settings()
        frappe.set_user(self.user_a)
        target = get_dial_target("")
        self.assertEqual(target["dial_target"], "")
        self.assertEqual(target["sip_uri"], "")

    def test_dialling_is_refused_for_a_guest_and_for_an_ineligible_user(self):
        self._settings()
        frappe.set_user("Guest")
        with self.assertRaises(frappe.PermissionError):
            get_dial_target(self.NUMBER)
        frappe.set_user(self.user_c)
        with self.assertRaises(frappe.ValidationError):
            get_dial_target(self.NUMBER)

    def test_the_dial_answer_carries_no_secret(self):
        self._settings()
        frappe.set_user(self.user_a)
        blob = json.dumps(get_dial_target(self.NUMBER))
        self.assertNotIn(PASSWORD_A, blob)
        self.assertNotIn(REGISTER_A, blob)
        self.assertNotIn(TURN_PASSWORD, blob)

    def test_the_helper_refuses_nothing_it_is_given_as_text(self):
        """The pure helper is a formatter: the endpoint, not this function, gates access."""
        self._settings()
        self.assertEqual(dial_target(None)["dial_target"], "")
        self.assertEqual(dial_target("  ")["dial_target"], "")


class TestNavatelShellInjection(IntegrationTestCase):
    """The phone reaches both single-page shells from this app, with no core edit."""

    def test_the_hooks_load_the_controller_into_desk_and_the_crm_shell(self):
        js = frappe.get_hooks("app_include_js") or []
        self.assertIn("/assets/smartprocess_navatel/js/vendor/jssip-3.13.8.min.js", js)
        self.assertIn("/assets/smartprocess_navatel/js/navatel_softphone.js", js)
        self.assertLess(js.index("/assets/smartprocess_navatel/js/vendor/jssip-3.13.8.min.js"), js.index("/assets/smartprocess_navatel/js/navatel_softphone.js"))
        self.assertIn(
            "smartprocess_navatel.integrations.navatel.renderers.NavatelAppShell",
            frappe.get_hooks("page_renderer") or [],
        )

    def test_the_referenced_assets_exist_in_the_app(self):
        for asset in renderers.PHONE_ASSETS:
            relative = asset.split("/assets/smartprocess_navatel/", 1)[1]
            self.assertTrue(os.path.exists(os.path.join(_app_root(), "public", relative)), asset)

    def test_the_renderer_claims_the_crm_shell_and_nothing_else(self):
        self.assertTrue(renderers.NavatelAppShell("crm").can_render())
        for other in ("login", "navatel_softphone", "crm-form", "api", "app", "desk", "assets"):
            self.assertFalse(renderers.NavatelAppShell(other).can_render(), other)

    def test_the_injection_appends_both_tags_once_just_before_the_body_ends(self):
        html = "<html><body><div id='app'></div></body></html>"
        injected = renderers.inject_phone(html)
        self.assertTrue(injected.endswith("</body></html>"))
        self.assertEqual(injected.count("</body>"), 1)
        for path in renderers.PHONE_ASSETS:
            self.assertEqual(injected.count(path), 1, path)
        self.assertLess(injected.index("jssip-"), injected.index("navatel_softphone.js"))
        self.assertIn("<div id='app'></div>", injected)

    def test_only_the_first_closing_body_tag_is_used(self):
        html = "<body>a</body><body>b</body>"
        injected = renderers.inject_phone(html)
        self.assertEqual(injected.count("</body>"), 2)
        self.assertLess(injected.index("navatel_softphone.js"), injected.index("</body>"))

    def test_a_shell_without_a_body_tag_is_served_unchanged(self):
        html = "<html><body>broken"
        self.assertEqual(renderers.inject_phone(html), html)

    def test_the_crm_shell_still_has_the_injection_point(self):
        """Guards against a CRM upgrade that moves or renames its own shell.

        If this fails, the phone is silently absent from the CRM shell, which is exactly
        the failure this app must never ship.
        """
        shell = renderers.crm_shell_path()
        self.assertTrue(os.path.exists(shell), shell)
        source = open(shell, encoding="utf-8").read()
        self.assertIn(renderers.CLOSING_BODY, source)
        self.assertIn("crm", renderers.CRM_SHELL_ROUTE)


class TestNavatelBrowserPhoneClient(IntegrationTestCase):
    """Structural guarantees of the one client file. Runtime proof is the browser test."""

    def test_one_controller_per_document_and_one_user_agent(self):
        code = _executable_lines()
        self.assertIn("if (window.NavatelBrowserPhone)", code)
        self.assertEqual(code.count("window.NavatelBrowserPhone ="), 1)
        self.assertEqual(code.count("new window.JsSIP.UA("), 1)
        # The UA is only built inside openSocket(), which only register() reaches.
        self.assertIn("function openSocket(", code)

    def test_a_browser_without_js_sip_never_builds_a_user_agent(self):
        code = _executable_lines()
        index = code.index("if (!window.JsSIP)")
        self.assertLess(index, code.index("new window.JsSIP.UA("))

    def test_duplicate_registration_across_tabs_is_prevented_by_a_role_lock(self):
        code = _executable_lines()
        # Whitespace only: the call is wrapped over two lines for readability.
        compact = re.sub(r"\s+", "", code)
        self.assertIn('navigator.locks.request(ROLE_LOCK,{mode:"exclusive"}', compact)
        self.assertIn("function startFollower()", code)
        self.assertIn("function startPrimary()", code)
        # A follower only ever forwards a command; it never calls register().
        follower = code[code.index("function startFollower()") : code.index("function register()")]
        self.assertNotIn("register()", follower)

    def test_a_reconnect_ramp_replaces_any_reconnect_storm(self):
        code = _executable_lines()
        self.assertIn("var BACKOFF_MS = [2000, 4000, 8000, 16000, 30000];", code)
        self.assertIn("var MAX_ATTEMPTS = 6;", code)
        self.assertIn("phone.attempt >= MAX_ATTEMPTS", code)

    def test_closing_the_document_stops_the_registration(self):
        code = _executable_lines()
        self.assertIn('window.addEventListener("pagehide", shutdown)', code)
        self.assertIn('window.addEventListener("beforeunload", shutdown)', code)
        self.assertIn("function shutdown()", code)

    def test_the_registration_status_is_the_server_vocabulary(self):
        code = _executable_lines()
        for code_name in (
            '"registering"',
            '"registered"',
            '"registration_error"',
            '"media_error"',
            '"ready"',
        ):
            self.assertIn(code_name, code, code_name)

    def test_a_failed_call_reads_the_sip_response_from_the_right_field(self):
        """JsSIP reports the SIP response as ``message``. ``response`` was the old bug."""
        code = _executable_lines()
        self.assertIn("message.status_code", code)
        self.assertNotIn("response.status_code", code)
        self.assertIn("reason_phrase", code)

    def test_a_failure_message_is_never_empty(self):
        code = _executable_lines()
        self.assertIn("دلیل نامشخص", code)
        for cause in ("User Denied Media Access", "WebRTC Error", "Not Found", "Busy", "SIP Failure Code"):
            self.assertIn(cause, code, cause)

    def test_the_known_causes_have_persian_wording(self):
        code = _executable_lines()
        for wording in (
            "دسترسی به میکروفون داده نشد",
            "برقراری رسانهٔ صوتی ناموفق بود",
            "مقصد مشغول است",
            "مقصد یافت نشد",
            "احراز هویت SIP رد شد",
        ):
            self.assertIn(wording, code, wording)

    def test_the_media_stream_is_cleaned_up_when_a_call_ends(self):
        code = _executable_lines()
        self.assertIn("srcObject = stream", code)
        self.assertIn("srcObject = null", code)
        self.assertIn('session.on("peerconnection"', code)
        self.assertIn("function teardownUa(explicit)", code)

    def test_a_blocked_autoplay_is_reported_and_retried_on_click(self):
        """Silence right after answering must be explained, not left to guesswork."""
        code = _executable_lines()
        self.assertIn("phone.audioBlocked = true;", code)
        self.assertIn('audio.addEventListener("playing"', code)
        self.assertIn("function armAudioResume(audio)", code)
        self.assertIn("برای شنیدن صدا روی همین صفحه کلیک کنید", code)

    def test_the_microphone_is_opened_by_js_sip_with_audio_only(self):
        code = _executable_lines()
        self.assertIn("var AUDIO_ONLY = { audio: true, video: false };", code)
        self.assertIn("mediaConstraints: AUDIO_ONLY", code)

    def test_no_stun_or_turn_server_is_invented_in_the_browser(self):
        code = _executable_lines()
        self.assertNotIn("stun:", code)
        self.assertNotIn("turn:", code)
        self.assertNotIn("iceServers: [{", code)
        self.assertIn('credentials.pc_config || { iceServers: [] }', code)

    def test_the_client_never_writes_business_data(self):
        """One provider call stays one CRM Call Log: the browser creates no record.

        The client may only ever call the four read/handshake methods below, so it
        cannot create a Call Log, a Timeline entry or any other document.
        """
        code = _executable_lines()
        called = set(re.findall(r'METHODS \+ "\.([a-z_]+)"', code))
        self.assertEqual(
            called,
            {
                "get_my_softphone_state",
                "get_my_softphone_credentials",
                "describe_incoming_caller",
                "get_dial_target",
            },
        )
        self.assertNotIn("/api/resource", code)

    def test_the_credential_is_fetched_over_post_and_never_stored(self):
        code = _executable_lines()
        self.assertIn('type: "POST"', code)
        self.assertIn('method: "POST"', code)
        self.assertIn("credentials.sip_password = \"\"", code)
        self.assertIn("config.password = \"\"", code)
        self.assertNotIn("sessionStorage", code)
        self.assertNotIn("localStorage", code)
        self.assertNotIn("indexedDB", code)

    def test_the_call_controls_are_a_single_popup_for_both_shells(self):
        code = _executable_lines()
        self.assertIn('"navatel-call-overlay"', code)
        self.assertIn('"تماس ورودی"', code)
        self.assertIn('"پاسخ"', code)
        self.assertIn('"رد تماس"', code)
        self.assertIn('"قطع تماس"', code)
        # The standalone page renders its own controls instead of a second popup.
        self.assertIn("var PAGE_MODE", code)

    def test_the_popup_is_rendered_with_text_nodes_only(self):
        code = _executable_lines()
        self.assertIn("textContent", code)
        self.assertNotIn("innerHTML", code)

    def test_a_desktop_notification_is_only_a_second_alert(self):
        code = _executable_lines()
        self.assertIn("document.hidden", code)
        self.assertIn("Notification.requestPermission", code)
        # The lock screen gets the number, never the customer name.
        notification = code[code.index("function notifyIncoming(") : code.index("function mountPageView()")]
        self.assertNotIn("caller.name", notification)


# ---------------------------------------------------------------------------
# Device-mode lifecycle. «روش استفاده از تلفن» decides who owns the extension, and a
# browser keeps a SIP registration for as long as its tab lives, so a mode change has to
# reach a tab that is already open. Two halves: the server publishes a token that changes
# with the decision, and the client acts on it. Structural assertions again — only a
# browser can prove the runtime behaviour, and the report says which half is which.
# ---------------------------------------------------------------------------


class TestNavatelDeviceModeLifecycle(_WebRtcTestCase):
    """The decision a live tab can see change, and the wake-up call it can act on."""

    def _browser_mapping(self):
        return _make_mapping(
            self.user_a,
            EXT_A,
            sip_enabled=1,
            sip_username=REGISTER_A,
            sip_password=PASSWORD_A,
            device_mode=DEVICE_BROWSER,
        )

    def _state(self):
        frappe.set_user(self.user_a)
        return access_state(self.user_a)

    def test_the_state_carries_a_token_and_the_check_interval(self):
        self._browser_mapping()
        state = self._state()
        self.assertEqual(state["state_check_seconds"], STATE_CHECK_SECONDS)
        self.assertGreater(state["state_check_seconds"], 0)
        # Short enough that a mode change cannot outlive a registration expiry unnoticed.
        self.assertLessEqual(state["state_check_seconds"], 60)
        self.assertRegex(state["state_token"], r"^[0-9a-f]{32}$")
        self.assertNotIn(PASSWORD_A, state["state_token"])
        self.assertNotIn(REGISTER_A, state["state_token"])

    def test_an_unchanged_decision_keeps_the_same_token(self):
        """A token that moved on every read would restart the phone on every check."""
        self._browser_mapping()
        self.assertEqual(self._state()["state_token"], self._state()["state_token"])

    def test_each_employee_has_their_own_token(self):
        self._browser_mapping()
        _make_mapping(
            self.user_b,
            EXT_B,
            sip_enabled=1,
            sip_username=REGISTER_B,
            sip_password=PASSWORD_B,
            device_mode=DEVICE_BROWSER,
        )
        frappe.set_user(self.user_a)
        token_a = access_state(self.user_a)["state_token"]
        frappe.set_user(self.user_b)
        self.assertNotEqual(token_a, access_state(self.user_b)["state_token"])

    def test_switching_back_to_an_ip_phone_changes_the_token_and_refuses(self):
        """The exact production case: WebRTC -> «تلفن IP» must not look unchanged."""
        row = self._browser_mapping()
        before = self._state()
        self.assertTrue(before["allowed"])
        self.assertEqual(before["device_mode"], DEVICE_BROWSER)

        frappe.set_user("Administrator")
        doc = frappe.get_doc(MAPPING, row.name)
        doc.device_mode = DEVICE_IP_PHONE
        doc.save(ignore_permissions=True)

        after = self._state()
        self.assertFalse(after["allowed"])
        self.assertEqual(after["reason"], REASON_DEVICE_IP_PHONE)
        self.assertEqual(after["device_mode"], DEVICE_IP_PHONE)
        self.assertNotEqual(before["state_token"], after["state_token"])
        self.assertEqual(after["lifecycle"], FAILED)

    def test_switching_back_to_webrtc_allows_the_browser_again(self):
        row = self._browser_mapping()
        frappe.set_user("Administrator")
        doc = frappe.get_doc(MAPPING, row.name)
        doc.device_mode = DEVICE_IP_PHONE
        doc.save(ignore_permissions=True)
        first = access_state(self.user_a)["state_token"]

        doc = frappe.get_doc(MAPPING, row.name)
        doc.device_mode = DEVICE_BROWSER
        doc.save(ignore_permissions=True)
        back = self._state()
        self.assertTrue(back["allowed"])
        self.assertEqual(back["lifecycle"], CONNECTING)
        self.assertNotEqual(first, back["state_token"])

    def test_a_rotated_password_changes_the_token(self):
        """The browser has to replace a registration that was built from the old secret."""
        row = self._browser_mapping()
        before = self._state()["state_token"]
        frappe.set_user("Administrator")
        doc = frappe.get_doc(MAPPING, row.name)
        doc.sip_password = "dummy-webrtc-secret-a-rotated"
        doc.save(ignore_permissions=True)
        self.assertNotEqual(before, access_state(self.user_a)["state_token"])

    def test_a_disabled_mapping_and_a_disabled_webrtc_switch_are_both_refusals(self):
        row = self._browser_mapping()
        before = self._state()["state_token"]
        frappe.set_user("Administrator")
        doc = frappe.get_doc(MAPPING, row.name)
        doc.enabled = 0
        doc.save(ignore_permissions=True)
        disabled = self._state()
        self.assertFalse(disabled["allowed"])
        self.assertEqual(disabled["reason"], REASON_NO_MAPPING)
        self.assertNotEqual(before, disabled["state_token"])

        frappe.set_user("Administrator")
        configure_settings(
            enabled=1,
            sip_enabled=1,
            sip_domain=SIP_DOMAIN,
            sip_server_host=SIP_HOST,
            webrtc_enabled=0,
            websocket_url=WSS_URL,
        )
        self.assertEqual(self._state()["reason"], REASON_WEBRTC_DISABLED)

    # The settings that feed the browser's SIP session. A token that moved for an
    # unrelated save would replace a registration for nothing.
    RELEVANT_SETTINGS: ClassVar[dict[str, int]] = {
        "enabled": 1,
        "sip_enabled": 1,
        "sip_domain": SIP_DOMAIN,
        "sip_server_host": SIP_HOST,
        "sip_port": 5060,
        "sip_transport": "TCP",
        "webrtc_enabled": 1,
        "websocket_url": WSS_URL,
    }

    def test_an_unrelated_settings_save_does_not_replace_a_registration(self):
        self._browser_mapping()
        before = self._state()["state_token"]
        frappe.set_user("Administrator")
        configure_settings(**{**self.RELEVANT_SETTINGS, "notify_incoming_calls": 0})
        self.assertEqual(before, access_state(self.user_a)["state_token"])

    def test_a_changed_session_setting_replaces_the_registration(self):
        self._browser_mapping()
        before = self._state()["state_token"]
        frappe.set_user("Administrator")
        moved = {**self.RELEVANT_SETTINGS, "websocket_url": "wss://voice2.navaphone.com:6061"}
        configure_settings(**moved)
        after = access_state(self.user_a)
        self.assertNotEqual(before, after["state_token"])
        self.assertEqual(after["config"]["wss_url"], moved["websocket_url"])

    def test_a_mapping_change_wakes_only_the_employee_whose_row_changed(self):
        row = self._browser_mapping()
        with patch.object(frappe, "publish_realtime") as publish:
            webrtc_softphone.notify_mapping_changed(frappe.get_doc(MAPPING, row.name))
        publish.assert_called_once()
        args, kwargs = publish.call_args
        self.assertEqual(args[0], webrtc_softphone.REALTIME_STATE_EVENT)
        self.assertEqual(kwargs.get("user"), self.user_a)
        self.assertEqual(kwargs.get("message"), {})
        self.assertTrue(kwargs.get("after_commit"))

    def test_a_settings_change_wakes_the_site_without_a_payload(self):
        with patch.object(frappe, "publish_realtime") as publish:
            webrtc_softphone.notify_settings_changed()
        args, kwargs = publish.call_args
        self.assertEqual(args[0], webrtc_softphone.REALTIME_STATE_EVENT)
        self.assertEqual(kwargs.get("message"), {})
        self.assertIsNone(kwargs.get("user"))

    def test_a_mapping_without_a_user_wakes_nobody(self):
        with patch.object(frappe, "publish_realtime") as publish:
            webrtc_softphone.notify_mapping_changed(frappe.get_doc({"doctype": MAPPING}))
        publish.assert_not_called()

    def test_a_failed_wake_up_call_never_breaks_a_save(self):
        with patch.object(frappe, "publish_realtime", side_effect=RuntimeError("no socket")):
            webrtc_softphone.notify_mapping_changed(frappe.get_doc({"doctype": MAPPING, "user": USER_A}))
            webrtc_softphone.notify_settings_changed()

    def test_the_wake_up_call_is_registered_in_hooks(self):
        events = frappe.get_hooks("doc_events") or {}
        module = "smartprocess_navatel.integrations.navatel.webrtc_softphone"
        self.assertIn(f"{module}.notify_mapping_changed", events.get(MAPPING, {}).get("on_update", []))
        self.assertIn(f"{module}.notify_mapping_changed", events.get(MAPPING, {}).get("on_trash", []))
        self.assertIn(f"{module}.notify_settings_changed", events.get("Navatel Settings", {}).get("on_update", []))

    def test_the_mode_change_reaches_the_self_service_page(self):
        """A user who switches to «تلفن IP» must see the browser phone disappear.

        Asserted through the page's own summary, not through ``save_my_phone``: the
        self-service save commits, which would step outside this test's transaction.
        """
        row = self._browser_mapping()
        frappe.set_user(self.user_a)
        self.assertTrue(selfservice.get_my_phone()["softphone"]["allowed"])

        frappe.set_user("Administrator")
        doc = frappe.get_doc(MAPPING, row.name)
        doc.device_mode = DEVICE_IP_PHONE
        doc.save(ignore_permissions=True)

        frappe.set_user(self.user_a)
        summary = selfservice.get_my_phone()
        self.assertFalse(summary["softphone"]["allowed"])
        self.assertEqual(summary["device_mode"], DEVICE_IP_PHONE)


class TestNavatelDeviceModeClient(IntegrationTestCase):
    """How the one client reacts to a decision that changed under a live registration."""

    def _slice(self, start: str, end: str) -> str:
        code = _executable_lines()
        return code[code.index(start) : code.index(end)]

    def test_the_server_answer_is_asked_again_and_not_inherited(self):
        code = _executable_lines()
        self.assertIn("function eligibleFromServer()", code)
        self.assertIn("function reconcile()", code)
        # Both the watch and the registration itself ask; neither trusts local memory.
        self.assertGreaterEqual(code.count("eligibleFromServer()"), 3)

    def test_a_refused_decision_drops_the_registration(self):
        code = _executable_lines()
        self.assertIn("function stopPhone()", code)
        self.assertIn("function applyStop()", code)
        self.assertIn("ua.unregister()", code)
        # reconcile() sends a refusal to stopPhone() before it can register anything.
        reconcile = self._slice("function reconcile()", "function stopPhone()")
        self.assertLess(reconcile.index("stopPhone();"), reconcile.index("register();"))
        # And a stopped phone never falls back into a registration attempt.
        stop = self._slice("function stopPhone()", "function restart()")
        self.assertNotIn("register()", stop)

    def test_the_role_lock_is_kept_by_a_refusal_and_released_only_on_unload(self):
        """Releasing the lock would let the next tab register again — the wrong outcome."""
        stop = self._slice("function applyStop()", "function restart()")
        self.assertIn("stopRegistered()", stop)
        self.assertNotIn("releaseRole", stop)
        shutdown = self._slice("function shutdown()", "function start()")
        self.assertIn("releaseRole", shutdown)

    def test_the_reconnect_timer_is_cancelled_when_the_decision_turns_negative(self):
        stop = self._slice("function stopPhone()", "function applyStop()")
        self.assertIn("clearReconnect();", stop)
        self.assertIn("phone.attempt = MAX_ATTEMPTS;", stop)
        # A retry unregisters and re-asks, so a retry cannot resurrect a stale identity.
        self.assertIn("unregister(false).then(register)", _executable_lines())

    def test_a_late_event_from_a_dead_user_agent_is_ignored(self):
        code = _executable_lines()
        self.assertIn("function live()", code)
        self.assertIn("ua === phone.ua && !phone.destroyed", code)
        self.assertGreaterEqual(code.count("if (!live())"), 4)

    def test_a_refused_tab_ignores_state_and_calls_from_another_tab(self):
        code = _executable_lines()
        self.assertIn("function stale(message)", code)
        self.assertIn("if (!phone.eligible || stale(message))", code)
        self.assertIn("token: token()", code)

    def test_a_refused_tab_declines_an_incoming_call_it_should_not_own(self):
        incoming = self._slice("function incomingCall(", "function callerNumber(")
        self.assertIn("if (!phone.eligible)", incoming)
        # A tab that no longer owns the extension declines the INVITE instead of showing
        # it, so the device that does own the call keeps it.
        self.assertIn('declineSession(session, 480, "Temporarily Unavailable")', incoming)
        # A second INVITE on a phone that is already on one call is answered «Busy Here».
        self.assertIn("declineSession(session, REJECT_STATUS_CODE, REJECT_REASON)", incoming)
        self.assertLess(
            incoming.index("if (!phone.eligible)"),
            incoming.index('declineSession(session, 480, "Temporarily Unavailable")'),
        )
        # A decline is silent on purpose: there is no popup here to report on.
        decline = self._slice("function declineSession(", "function hangupCall(")
        self.assertIn("session.terminate({ status_code: statusCode, reason_phrase: reason });", decline)
        self.assertNotIn("setFailure(", decline)
        self.assertNotIn("publish(", decline)

    def test_a_mode_change_during_a_call_waits_for_the_call_to_end(self):
        code = _executable_lines()
        self.assertIn("phone.renewalPending = true;", code)
        self.assertIn("renewal_pending: phone.renewalPending", code)
        self.assertIn("تغییر «روش استفاده از تلفن» پس از پایان این تماس اعمال می‌شود", code)
        # The teardown is applied from the call's own end, not from a timer.
        close = self._slice("function closeSession(", "function scheduleEndedDismiss()")
        self.assertIn("if (phone.renewalPending) {", close)
        self.assertIn("applyStop();", close)

    def test_the_watch_runs_on_a_timer_on_focus_and_on_a_server_push(self):
        code = _executable_lines()
        self.assertIn("window.setInterval(refreshState, checkInterval())", code)
        self.assertIn('document.addEventListener("visibilitychange", onVisible)', code)
        self.assertIn('window.addEventListener("focus", onVisible)', code)
        self.assertIn('window.addEventListener("online", onVisible)', code)
        self.assertIn("realtime.on(REALTIME_STATE_EVENT, refreshState)", code)
        # The timer is the guarantee, so a failed check must change nothing.
        self.assertIn("function refreshState()", code)
        self.assertIn("phone.boot && phone.boot.state_check_seconds", code)

    def test_the_document_sends_its_de_register_before_it_is_destroyed(self):
        code = _executable_lines()
        self.assertIn("function unregister(immediate)", code)
        shutdown = self._slice("function shutdown()", "function start()")
        self.assertIn("unregister(true)", shutdown)
        immediate = self._slice("if (immediate) {", "return new Promise(")
        # Sent now, then the socket may go: there is no time for an answer on unload.
        self.assertLess(immediate.index("ua.unregister();"), immediate.index("teardownUa(ua);"))

    def test_the_de_register_targets_only_this_tabs_own_contact(self):
        code = _executable_lines()
        self.assertIn('ua.once("unregistered", finish)', code)
        self.assertIn("UNREGISTER_GRACE_MS", code)

    def test_no_registration_is_built_for_an_ineligible_user(self):
        """«تلفن IP» must never produce a user agent, in this tab or a takeover tab."""
        register = self._slice("function register()", "function fetchCredentials()")
        self.assertIn("eligibleFromServer()", register)
        self.assertIn("applyStop();", register)
        self.assertLess(register.index("eligibleFromServer()"), register.index("fetchCredentials()"))
        # openSocket() is only reached through fetchCredentials(), which is only reached
        # after the server said yes.
        self.assertNotIn("openSocket(", register)

    def test_the_credential_is_cleared_when_the_document_is_gone(self):
        opening = self._slice("function openSocket(", "function bindUaEvents(")
        self.assertIn('credentials.sip_password = "";', opening)
        self.assertIn("if (phone.destroyed) {", opening)
        self.assertNotIn("localStorage", opening)
        self.assertNotIn("sessionStorage", opening)


class TestNavatelRejectButton(_WebRtcTestCase):
    """«رد تماس» on a live incoming call: the reply, the teardown, the phone after it.

    A browser is the only place this can be proven end to end, so what is asserted here
    is (a) the exact call the client makes, (b) that it is the call JsSIP 3.13.8 actually
    understands in the state the popup is rendered in, read out of the bundle we ship, and
    (c) that nothing on that path touches the registration. The report says which parts
    only live traffic can confirm.
    """

    def _slice(self, start: str, end: str) -> str:
        code = _executable_lines()
        return code[code.index(start) : code.index(end)]

    def _reject_flow(self) -> str:
        """rejectCall through the reply: the whole operator-initiated path."""
        return self._slice("function rejectCall()", "function sessionEnded(")

    def _bundle(self) -> str:
        with open(
            os.path.join(_app_root(), "public", "js", "vendor", "jssip-3.13.8.min.js"),
            encoding="utf-8",
        ) as handle:
            return handle.read()

    def test_the_vendored_js_sip_replies_to_a_waiting_invite_from_terminate(self):
        """The state the popup lives in, in the library we ship — not in the docs."""
        bundle = self._bundle()
        branch = bundle[bundle.index("case R.STATUS_WAITING_FOR_ANSWER:case R.STATUS_ANSWERED:{") :]
        branch = branch[: branch.index("case R.STATUS_WAITING_FOR_ACK")]
        # An incoming INVITE that has not been answered is replied to by terminate().
        self.assertIn("this._request.reply(a,p,o,h)", branch)
        # ...and the session is failed as *our* rejection, which is the fact the client
        # reads to tell a deliberate rejection apart from the caller hanging up.
        self.assertIn('this._failed("local",null,D.causes.REJECTED)', branch)
        # 480 is the library default, so a status code the PBX expects has to be passed.
        self.assertIn("a=a||480", branch)
        # A code outside 300–699 is refused before anything leaves the browser.
        self.assertIn("a<300||a>=700", branch)

    def test_the_reject_button_terminates_the_incoming_session_as_busy_here(self):
        code = _executable_lines()
        self.assertIn("var REJECT_STATUS_CODE = 486;", code)
        self.assertIn('var REJECT_REASON = "Busy Here";', code)
        self.assertIn("var REJECT_CONFIRM_MS =", code)

        flow = self._reject_flow()
        # The operator's own intent is recorded before the reply is sent, so the events
        # JsSIP is about to emit cannot be reported as the caller rejecting us.
        self.assertLess(
            flow.index("phone.rejected = session;"),
            flow.index("rejectSession(session, REJECT_STATUS_CODE, REJECT_REASON)"),
        )
        self.assertLess(
            flow.index("phone.rejecting = true;"),
            flow.index("rejectSession(session, REJECT_STATUS_CODE, REJECT_REASON)"),
        )
        # A second click is never a second reply: JsSIP raises on a dead session.
        self.assertIn("if (phone.rejecting) {", flow)
        # A reply that could not be sent keeps the session and the controls.
        self.assertIn("phone.rejected = null;", flow)
        self.assertIn("phone.rejecting = false;", flow)

        reply = self._slice("function rejectSession(", "function declineSession(")
        self.assertIn("session.terminate({ status_code: statusCode, reason_phrase: reason });", reply)
        self.assertIn("return true;", reply)
        self.assertIn("return false;", reply)

    def test_the_reject_control_is_only_offered_by_the_tab_that_owns_the_call(self):
        code = _executable_lines()
        overlay = self._slice("function overlayButtons(", "function renderOverlayStatus(")
        # Only an owned session gets SIP controls; a mirrored popup gets a link instead.
        self.assertIn("var owned = Boolean(state.session_owned);", overlay)
        self.assertIn("if (owned) {", overlay)
        self.assertIn('id: "reject"', overlay)
        self.assertIn('command("reject")', overlay)
        # The standalone page disables the same button for a session it does not hold.
        self.assertIn("el.reject.disabled = !state.session_owned;", code)
        # A command that arrives without the live session id is ignored.
        runner = self._slice("function runCommand(", "function answerCall(")
        self.assertLess(
            runner.index("if (sessionId && phone.sessionId && sessionId !== phone.sessionId)"),
            runner.index('name === "reject"'),
        )

    def test_rejecting_never_unregisters_the_browser_or_closes_the_socket(self):
        flow = self._reject_flow()
        for forbidden in (
            "unregister(",
            "teardownUa(",
            "stopPhone(",
            "releaseRole",
            "ua.stop(",
            "closeSocket(",
        ):
            self.assertNotIn(forbidden, flow, forbidden)
        # The reply never posts anything to Navatel either: the SIP INVITE is answered
        # on the wire that is already open.
        self.assertNotIn("fetch(", flow)
        self.assertNotIn("XMLHttpRequest", flow)

    def test_closing_a_rejected_call_leaves_the_registration_untouched(self):
        teardown = self._slice("function closeSession(", "function scheduleEndedDismiss(")
        self.assertIn("var rejected = phone.rejected === session;", teardown)
        self.assertIn("phone.session = null;", teardown)
        self.assertIn('phone.phase = "idle";', teardown)
        self.assertIn('publishCall(rejected ? "" : failure || "")', teardown)
        for forbidden in ("unregister(", "teardownUa(", "stopPhone(", "releaseRole"):
            self.assertNotIn(forbidden, teardown, forbidden)
        # The one stop that may follow a call is the decision that already turned
        # negative while the call was live, and it stays behind that guard.
        self.assertLess(
            teardown.index("if (phone.renewalPending) {"),
            teardown.index("applyStop();"),
        )

    def test_a_rejected_call_is_not_reported_as_a_failure_and_the_phone_takes_the_next(self):
        session = self._slice("function bindSession(", "function closeSession(")
        # A rejected session's ``failed`` event carries JsSIP's cause for an operator
        # rejection, which is not a fault and must not replace the card with an error.
        self.assertIn("if (phone.rejected !== session) {", session)
        # A new session starts from a clean decision, so the next call is unaffected.
        self.assertIn("phone.rejected = null;", session)
        self.assertIn("phone.rejecting = false;", session)
        self.assertIn("phone.session = session;", session)
        self.assertIn('session.on("confirmed"', session)
        # And the rejection is not left pending once JsSIP has confirmed it.
        self.assertIn("clearRejectTimer();", _executable_lines())

    def test_the_popup_waits_for_js_sip_before_it_claims_the_rejection(self):
        confirm = self._slice("function confirmRejection(", "function sessionEnded(")
        # JsSIP answers the question first: terminate() closes the session synchronously
        # and emits the event that runs closeSession, so this is checked before the timer.
        self.assertLess(
            confirm.index("if (sessionEnded(session) && phone.session === session)"),
            confirm.index("phone.rejectTimer = window.setTimeout("),
        )
        # A reply that is never acknowledged is reported instead of being hidden.
        self.assertIn("setFailure(", confirm)
        self.assertIn("phone.rejected = null;", confirm)

    def test_the_reject_button_is_not_rebuilt_while_the_pointer_is_on_it(self):
        overlay = self._slice("function overlayButtons(", "function renderOverlayStatus(")
        # publish() runs on the focus event that fires as the operator switches to this
        # tab; rebuilding the container there would destroy the node under the pointer.
        self.assertIn("var signature = spec", overlay)
        self.assertIn("if (signature !== ui.buttonIds) {", overlay)
        self.assertEqual(overlay.count("ui.buttons.textContent = \"\";"), 1)
        self.assertLess(
            overlay.index("if (signature !== ui.buttonIds) {"),
            overlay.index("ui.buttons.textContent = \"\";"),
        )
        # An unchanged set still gets its labels, in place.
        self.assertIn("var node = ui.buttons.children[index];", overlay)
        self.assertNotIn("outerHTML", overlay)
        self.assertNotIn("innerHTML", overlay)
