"""Read Navatel Settings once per operation. No account value has a default in code."""

from dataclasses import dataclass, field

from smartprocess_navatel.integrations.navatel.endpoints import ENDPOINT_PLACEHOLDERS

SETTINGS = "Navatel Settings"
SECRET_FIELDS = ("api_token", "webhook_api_key", "sip_password", "turn_password")


@dataclass
class NavatelConfig:
    enabled: bool
    api_enabled: bool
    api_base_url: str
    tenant: str
    default_offset: int
    admin_phone: str
    operator_from: str
    request_timeout: int
    phone_normalization_enabled: bool
    default_country_code: str
    dial_number_format: str
    recording_enabled: bool
    recording_base_url: str
    recording_storage_mode: str
    crm_base_url: str = ""
    notify_incoming_calls: bool = True
    cdr_reconciliation_enabled: bool = False
    cdr_reconciliation_lookback_hours: int = 24
    endpoints: dict = field(default_factory=dict)
    api_token: str = field(default="", repr=False)

    @property
    def api_active(self) -> bool:
        return self.enabled and self.api_enabled

    def values(self) -> dict:
        return {
            "api_base_url": self.api_base_url,
            "api_token": self.api_token,
            "tenant": self.tenant,
            "admin_phone": self.admin_phone,
            "request_timeout": str(self.request_timeout) if self.request_timeout > 0 else "",
            **self.endpoints,
        }


def load_config() -> NavatelConfig:
    """Read values directly so a mapped user can dial without read access to Settings."""
    import frappe

    raw = frappe.db.get_singles_dict(SETTINGS)
    return NavatelConfig(
        enabled=bool(int(raw.get("enabled") or 0)),
        api_enabled=bool(int(raw.get("api_enabled") or 0)),
        api_base_url=_text(raw.get("api_base_url")),
        tenant=_text(raw.get("tenant")),
        default_offset=max(0, int(raw.get("default_offset") or 0)),
        admin_phone=_text(raw.get("admin_phone")),
        operator_from=_text(raw.get("operator_from")),
        request_timeout=int(raw.get("request_timeout") or 0),
        phone_normalization_enabled=bool(int(raw.get("phone_normalization_enabled") or 0)),
        default_country_code=_text(raw.get("default_country_code")),
        dial_number_format=_text(raw.get("dial_number_format"))
        or frappe.get_meta(SETTINGS).get_field("dial_number_format").default,
        recording_enabled=bool(int(raw.get("recording_enabled") or 0)),
        recording_base_url=_text(raw.get("recording_base_url")),
        recording_storage_mode=_text(raw.get("recording_storage_mode")),
        crm_base_url=_text(raw.get("crm_base_url")),
        notify_incoming_calls=bool(int(raw.get("notify_incoming_calls") or 0)),
        cdr_reconciliation_enabled=bool(int(raw.get("cdr_reconciliation_enabled") or 0)),
        cdr_reconciliation_lookback_hours=_clamp_hours(raw.get("cdr_reconciliation_lookback_hours")),
        endpoints={name: _text(raw.get(name)) for name in ENDPOINT_PLACEHOLDERS},
        api_token=secret("api_token"),
    )


def secret(fieldname: str) -> str:
    from frappe.utils.password import get_decrypted_password

    return get_decrypted_password(SETTINGS, SETTINGS, fieldname, raise_exception=False) or ""


def all_secrets() -> tuple:
    return tuple(value for value in (secret(name) for name in SECRET_FIELDS) if value)


def _text(value) -> str:
    return str(value or "").strip()


def _clamp_hours(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 24
    return max(1, min(168, number))
