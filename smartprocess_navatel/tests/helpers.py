import frappe

from smartprocess_navatel.integrations.navatel.endpoints import ENDPOINT_PLACEHOLDERS
from smartprocess_navatel.integrations.navatel.webhook import AUTH_MODE_APIKEY_HEADER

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
}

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
    "ice_stun_server",
    "turn_server",
    "turn_username",
)


def configure_settings(**values):
    """Reset Navatel Settings inside the test transaction, then apply values."""
    settings = frappe.get_single("Navatel Settings")
    settings.update(BASELINE)
    for fieldname in (*ENDPOINT_PLACEHOLDERS, *RESET_TO_META_DEFAULT):
        settings.set(fieldname, settings.meta.get_field(fieldname).default)
    settings.update(values)
    settings.save()
    return settings
