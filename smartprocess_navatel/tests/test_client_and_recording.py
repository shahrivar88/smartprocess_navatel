import json
import urllib.request
from unittest.mock import patch

from frappe.tests import UnitTestCase

from smartprocess_navatel.integrations.navatel.api import missing_fields
from smartprocess_navatel.integrations.navatel.client import (
    MAX_TIMEOUT_SECONDS,
    NavatelClient,
    _NoRedirect,
    click_to_dial_payload,
)
from smartprocess_navatel.integrations.navatel.endpoints import (
    ENDPOINT_PLACEHOLDERS,
    EndpointError,
    endpoint_problem,
    render_endpoint,
)
from smartprocess_navatel.integrations.navatel.readiness import config_state
from smartprocess_navatel.integrations.navatel.recording import (
    RecordingPathRejected,
    assert_safe_recording_path,
    assert_trusted_recording_path,
)
from smartprocess_navatel.integrations.navatel.sip import (
    EffectiveSip,
    missing_identity_fields,
)
from smartprocess_navatel.integrations.navatel.states import CONNECTED, DISABLED, NOT_CONFIGURED, READY
from smartprocess_navatel.integrations.navatel.webhook import (
    AUTH_MODE_APIKEY_HEADER,
    AUTH_MODE_AUTHORIZATION_HEADER,
    keys_match,
    provided_key,
)
from smartprocess_navatel.integrations.navatel.webrtc import phone_state, webrtc_state


class _Settings:
    enabled = 1
    webrtc_enabled = 0
    websocket_url = ""
    sip_domain = "voice.example"


