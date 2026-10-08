"""Map a Frappe User to a Navatel operator/extension.

Every employee owns an extension. Click-to-Call never borrows another employee's
number: when a user has no usable mapping, the caller is told to configure one.
A shared/queue extension is deliberately excluded from direct inbound routing.
"""

import frappe

MAPPING = "Navatel User Mapping"
SETTINGS = "Navatel Settings"

# Per-user device mode. This module is the single source of truth for these values:
# every other module imports them from here and none re-declares the strings.
# «تلفن IP» keeps today's behaviour, so a row that predates this field (an empty value)
# still means an IP phone.
DEVICE_IP_PHONE = "تلفن IP"
DEVICE_BROWSER = "کامپیوتر / WebRTC"
# Deliberately absent: a simultaneous mode. Navatel has not confirmed whether one SIP
# username may be registered by the desk phone and a browser at the same time, nor how an
# incoming call is forked between them. Until that is verified, «هر دو» must not exist.
DEVICE_MODES = (DEVICE_IP_PHONE, DEVICE_BROWSER)
DEVICE_DEFAULT = DEVICE_IP_PHONE

# «نمایش و اعلان تماس» — where a call surface is allowed to appear. It belongs beside the
# device modes because it answers the same kind of question: not «how does this user call»
# but «where does this surface live».
#
# The stored value is a stable ASCII code, never the Persian label. A label is
# presentation: renaming one must never rewrite what a saved row means, and a site's row
# must keep working when the wording changes. The four codes are shared by the incoming
# notice and the floating dialer, because «which shell may show this surface» is one
# question asked about two surfaces.
SURFACE_BOTH = "navatel_both"
SURFACE_CRM = "navatel_crm"
SURFACE_ERPNEXT = "navatel_erpnext"
SURFACE_OFF = "navatel_off"
SURFACE_SCOPES = (SURFACE_BOTH, SURFACE_CRM, SURFACE_ERPNEXT, SURFACE_OFF)

# The default a site adopts when the setting is saved without a choice, and the value the
# migration writes for a row that never had one. It is deliberately equal to the DocType
# field default, so «what the form offers» and «what a saved row means» are one answer.
DEFAULT_SURFACE_SCOPE = SURFACE_BOTH

# What an *empty* value is read as: the same answer the form offers, the migration writes
# and the released app behaved as. Before «نمایش و اعلان تماس» existed the popup was
# published to the employee's whole browser session and the floating dialer was loaded in
# Desk and CRM alike, so an empty row must keep every surface it already had — it must not
# be read as a quieter scope that silently removes a working surface from one shell. It is
# also what a value this build does not recognise is read as: a display preference must
# never be able to silence a surface, and an operator's explicit choice is stored as a code
# that passes through untouched. Sites reach it by saving the setting, and the patch that
# ships with this change writes it for a row that never had one.
FALLBACK_SURFACE_SCOPE = SURFACE_BOTH

# The labels these settings are shown with. Kept here so the DocType options, this text and
# the app's own translation file are written once each and cannot drift apart.
SURFACE_LABELS = {
    SURFACE_BOTH: "در CRM و ERPNext",
    SURFACE_CRM: "فقط CRM",
    SURFACE_ERPNEXT: "فقط ERPNext",
    SURFACE_OFF: "غیرفعال",
}

# What an earlier version of this app stored: the Persian option text itself. Read as the
# code it meant, so a row written before this change keeps behaving the same way, and
# rewritten to the code by the patch that ships with the same change.
LEGACY_SURFACE_SCOPES = {
    "فقط CRM": SURFACE_CRM,
    "کل ERPNext / Frappe": SURFACE_BOTH,
}

# The shells a surface can live in. CRM is Frappe CRM (/crm); ERPNext is Frappe Desk
# (/app). A page that is neither — the standalone softphone view — is «other».
SHELL_CRM = "crm"
SHELL_ERPNEXT = "erpnext"
SHELL_OTHER = "other"


