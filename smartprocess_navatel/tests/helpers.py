import frappe

from smartprocess_navatel.integrations.navatel import phonebook
from smartprocess_navatel.integrations.navatel.endpoints import ENDPOINT_PLACEHOLDERS
from smartprocess_navatel.integrations.navatel.mapping import MAPPING
from smartprocess_navatel.integrations.navatel.phonebook import (
    DEFAULT_DISPLAY_MODE,
    DEFAULT_INTERNAL_DISPLAY_MODE,
    DEFAULT_MAX_MATCHES,
)
from smartprocess_navatel.integrations.navatel.normalization import DIAL_FORMAT_INTERNATIONAL_DIGITS
from smartprocess_navatel.integrations.navatel.webhook import AUTH_MODE_APIKEY_HEADER
from smartprocess_navatel.integrations.navatel.mapping import (
    DEFAULT_SURFACE_SCOPE,
    LEGACY_SURFACE_SCOPES,
    SURFACE_CRM,
)
from smartprocess_navatel.tests.guard import assert_test_environment

BASELINE = {
    "enabled": 0,
    "api_enabled": 0,
    "api_base_url": "https://api.example.test",
    "api_token": "",
    "tenant": "",
    "default_offset": 0,
    "admin_phone": "",
    "operator_from": "",
    "request_timeout": 20,
    "sip_enabled": 0,
    "sip_username": "",
    "sip_password": "",
    "outbound_proxy_enabled": 0,
    "webrtc_enabled": 0,
    "websocket_url": "",
    "turn_password": "",
    "webhook_enabled": 0,
    "webhook_auth_mode": AUTH_MODE_APIKEY_HEADER,
    "webhook_api_key": "",
    "crm_base_url": "",
    "notify_incoming_calls": 1,
    "cdr_reconciliation_enabled": 0,
    "recording_enabled": 0,
    "recording_base_url": "",
    # The central phonebook and the Call Log's «تماس مجدد». Written explicitly so no test
    # depends on the value a previous run left in the single, or on an upgrade default.
    "party_resolver_enabled": 1,
    "default_country_code": "98",
    "dial_number_format": DIAL_FORMAT_INTERNATIONAL_DIGITS,
    "external_party_display": DEFAULT_DISPLAY_MODE,
    "internal_party_display": DEFAULT_INTERNAL_DISPLAY_MODE,
    "phone_match_limit": DEFAULT_MAX_MATCHES,
    "call_log_callback_enabled": 1,
    "phone_field_allowlist": [],
}

# «نمایش و اعلان تماس» for a test run, written on every configure so no test inherits the
# choice a previous test made. The *spelling* is resolved against the site's own schema
# through ``surface_value``: a site that has not run the migration still offers the older
# option text, and writing a code there would be refused by Frappe's own Select check.
SURFACE_BASELINE = {
    "call_popup_scope": SURFACE_CRM,
    "dialer_scope": DEFAULT_SURFACE_SCOPE,
    "dial_actions_enabled": 1,
}
SURFACE_FIELDS = ("call_popup_scope", "dialer_scope")


def surface_value(fieldname: str, code: str):
    """The spelling this site's DocType accepts for a scope code, or None if it has none."""
    field = frappe.get_meta("Navatel Settings").get_field(fieldname)
    if not field:
        return None
    offered = [line.strip() for line in (field.options or "").splitlines() if line.strip()]
    if code in offered:
        return code
    return next((label for label, mapped in LEGACY_SURFACE_SCOPES.items() if mapped == code and label in offered), None)

# Fields whose current value must not leak from one test into the next: their JSON
# default is the shared PBX value, so the meta default is the correct reset target.
RESET_TO_META_DEFAULT = (
    "sip_domain",
    "sip_server_host",
    "sip_port",
    "sip_transport",
    "sip_register_expires",
    "outbound_proxy_host",
    "outbound_proxy_port",
    "websocket_port",
    "webrtc_sip_uri",
    "webrtc_preferred_codec",
    "dtmf_mode",
    "use_srtp",
    "ice_stun_server",
    "turn_server",
    "turn_username",
)


def configure_settings(**values):
    """Reset Navatel Settings inside the test transaction, then apply values."""
    assert_test_environment()
    settings = frappe.get_single("Navatel Settings")
    settings.update(BASELINE)
    for fieldname in (*ENDPOINT_PLACEHOLDERS, *RESET_TO_META_DEFAULT):
        settings.set(fieldname, settings.meta.get_field(fieldname).default)
    for fieldname, code in SURFACE_BASELINE.items():
        if fieldname in values:
            continue
        settings.set(fieldname, surface_value(fieldname, code) if fieldname in SURFACE_FIELDS else code)
    settings.update(values)
    settings.save()
    # The phonebook reads Settings once per request and caches the result on
    # ``frappe.local``, which outlives a single test. Drop it, so a test never resolves
    # a number against the values the previous test configured.
    phonebook.invalidate()
    return settings


def purge_test_users(*emails: str) -> None:
    """Delete test users for good, even after a mid-run commit made them permanent.

    The framework commits in ``IntegrationTestCase.setUpClass``, and app code commits
    during a run, so a user a test creates can outlive the test transaction. The
    framework then rolls the connection back after the class, which would only undo an
    uncommitted delete. Pending writes are discarded first, so only the delete is
    committed and nothing unrelated becomes permanent.
    """
    assert_test_environment()
    frappe.db.rollback()
    frappe.db.value_cache.clear()
    for email in emails:
        frappe.db.delete("Navatel API Log", {"user": email})
        frappe.db.delete(MAPPING, {"user": email})
        if frappe.db.exists("User", email):
            # ``User.on_trash`` clears roles, shares, To-Dos and user permissions.
            frappe.delete_doc("User", email, force=True, ignore_permissions=True)
    frappe.db.commit()


def require_crm_lead_insert(test_case):
    """Skip CRM Lead fixtures when CRM 1.89.1 cannot import ``tldextract``.

    Lead insert in this CRM version loads ``crm.domain_enrichment.crawler``, which
    imports ``tldextract``. The package is not part of this app. Do not pip-install
    it into a shared production backend just to make these tests pass.
    """
    try:
        import tldextract  # noqa: F401
    except ImportError:
        test_case.skipTest(
            "CRM Lead insert needs tldextract (CRM 1.89.1 environment gap)"
        )
