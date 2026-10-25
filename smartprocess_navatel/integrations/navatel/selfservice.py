"""Self-service phone settings for the logged-in employee.

A normal user may only read and change their own mapping: extension, SIP register
name and SIP password. Shared secrets (API token, webhook key, admin credentials)
and other users' rows are never returned by these methods.

Every response reports the SIP password as a boolean. The value itself is only ever
read on the server, by the explicit feature that authenticates with it.
"""

import frappe
from frappe import _

from smartprocess_navatel.integrations.navatel.config import load_config
from smartprocess_navatel.integrations.navatel.mapping import (
    DEVICE_DEFAULT,
    DEVICE_MODES,
    MAPPING,
    REASON_MULTIPLE,
    REASON_NONE,
    REASON_OK,
    resolve_user_from,
)
from smartprocess_navatel.integrations.navatel.sip import (
    effective_sip_config,
    missing_identity_fields,
)

REASON_LABELS = {
    REASON_OK: "داخلی شما آماده است",
    REASON_NONE: "برای شما داخلی تنظیم نشده است",
    REASON_MULTIPLE: "چند داخلی ثبت شده و هیچ‌کدام پیش‌فرض نیست",
}

# SIP service values the employee needs in order to configure their own IP phone.
PHONE_FACING_SIP_FIELDS = (
    ("sip_domain", "دامنهٔ SIP (SIP Domain)"),
    ("sip_server_host", "سرور SIP (SIP Server)"),
    ("sip_port", "پورت SIP (SIP Port)"),
    ("sip_transport", "پروتکل انتقال (Transport)"),
    ("sip_register_expires", "مدت اعتبار ثبت (ثانیه)"),
)


@frappe.whitelist()
def get_my_phone() -> dict:
    """The current user's own telephony settings and integration readiness."""
    user = _current_user()
    row = _primary_mapping(user)
    config = load_config()
    extension, reason, _row = resolve_user_from(user)
    sip = effective_sip_config(user)
    return {
        "user": user,
        "has_mapping": bool(row),
        "row": row,
        "extension": (row or {}).get("extension") or "",
        "sip_username": (row or {}).get("sip_username") or "",
        "sip_enabled": bool((row or {}).get("sip_enabled")) if row else False,
        "sip_password_set": sip.has_password,
        "device_mode": (row or {}).get("device_mode") or DEVICE_DEFAULT,
        "device_modes": list(DEVICE_MODES),
        "default_outgoing": bool((row or {}).get("default_outgoing")) if row else False,
        "effective_extension": extension or "",
        "resolution": reason,
        "resolution_label": REASON_LABELS.get(reason, reason),
        "integration_enabled": bool(config.enabled and config.api_enabled),
        "dial_format_configured": bool(config.dial_number_format),
        "sip_missing_labels": missing_identity_fields(sip),
        "sip_service": _phone_facing_sip(sip),
        # Boolean-free summary of the browser softphone: the page only needs to know
        # whether to offer its link, and why not when it cannot.
        "softphone": _softphone_summary(user),
    }


@frappe.whitelist(methods=["POST"])
def save_my_phone(
    extension: str,
    sip_username: str | None = None,
    sip_enabled: int = 0,
    enabled: int = 1,
    sip_password: str | None = None,
    clear_sip_password: int = 0,
    device_mode: str | None = None,
) -> dict:
    """Create or update only the current user's own mapping.

    ``sip_password`` is written only when a real new value arrives, so saving the page
    without touching the field can never erase the stored password.
    """
    user = _current_user()
    extension = (extension or "").strip()
    if not extension or "://" in extension:
        frappe.throw(_("داخلی نواتل را وارد کنید"), frappe.ValidationError)

    row = _primary_mapping(user)
    if row:
        doc = frappe.get_doc(MAPPING, row["name"])
        _assert_own_mapping(doc, user)
    else:
        doc = frappe.get_doc(
            {
                "doctype": MAPPING,
                "user": user,
                "default_outgoing": 1,
            }
        )

    doc.user = user
    doc.shared_extension = 0
    doc.extension = extension
    doc.sip_username = (sip_username or "").strip() or None
    doc.sip_enabled = 1 if int(sip_enabled or 0) else 0
    doc.enabled = 1 if int(enabled or 0) else 0
    doc.device_mode = _device_mode(device_mode, doc.get("device_mode"))
    _apply_password(doc, sip_password, clear_sip_password)
    # The DocType grants write to System Manager only. This path writes the
    # caller's own row and the allowed fields above, nothing else.
    doc.save(ignore_permissions=True)
    return get_my_phone()


