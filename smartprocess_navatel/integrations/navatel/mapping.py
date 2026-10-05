"""Map a Frappe User to a Navatel operator/extension.

Every employee owns an extension. Click-to-Call never borrows another employee's
number: when a user has no usable mapping, the caller is told to configure one.
A shared/queue extension is deliberately excluded from direct inbound routing.
"""

import frappe

MAPPING = "Navatel User Mapping"
SETTINGS = "Navatel Settings"

REASON_NONE = "none"
REASON_MULTIPLE = "multiple"
REASON_OK = "ok"

# Every field a consumer needs from a mapping row. The SIP password is deliberately
# absent: it is read server-side only, through ``sip.secret_for_user``.
MAPPING_FIELDS = (
    "name",
    "extension",
    "sip_username",
    "sip_enabled",
    "default_outgoing",
    "shared_extension",
    "sip_domain_override",
    "sip_server_host_override",
    "sip_port_override",
    "sip_transport_override",
    "sip_register_expires_override",
    "outbound_proxy_host_override",
    "outbound_proxy_port_override",
)


def mapping_rows(user: str) -> list[dict]:
    return frappe.get_all(
        MAPPING,
        filters={"user": user, "enabled": 1},
        fields=list(MAPPING_FIELDS),
        order_by="default_outgoing desc, modified desc",
    )


def usable_rows(user: str) -> list[dict]:
    return [row for row in mapping_rows(user) if (row.extension or "").strip()]


def resolve_user_from(user: str) -> tuple[str | None, str, dict | None]:
    """The extension this user must dial from. Strict: never another user's number.

    Returns ``(extension, reason, row)`` where reason is one of ``ok``, ``none``
    (no mapping) or ``multiple`` (several mappings and no default).
    """
    rows = usable_rows(user)
    if not rows:
        return None, REASON_NONE, None
    if len(rows) == 1:
        return rows[0]["extension"].strip(), REASON_OK, rows[0]
    default_row = next((row for row in rows if row.default_outgoing), None)
    if default_row:
        return default_row["extension"].strip(), REASON_OK, default_row
    return None, REASON_MULTIPLE, None


def identity_row(user: str) -> dict | None:
    """The single row that identifies this user's own SIP account, or None.

    A user with several usable mappings and no ``default_outgoing`` has no
    unambiguous identity, so None is returned instead of picking one.
    """
    _extension, reason, row = resolve_user_from(user)
    if reason != REASON_OK:
        return None
    return row


def resolve_from_number(user: str) -> str | None:
    """Legacy global fallback used by the diagnostic dry-run payload builder only.

    The CRM Click-to-Call path (``api.crm_call``) never calls this: a user without a
    mapping is refused instead of dialling from a shared operator number.
    """
    extension, reason, _row = resolve_user_from(user)
    if reason == REASON_OK:
        return extension
    return frappe.db.get_single_value(SETTINGS, "operator_from") or None


def user_for_extension(value: str | None) -> str | None:
    """Find the single employee a direct inbound call belongs to.

    A call is matched by the destination extension first, then by a per-user SIP
    register name, because Navatel may send either. Shared/queue extensions are
    skipped, and an ambiguous value (two owners) routes nowhere rather than to the
    wrong person.
    """
    key = (value or "").strip()
    if not key:
        return None
    owners = set(_owners({"extension": key}))
    owners.update(_owners({"sip_username": key, "sip_enabled": 1}))
    if len(owners) == 1:
        return owners.pop()
    if len(owners) > 1:
        # Never guess. Record a safe warning without any credential or full payload.
        _warn_ambiguous(key)
    return None


def _warn_ambiguous(key: str):
    import frappe

    frappe.log_error(
        title="Navatel routing: ambiguous extension ownership",
        message=(
            f"Extension/SIP username {key!r} is mapped to more than one enabled "
            "user, so the incoming call was stored without a notification."
        ),
    )


def is_shared_extension(extension: str | None) -> bool:
    if not extension:
        return False
    return bool(
        frappe.db.exists(MAPPING, {"extension": extension, "enabled": 1, "shared_extension": 1})
    )


def _owners(filters: dict) -> list[str]:
    return frappe.get_all(
        MAPPING,
        filters={**filters, "enabled": 1, "shared_extension": 0},
        pluck="user",
        distinct=True,
    )