def normalize_surface_scope(value) -> str:
    """The stable code a stored surface value means.

    Accepts the codes, the legacy option text and an empty value, so a caller never has to
    know whether the row predates this change. Anything unrecognised answers with
    ``FALLBACK_SURFACE_SCOPE`` instead of raising: a display preference must not be able to
    stop a page from loading, and an empty row must keep meaning what it meant before.
    """
    text = "" if value is None else str(value).strip()
    if text in SURFACE_SCOPES:
        return text
    return LEGACY_SURFACE_SCOPES.get(text, FALLBACK_SURFACE_SCOPE)


def surface_allows(scope: str, shell: str) -> bool:
    """May a surface with this scope appear in this shell?

    Pure on purpose: the same rule is mirrored in the browser (``navatel_call_actions.js``
    and ``navatel_dialer.js``), and this is the server-side statement of it that the tests
    check. ``SURFACE_BOTH`` therefore means CRM *and* ERPNext — never «any page at all».
    """
    code = normalize_surface_scope(scope)
    if code == SURFACE_OFF:
        return False
    if code == SURFACE_BOTH:
        return True
    if code == SURFACE_CRM:
        return shell == SHELL_CRM
    if code == SURFACE_ERPNEXT:
        return shell == SHELL_ERPNEXT
    return False

REASON_NONE = "none"
REASON_MULTIPLE = "multiple"
REASON_OK = "ok"

# Every field a consumer needs from a mapping row. The SIP password is deliberately
# absent: it is read server-side only, through ``sip.secret_for_user``.
MAPPING_FIELDS = (
    "name",
    "extension",
    "display_name",
    "sip_username",
    "sip_enabled",
    "device_mode",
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

    The comparison is canonical: an extension stored as ``98912…`` is found by a call
    that reports ``+98912…``, ``0912…`` or ``0098912…``. Plain string equality would
    miss those, and the employee's popup would never open.
    """
    key = (value or "").strip()
    if not key:
        return None
    owners = set(_owners("extension", key))
    owners.update(_owners("sip_username", key, extra={"sip_enabled": 1}))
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


def device_mode_for_user(user: str | None) -> str:
    """The device mode this user's own mapping declares.

    A user who cannot be identified unambiguously falls back to ``DEVICE_DEFAULT``,
    which is the behaviour a row predating the field already had.
    """
    if not user:
        return DEVICE_DEFAULT
    row = identity_row(user)
    if not row:
        return DEVICE_DEFAULT
    return (row.get("device_mode") or "").strip() or DEVICE_DEFAULT


def uses_browser_phone(user: str | None) -> bool:
    return device_mode_for_user(user) == DEVICE_BROWSER


def _owners(fieldname: str, key: str, extra: dict | None = None) -> list[str]:
    """Enabled, non-shared owners whose stored value is the same identity as ``key``.

    The comparison is canonical, through the phonebook's alias set, so the same number
    written two ways is one identity — an extension stored as ``0098912…``, or with
    spaces, is still found by a call that reports ``+98912…``. Only aliases of that one
    number are compared, so this widens the match to the same identity and never to a
    different one. A value that really belongs to two employees therefore stays
    ambiguous and still routes nowhere.
    """
    # Imported here, not at module level: ``phonebook`` reads ``MAPPING`` from this
    # module, so a top-level import would be circular.
    from smartprocess_navatel.integrations.navatel.phonebook import identity_aliases, internal_owner_rows

    wanted = set(identity_aliases(key))
    if not wanted:
        return []

    owners: list[str] = []
    for row in internal_owner_rows():
        if extra and any(row.get(name) != value for name, value in extra.items()):
            continue
        stored = str(row.get(fieldname) or "").strip()
        if not stored or not (wanted & set(identity_aliases(stored))):
            continue
        user = row.get("user")
        if user and user not in owners:
            owners.append(user)
    return owners
