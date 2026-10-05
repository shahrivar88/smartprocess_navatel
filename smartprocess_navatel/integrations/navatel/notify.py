"""Route an incoming Navatel call to the mapped employee and notify only that user.

Three channels are used, all standard:
- ``frappe.publish_realtime("navatel_incoming_call", user=<the one employee>)`` opens
  the popup. The CRM Form Script shipped by this app listens for it while a Lead, Deal,
  Contact or Organization form is open; see ``form_scripts`` for that limitation.
- ``frappe.publish_realtime("navatel_call_update", user=<the same employee>)`` carries
  answer/hangup. The same Form Script updates (or closes) the popup it already opened,
  so a second popup is never created for one call.
- A native ``CRM Notification`` row for every routed incoming call. The CRM shell shows
  it in its own notifications panel, whose ``crm_notification`` realtime listener is
  mounted on every page. It links to the caller's Lead/Deal when there is one and to the
  CRM Call Log otherwise, so the panel reacts on all pages without any core edit.

Everything is user-scoped. There is no room broadcast, no fallback to Administrator and
no fallback to the shared ``operator_from`` number: an unmapped, shared or ambiguous
extension simply gets no notification, and the call is still stored.
"""

import frappe

from smartprocess_navatel.integrations.navatel.events import crm_direction, crm_status
from smartprocess_navatel.integrations.navatel.mapping import user_for_extension
from smartprocess_navatel.integrations.navatel.normalization import (
    format_for_display,
    match_candidates,
    normalize_phone,
)

REALTIME_POPUP_EVENT = "navatel_incoming_call"
REALTIME_UPDATE_EVENT = "navatel_call_update"
# Backward-compatible alias: the popup event is the name the Form Script binds first.
REALTIME_EVENT = REALTIME_POPUP_EVENT
NOTIFICATION_TYPE = "Assignment"
LINKABLE_DOCTYPES = {"CRM Lead", "CRM Deal"}
UNKNOWN_CALLER = "شماره ناشناس"


def resolve_target(event, payload: dict | None = None) -> tuple[str | None, str | None]:
    """Resolve the single employee who owns the destination extension.

    Returns ``(user, matched_value)`` or ``(None, None)``. Shared, disabled and
    ambiguous mappings are all resolved to None by ``user_for_extension``.
    """
    for candidate in extension_candidates(event, payload or {}):
        user = user_for_extension(candidate)
        if user:
            return user, candidate
    return None, None


def notify_incoming_call(
    event,
    call_log: str | None,
    payload: dict | None = None,
    target_user: str | None = None,
    extension: str | None = None,
    direction: str | None = None,
):
    """Publish the user-scoped realtime event. Returns the notified user or None.

    ``direction`` lets an answer/hangup callback that omits ``callType`` inherit the
    direction already stored on the Call Log, so the update still reaches the popup.
    """
    if crm_direction(direction or event.direction) != "Incoming":
        return None
    if not _notifications_enabled():
        return None

    kind = (event.event_type or "").lower()
    if kind not in {"ringing", "answer", "hangup"}:
        return None

    user = target_user
    matched = extension
    if not user:
        user, matched = resolve_target(event, payload)
    if not user:
        # An update callback without a destination inherits the routing already
        # stored on the Call Log, so it can still reach the popup.
        user = _stored_user(call_log)
    if not user:
        return None

    source = event.source or _stored_from(call_log)
    caller = match_caller(source)
    message = build_message(event, call_log, caller, matched, source=source)

    if kind == "ringing":
        frappe.publish_realtime(
            REALTIME_POPUP_EVENT, message=message, user=user, after_commit=True
        )
        create_crm_notification(user, caller, message, call_log=call_log)
    else:
        # answer / hangup must reach the popup already on screen, not open a new one.
        frappe.publish_realtime(
            REALTIME_UPDATE_EVENT, message=message, user=user, after_commit=True
        )
    return user


def _notifications_enabled() -> bool:
    """Only an explicit «غیرفعال» (0) suppresses the incoming-call notification."""
    value = frappe.db.get_singles_dict("Navatel Settings").get("notify_incoming_calls")
    return value not in (0, "0", False)


def extension_candidates(event, payload: dict) -> list[str]:
    """Real values only — never a guess about a field Navatel has not sent."""
    candidates = []
    for value in (event.destination,):
        if value:
            candidates.append(str(value).strip())
    for key in ("extension", "agent", "sipUser", "sip_user", "sipUsername", "operator"):
        value = payload.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            candidates.append(str(value).strip())
    return _unique(candidates)


