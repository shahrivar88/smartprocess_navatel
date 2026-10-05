"""Effective SIP configuration for one employee.

Three levels exist, and nothing is duplicated between them:

1. ``Navatel Settings`` — shared by the whole PBX: SIP server, port, transport,
   register expiry, outbound proxy and NAT policy, plus the WebRTC infrastructure
   (WSS, STUN, TURN).
2. ``Navatel User Mapping`` — identity that belongs to one employee only: extension,
   SIP register name, SIP password. Optional per-user overrides of the shared SIP
   defaults live here too; an empty override means «use the shared value».
3. Secrets — Password fields only. They are read on the server, reported as booleans,
   and never written to a log, an error or a client response.

Precedence: per-user override > shared default. Identity is never inherited, so a
user without a usable mapping resolves to nothing instead of another employee's
extension.
"""

from dataclasses import dataclass, field

import frappe

from smartprocess_navatel.integrations.navatel.mapping import MAPPING, SETTINGS, identity_row

SOURCE_SHARED = "shared"
SOURCE_USER = "user"

# Shared Navatel Settings fields that describe the SIP service itself. A user may
# override some of them, but the values stay company-wide by default.
SHARED_SIP_FIELDS = (
    "sip_enabled",
    "sip_domain",
    "sip_server_host",
    "sip_port",
    "sip_transport",
    "sip_register_expires",
    "outbound_proxy_enabled",
    "outbound_proxy_host",
    "outbound_proxy_port",
    "nat_enabled",
    "dtmf_mode",
    "use_srtp",
)

# Per-user override field on Navatel User Mapping -> shared field it replaces.
OVERRIDE_FIELDS = {
    "sip_domain_override": "sip_domain",
    "sip_server_host_override": "sip_server_host",
    "sip_port_override": "sip_port",
    "sip_transport_override": "sip_transport",
    "sip_register_expires_override": "sip_register_expires",
    "outbound_proxy_host_override": "outbound_proxy_host",
    "outbound_proxy_port_override": "outbound_proxy_port",
}

SHARED_SIP_TYPES = {
    "sip_enabled": bool,
    "sip_port": int,
    "sip_register_expires": int,
    "outbound_proxy_enabled": bool,
    "outbound_proxy_port": int,
    "nat_enabled": bool,
    "use_srtp": bool,
}


@dataclass
class EffectiveSip:
    """One employee's SIP view: their own identity plus the shared service values."""

    user: str
    mapping: str | None = None
    extension: str | None = None
    sip_enabled: bool = False
    sip_username: str | None = None
    sip_password: str = field(default="", repr=False)
    settings: dict = field(default_factory=dict)
    sources: dict = field(default_factory=dict)

    @property
    def has_password(self) -> bool:
        return bool(self.sip_password)

    @property
    def complete(self) -> bool:
        """True when enough identity exists to register this employee's device."""
        return bool(self.sip_enabled and self.extension and self.sip_username and self.sip_password)

    def as_dict(self) -> dict:
        """Client-safe view. The SIP password is reported as a boolean only."""
        return {
            "user": self.user,
            "mapping": self.mapping,
            "extension": self.extension,
            "sip_enabled": self.sip_enabled,
            "sip_username": self.sip_username,
            "sip_password_set": self.has_password,
            "settings": dict(self.settings),
            "sources": dict(self.sources),
            "complete": self.complete,
        }


def shared_sip_defaults() -> dict:
    """The company-wide SIP values. No per-user value is read here."""
    raw = frappe.db.get_singles_dict(SETTINGS)
    return {name: cast_shared(name, raw.get(name)) for name in SHARED_SIP_FIELDS}


def cast_shared(fieldname: str, value):
    """Return a shared SIP value with its real Python type (int or bool, not text)."""
    caster = SHARED_SIP_TYPES.get(fieldname)
    if caster is bool:
        return bool(int(value or 0))
    if caster is int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0
    return value


def effective_sip_config(user: str | None = None) -> EffectiveSip:
    """Merge the shared PBX defaults with one user's mapping.

    The user's own row is the only mapping read, so another employee's identity can
    never end up in this result.
    """
    user = user or frappe.session.user
    settings = shared_sip_defaults()
    sources = {name: SOURCE_SHARED for name in SHARED_SIP_FIELDS}
    row = identity_row(user)
    if not row:
        return EffectiveSip(user=user, settings=settings, sources=sources)

    for override, target in OVERRIDE_FIELDS.items():
        value = override_value(row, override)
        if value is not None:
            settings[target] = cast_shared(target, value)
            sources[target] = SOURCE_USER

    return EffectiveSip(
        user=user,
        mapping=row["name"],
        extension=row.get("extension"),
        sip_enabled=bool(row.get("sip_enabled")),
        sip_username=row.get("sip_username"),
        sip_password=secret_for_user(row["name"]),
        settings=settings,
        sources=sources,
    )


def override_value(row: dict, fieldname: str):
    """Return a per-user override, or None when the user did not set one.

    An empty Int column is stored as ``0``, and zero is never a meaningful SIP port or
    register expiry, so it means «use the shared value» exactly like an empty text field.
    """
    value = row.get(fieldname)
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if value in (0, "0"):
        return None
    return value


def secret_for_user(mapping_name: str | None) -> str:
    """Decrypt one mapping's SIP password on the server. Never returned to a client."""
    if not mapping_name:
        return ""
    from frappe.utils.password import get_decrypted_password

    return get_decrypted_password(MAPPING, mapping_name, "sip_password", raise_exception=False) or ""


def missing_identity_fields(config: EffectiveSip) -> list[str]:
    """Persian labels of what an enabled SIP account still needs. Never a secret value."""
    if not config.sip_enabled:
        return []
    missing = []
    if not config.extension:
        missing.append("اپراتور / داخلی نواتل")
    if not config.sip_username:
        missing.append("نام کاربری SIP (SIP Username)")
    if not config.has_password:
        missing.append("رمز SIP (SIP Password)")
    return missing
