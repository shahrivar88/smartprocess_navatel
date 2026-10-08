"""Configuration readiness per status field. Filled fields give «آماده تست», never «متصل»."""

from smartprocess_navatel.integrations.navatel.states import DISABLED, NOT_CONFIGURED, READY, TESTED_STATES

PASSWORD_FIELDS = ("api_token", "webhook_api_key", "sip_password", "turn_password")
POSITIVE_INT_FIELDS = ("request_timeout", "sip_port", "websocket_port", "outbound_proxy_port", "sip_register_expires")

API_BASE = ("api_base_url", "request_timeout")
# Shared SIP service values only. Register name and password belong to a
# ``Navatel User Mapping`` row, so they are not part of a company-wide readiness rule.
SIP_BASE = (
    "sip_domain",
    "sip_server_host",
    "sip_port",
    "sip_transport",
    "sip_register_expires",
)

# status field -> (enable field, required fields)
STATUS_RULES = {
    "api_connectivity_status": ("api_enabled", API_BASE),
    "api_auth_status": ("api_enabled", (*API_BASE, "api_token", "tenant", "cdr_logs_endpoint")),
    "cdr_read_status": ("api_enabled", (*API_BASE, "api_token", "tenant", "cdr_logs_endpoint")),
    "missed_calls_status": ("api_enabled", (*API_BASE, "api_token", "missed_calls_endpoint")),
    "webhook_status": ("webhook_enabled", ("webhook_api_key", "webhook_auth_mode")),
    "sip_configuration_status": ("sip_enabled", SIP_BASE),
    # WebRTC needs shared infrastructure: the real WSS endpoint of the PBX and the SIP
    # domain every browser builds its register URI from. Per-employee SIP credentials
    # come from Navatel User Mapping and are not a global requirement.
    "webrtc_configuration_status": ("webrtc_enabled", ("websocket_url", "sip_domain")),
    "recording_status": (
        "recording_enabled",
        ("api_token", "recording_download_endpoint", "recording_storage_mode", "request_timeout"),
    ),
}


def required_fields(doc, status_field: str) -> tuple:
    _, fields = STATUS_RULES[status_field]
    if status_field == "sip_configuration_status" and _get(doc, "outbound_proxy_enabled"):
        fields = (*fields, "outbound_proxy_host", "outbound_proxy_port")
    if status_field == "recording_status" and not _get(doc, "recording_base_url"):
        fields = ("api_base_url", *fields)
    return fields


def missing_for(doc, status_field: str) -> list[str]:
    return [name for name in required_fields(doc, status_field) if not field_present(doc, name)]


def config_state(doc, status_field: str) -> tuple[str, list[str]]:
    enable_field, _ = STATUS_RULES[status_field]
    if not _get(doc, "enabled") or not _get(doc, enable_field):
        return DISABLED, []
    missing = missing_for(doc, status_field)
    if missing:
        return NOT_CONFIGURED, missing
    return READY, []


def refresh_statuses(doc, before=None):
    """Keep a tested state only while its inputs are unchanged."""
    for status_field in STATUS_RULES:
        state, _ = config_state(doc, status_field)
        current = _get(doc, status_field)
        watched = (STATUS_RULES[status_field][0], "enabled", *required_fields(doc, status_field))
        if state == READY and current in TESTED_STATES and not _changed(doc, before, watched):
            continue
        doc.set(status_field, state)


def field_present(doc, fieldname: str) -> bool:
    if fieldname in PASSWORD_FIELDS:
        return password_present(doc, fieldname)
    value = _get(doc, fieldname)
    if fieldname in POSITIVE_INT_FIELDS:
        try:
            return int(value or 0) > 0
        except (TypeError, ValueError):
            return False
    return bool(str(value or "").strip())


def password_present(doc, fieldname: str) -> bool:
    value = _get(doc, fieldname)
    if not value:
        return False
    if set(str(value)) != {"*"}:
        return True
    getter = getattr(doc, "get_password", None)
    if getter is None:
        return False
    return bool(getter(fieldname, raise_exception=False))


def _changed(doc, before, fields) -> bool:
    if before is None:
        return False
    for name in fields:
        if name in PASSWORD_FIELDS:
            value = _get(doc, name)
            if value and set(str(value)) != {"*"}:
                return True
            if bool(value) != bool(_get(before, name)):
                return True
            continue
        if str(_get(doc, name) or "") != str(_get(before, name) or ""):
            return True
    return False


def _get(doc, fieldname: str):
    getter = getattr(doc, "get", None)
    if callable(getter):
        return getter(fieldname)
    return getattr(doc, fieldname, None)