class TestClientAndRecording(UnitTestCase):
    def test_click_payload(self):
        self.assertEqual(
            click_to_dial_payload("200", "+989121111111", "100"),
            {"from": "200", "to": "+989121111111", "admin": "100"},
        )

    def test_operation_requirements(self):
        base = {"api_base_url": "https://navaphone.com", "request_timeout": "20"}
        self.assertEqual(missing_fields("connectivity", base), [])
        self.assertIn("request_timeout", missing_fields("connectivity", {"api_base_url": "https://x"}))
        self.assertIn("tenant", missing_fields("cdr", {**base, "api_token": "t", "cdr_logs_endpoint": "/a"}))
        self.assertIn("cdr_logs_endpoint", missing_fields("cdr", {**base, "api_token": "t", "tenant": "x"}))
        self.assertNotIn("tenant", missing_fields("missed", {**base, "api_token": "t"}))
        self.assertIn("destination", missing_fields("dial", {**base, "api_token": "t"}))

    def test_request_uses_given_timeout_and_hides_every_secret(self):
        def fail(request, timeout=None):
            self.assertEqual(timeout, 7)
            self.assertEqual(request.get_header("Authorization"), "token-abc")
            raise TimeoutError("token-abc sip-xyz timed out")

        with patch(
            "smartprocess_navatel.integrations.navatel.client.urlopen_no_redirect", fail
        ):
            client = NavatelClient("https://example.test", timeout=7, token="token-abc", secrets=("sip-xyz",))
            result = client.request("GET", "/", auth=True)
        self.assertIsNone(result.status)
        self.assertNotIn("token-abc", result.error or "")
        self.assertNotIn("sip-xyz", result.error or "")

    def test_redirects_are_refused(self):
        self.assertIsNone(
            _NoRedirect().redirect_request(None, None, 302, "Found", {}, "http://169.254.169.254/")
        )

    def test_timeout_is_clamped(self):
        self.assertEqual(NavatelClient("https://x", timeout=10_000).timeout, MAX_TIMEOUT_SECONDS)
        self.assertEqual(NavatelClient("https://x", timeout=0).timeout, 1)

    def test_endpoint_rendering_fills_placeholders_and_dynamic_offset(self):
        allowed = ENDPOINT_PLACEHOLDERS["cdr_logs_endpoint"]
        template = "/cdr/api/v2/cdr/cdrLogs/{tenant}/{offset}"
        self.assertEqual(render_endpoint(template, allowed, tenant="nava.example", offset=0), "/cdr/api/v2/cdr/cdrLogs/nava.example/0")
        self.assertEqual(render_endpoint(template, allowed, tenant="nava.example", offset=150), "/cdr/api/v2/cdr/cdrLogs/nava.example/150")
        self.assertEqual(render_endpoint("/other/{offset}/{tenant}", allowed, tenant="t", offset=3), "/other/3/t")
        self.assertEqual(render_endpoint(template, allowed, tenant="a/b", offset=1), "/cdr/api/v2/cdr/cdrLogs/a%2Fb/1")
        with self.assertRaises(EndpointError):
            render_endpoint(template, allowed, tenant="", offset=0)
        with self.assertRaises(EndpointError):
            render_endpoint(template, allowed, tenant="t", offset=-1)

    def test_endpoint_problem_rejects_unsafe_templates(self):
        allowed = ENDPOINT_PLACEHOLDERS["missed_calls_endpoint"]
        self.assertIsNone(endpoint_problem("/api/v1/cdr/canceled/noanswer/cumulative/{offset}", allowed))
        for bad in ("", "https://evil.test/x", "//evil.test/x", "api/x", "/a b", "/x/{tenant}", "/x/{offset", "/../x"):
            self.assertIsNotNone(endpoint_problem(bad, allowed), bad)

    def test_recording_path_rejects_unsafe_values(self):
        self.assertEqual(assert_safe_recording_path("rec/a.wav"), "rec/a.wav")
        for bad in ("https://evil.test/a.wav", "/etc/passwd", "../a.wav", "a\\b", "a?b", ""):
            with self.assertRaises(RecordingPathRejected):
                assert_safe_recording_path(bad)
        with self.assertRaises(RecordingPathRejected):
            assert_trusted_recording_path("rec/a.wav", {"rec/other.wav"})

    def test_webrtc_is_never_connected_from_fields(self):
        settings = _Settings()
        self.assertEqual(webrtc_state(settings)[0], DISABLED)
        self.assertFalse(phone_state(settings)["registered"])
        settings.webrtc_enabled = 1
        self.assertEqual(webrtc_state(settings)[0], NOT_CONFIGURED)
        settings.websocket_url = "wss://voice.example/ws"
        self.assertEqual(webrtc_state(settings)[0], READY)
        # The SIP domain is part of the shared WebRTC infrastructure: a browser builds its
        # register URI from it, so a WSS address alone is not a usable configuration.
        settings.sip_domain = ""
        self.assertEqual(webrtc_state(settings)[0], NOT_CONFIGURED)
        settings.sip_domain = "voice.example"
        self.assertNotEqual(webrtc_state(settings)[0], CONNECTED)
        settings.enabled = 0
        self.assertEqual(config_state(settings, "webrtc_configuration_status")[0], DISABLED)

    def test_effective_sip_reports_identity_as_booleans_only(self):
        config = EffectiveSip(
            user="a@example.test",
            mapping="MAP-1",
            extension="990001",
            sip_enabled=True,
            sip_username="990001",
            sip_password="unit-secret",
        )
        self.assertTrue(config.complete)
        self.assertEqual(missing_identity_fields(config), [])
        self.assertTrue(config.as_dict()["sip_password_set"])
        self.assertNotIn("unit-secret", json.dumps(config.as_dict()))
        self.assertNotIn("unit-secret", repr(config))

    def test_missing_identity_fields_never_expose_a_value(self):
        config = EffectiveSip(user="a@example.test", sip_enabled=True)
        self.assertEqual(
            missing_identity_fields(config),
            ["اپراتور / داخلی نواتل", "نام کاربری SIP (SIP Username)", "رمز SIP (SIP Password)"],
        )
        self.assertEqual(missing_identity_fields(EffectiveSip(user="a@example.test", sip_enabled=False)), [])

    def test_webhook_key_compare_rejects_empty(self):
        self.assertFalse(keys_match("", "secret"))
        self.assertFalse(keys_match("secret", ""))
        self.assertTrue(keys_match("secret", "secret"))
        self.assertFalse(keys_match("secret", "other-secret-value"))

    def test_webhook_auth_mode_selects_header(self):
        headers = {"ApiKey": "k1", "Authorization": "Bearer k2"}
        self.assertEqual(provided_key(AUTH_MODE_APIKEY_HEADER, headers.get), "k1")
        self.assertEqual(provided_key(AUTH_MODE_AUTHORIZATION_HEADER, headers.get), "k2")
        self.assertEqual(provided_key(AUTH_MODE_AUTHORIZATION_HEADER, {"Authorization": "k3"}.get), "k3")
        self.assertEqual(provided_key(None, headers.get), "")