def _device_mode(requested: str | None, current: str | None) -> str:
    """Accept only a real device mode. An unknown or absent value changes nothing.

    A caller cannot switch a user onto a value this app does not support, so a
    simultaneous mode cannot be smuggled in through the self-service API.
    """
    value = (requested or "").strip()
    if not value:
        return (current or "").strip() or DEVICE_DEFAULT
    if value not in DEVICE_MODES:
        frappe.throw(
            _("«روش استفاده از تلفن» فقط می‌تواند یکی از این مقادیر باشد: {0}").format(
                "، ".join(DEVICE_MODES)
            ),
            frappe.ValidationError,
        )
    return value


@frappe.whitelist(methods=["POST"])
def disable_my_phone() -> dict:
    """Disable every mapping that belongs to the current user."""
    user = _current_user()
    for row in frappe.get_all(MAPPING, filters={"user": user, "enabled": 1}, pluck="name"):
        doc = frappe.get_doc(MAPPING, row)
        _assert_own_mapping(doc, user)
        doc.enabled = 0
        doc.default_outgoing = 0
        doc.save(ignore_permissions=True)
    return get_my_phone()


def _apply_password(doc, sip_password: str | None, clear_sip_password: int):
    """Never write a mask back, and never clear the password by accident.

    Frappe removes the stored secret when a Password field holds an empty value at
    save time, so an untouched or masked field must be left exactly as loaded.
    """
    if int(clear_sip_password or 0):
        doc.set("sip_password", None)
        return
    value = (sip_password or "").strip()
    if not value or set(value) == {"*"}:
        return
    doc.sip_password = value


def _primary_mapping(user: str) -> dict | None:
    rows = frappe.get_all(
        MAPPING,
        filters={"user": user, "enabled": 1},
        fields=["name", "extension", "sip_username", "sip_enabled", "device_mode", "default_outgoing"],
        order_by="default_outgoing desc, modified desc",
    )
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    return next((row for row in rows if row.default_outgoing), None)


def _softphone_summary(user: str) -> dict:
    """Whether the browser softphone link should be offered, and the reason either way.

    Imported here rather than at module import time so this page keeps working even if the
    optional WebRTC module cannot be imported.
    """
    try:
        from smartprocess_navatel.integrations.navatel.webrtc_softphone import access_state

        state = access_state(user)
        return {
            "allowed": state["allowed"],
            "state": state["state"],
            "reason": state["reason"],
            "reason_label": state["reason_label"],
        }
    except Exception:
        return {"allowed": False, "state": "", "reason": "", "reason_label": ""}


def _phone_facing_sip(sip) -> list[dict]:
    """Only the shared SIP values an employee needs for their own IP phone.

    Never contains a secret: the SIP password belongs to the employee's own mapping
    and is reported as a boolean elsewhere in the response.
    """
    if not sip.settings.get("sip_enabled"):
        return []
    return [
        {"label": label, "value": sip.settings.get(field)}
        for field, label in PHONE_FACING_SIP_FIELDS
        if sip.settings.get(field) not in (None, "")
    ]


def _assert_own_mapping(doc, user: str):
    """Refuse a write that is not the signed-in user's own mapping."""
    if (doc.user or "") != user:
        frappe.throw(_("فقط تنظیمات تلفن خودتان را می‌توانید تغییر دهید"), frappe.PermissionError)


def _current_user() -> str:
    if frappe.session.user == "Guest":
        frappe.throw(_("دسترسی مجاز نیست"), frappe.PermissionError)
    return frappe.session.user