def match_caller(number: str | None) -> dict:
    """Reuse the CRM matching helpers. Returns {} for an unknown caller."""
    if not number:
        return {}
    try:
        from crm.integrations.api import get_contact_lead_or_deal_from_number
    except Exception:
        return {}

    settings = frappe.db.get_singles_dict("Navatel Settings")
    enabled = bool(int(settings.get("phone_normalization_enabled") or 0))
    country = settings.get("default_country_code") or "98"
    for candidate in match_candidates(number, enabled=enabled, default_country_code=country):
        try:
            docname, doctype = get_contact_lead_or_deal_from_number(candidate)
        except Exception:
            continue
        if docname and doctype:
            return {"reference_doctype": doctype, "reference_docname": docname, **_label(doctype, docname)}
    return {}


def build_message(
    event,
    call_log: str | None,
    caller: dict,
    extension: str | None = None,
    source: str | None = None,
) -> dict:
    """The minimal, user-safe payload sent to the browser. No credential, no raw body."""
    settings = frappe.db.get_singles_dict("Navatel Settings")
    country = settings.get("default_country_code") or "98"
    from_number = source or event.source
    return {
        "event": "incoming_call",
        "event_type": (event.event_type or "").lower(),
        "state": event.state,
        "status": crm_status(event.event_type, event.state),
        "call_log": call_log,
        "provider_call_id": event.provider_call_id,
        "linked_id": event.linked_id,
        "direction": "Incoming",
        "from_number": from_number,
        "from_number_display": format_for_display(from_number, country),
        "from_number_normalized": normalize_phone(from_number, country),
        "to_number": event.destination,
        "extension": extension,
        "caller_name": caller.get("full_name") or UNKNOWN_CALLER,
        "caller_image": caller.get("image"),
        "reference_doctype": caller.get("reference_doctype"),
        "reference_docname": caller.get("reference_docname"),
        "received_at": frappe.utils.now(),
    }


def _stored_from(call_log: str | None) -> str | None:
    """The caller number already stored on the Call Log, for an update without one."""
    if not call_log:
        return None
    return frappe.db.get_value("CRM Call Log", call_log, "from")


def _stored_user(call_log: str | None) -> str | None:
    """The receiver already routed for this call, for an update without a destination."""
    if not call_log:
        return None
    return frappe.db.get_value("CRM Call Log", call_log, "receiver") or None


def create_crm_notification(
    user: str, caller: dict, message: dict, call_log: str | None = None
):
    """Create one native CRM Notification so the panel reacts on every page.

    Frappe CRM renders its notification panel from the ``CRM Notification`` doctype
    and the panel listens to the ``crm_notification`` realtime channel on every page
    (``AppSidebar`` mounts the panel; the doctype publishes on insert). The panel's
    link only understands a CRM Lead or CRM Deal reference, so the caller's Lead/Deal
    is used when the call matched one. Otherwise the notification is anchored to the
    CRM Call Log this app already created for the call. Nothing is invented: an
    incoming call that resolved to no employee never reaches this function.
    """
    doctype = caller.get("reference_doctype")
    docname = caller.get("reference_docname")

    reference_doctype = None
    reference_name = None
    if doctype in LINKABLE_DOCTYPES and docname:
        reference_doctype, reference_name = doctype, docname
    elif call_log:
        reference_doctype, reference_name = "CRM Call Log", call_log
    else:
        return None

    notification = {
        "doctype": "CRM Notification",
        "to_user": user,
        "from_user": user,
        "type": NOTIFICATION_TYPE,
        "notification_text": _notification_html(message),
        "reference_doctype": reference_doctype,
        "reference_name": reference_name,
    }
    if call_log:
        # Lets the panel mark the notification read against the call it is about.
        notification["notification_type_doctype"] = "CRM Call Log"
        notification["notification_type_doc"] = call_log

    frappe.get_doc(notification).insert(ignore_permissions=True)
    return user


def _notification_html(message: dict) -> str:
    shown_number = message.get("from_number_display") or message.get("from_number")
    lines = [
        "<div dir='rtl' style='line-height:1.7'>",
        f"<b>تماس ورودی</b> — {frappe.utils.escape_html(message.get('caller_name') or UNKNOWN_CALLER)}",
        f"<br>شماره: {frappe.utils.escape_html(str(shown_number or ''))}",
    ]
    if message.get("reference_docname"):
        lines.append(f"<br>رکورد مرتبط: {frappe.utils.escape_html(str(message['reference_docname']))}")
    lines.append("</div>")
    return "".join(lines)


def _label(doctype: str, docname: str) -> dict:
    field = {"CRM Lead": "lead_name", "CRM Deal": "organization", "Contact": "full_name"}.get(doctype)
    full_name = None
    if field and frappe.db.has_column(doctype, field):
        full_name = frappe.db.get_value(doctype, docname, field)
    image = frappe.db.get_value(doctype, docname, "image") if frappe.db.has_column(doctype, "image") else None
    return {"full_name": full_name, "image": image}


def _unique(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result
