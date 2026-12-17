"""Route an incoming Navatel call to the mapped employee and tell only that user.

Two popup channels, deliberately separate
-----------------------------------------
A call reaches an employee either on the browser softphone or on an IP phone, and the
two need different popups:

* **WebRTC** — the browser holds the SIP user agent, so it receives the INVITE itself and
  owns Answer/Reject. ``frappe.publish_realtime("navatel_incoming_call")`` opens the
  interactive SIP popup, and ``navatel_call_update`` carries answer/hangup into it.
* **IP phone** — the browser must NOT register, and the Yealink rings. ``navatel_phone_
  notice`` opens an *informational* popup with no SIP control at all; the call is
  answered and ended on the desk phone.

The channel is chosen from the employee's own ``device_mode``, so there is exactly one
popup per call and it is always the right kind.

Plus one native ``CRM Notification`` row for every routed incoming call. The CRM shell
shows it in its own notifications panel, whose ``crm_notification`` realtime listener is
mounted on every page, so the panel reacts on all pages without any core edit.

Everything is user-scoped. There is no room broadcast, no fallback to Administrator and
no fallback to the shared ``operator_from`` number: an unmapped, shared or ambiguous
extension simply gets no notification, and the call is still stored.
"""

import frappe

from smartprocess_navatel.integrations.navatel.events import crm_direction, crm_status
from smartprocess_navatel.integrations.navatel.mapping import (
    DEVICE_BROWSER,
    SHELL_CRM,
    SURFACE_OFF,
    device_mode_for_user,
    normalize_surface_scope,
    surface_allows,
    user_for_extension,
)
from smartprocess_navatel.integrations.navatel.normalization import format_for_display, normalize_phone

# The interactive SIP popup, shown only to a browser that really holds the call.
REALTIME_POPUP_EVENT = "navatel_incoming_call"
REALTIME_UPDATE_EVENT = "navatel_call_update"
# Backward-compatible alias: the popup event is the name the Form Script binds first.
REALTIME_EVENT = REALTIME_POPUP_EVENT
# The informational popup for an IP-phone call. Kept as its own event so the two paths
# can never be confused, and so a browser that must not register never tries to.
REALTIME_PHONE_EVENT = "navatel_phone_notice"

NOTIFICATION_TYPE = "Assignment"
LINKABLE_DOCTYPES = {"CRM Lead", "CRM Deal"}
UNKNOWN_CALLER = "شماره ناشناس"
# The SIP popup is much narrower than a notification row, so it uses one short word.
UNKNOWN_CALLER_SHORT = "ناشناس"
# The caller text shown by the resolved party is limited, like the SIP number itself.
MAX_PARTY_TEXT = 120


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
    """Notify the mapped employee on the channel their own device mode requires.

    Returns the notified user or None. ``direction`` lets an answer/hangup callback that
    omits ``callType`` inherit the direction already stored on the Call Log.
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
    mode = device_mode_for_user(user)
    message = build_message(event, call_log, source=source, user=user, matched=matched, mode=mode)
    scope = _popup_scope()

    if mode == DEVICE_BROWSER:
        # The browser owns the call: the popup carries the answer/reject controls.
        if kind == "ringing":
            frappe.publish_realtime(
                REALTIME_POPUP_EVENT, message=message, user=user, after_commit=True
            )
        else:
            # answer / hangup must reach the popup already on screen, not open a new one.
            frappe.publish_realtime(
                REALTIME_UPDATE_EVENT, message=message, user=user, after_commit=True
            )
    elif scope != SURFACE_OFF:
        # No SIP registration exists for this user, so the popup is information only. It is
        # published unless every shell was explicitly turned off; which shell may actually
        # draw it is decided by the browser, from the same scope, in call_ui_settings.
        frappe.publish_realtime(
            REALTIME_PHONE_EVENT,
            message=_phone_notice(message),
            user=user,
            after_commit=True,
        )

    if kind == "ringing" and surface_allows(scope, SHELL_CRM):
        create_crm_notification(user, message, call_log=call_log)
    return user


def _popup_scope() -> str:
    """The stored «نمایش اعلان تماس در» as a stable code, defaulted and normalised."""
    return normalize_surface_scope(
        frappe.db.get_singles_dict("Navatel Settings").get("call_popup_scope")
    )


def _notifications_enabled() -> bool:
    """Only an explicit «غیرفعال» (0) suppresses the incoming-call notification."""
    value = frappe.db.get_singles_dict("Navatel Settings").get("notify_incoming_calls")
    return value not in (0, "0", False)


def extension_candidates(event, payload: dict) -> list[str]:
    """Real values only — never a guess about a field Navatel has not sent."""
    # Incoming calls belong to the destination; an outgoing call belongs to the employee
    # on the source side. The direction was already corrected against the mapping.
    internal = event.source if crm_direction(event.direction) == "Outgoing" else event.destination
    candidates = []
    for value in (internal,):
        if value:
            candidates.append(str(value).strip())
    for key in ("extension", "agent", "sipUser", "sip_user", "sipUsername", "operator"):
        value = payload.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            candidates.append(str(value).strip())
    return _unique(candidates)


# --------------------------------------------------------------- caller resolution


def match_caller(number: str | None, user: str | None = None) -> dict:
    """The single CRM-side party this number belongs to, or {}.

    Delegates to the central phonebook, so a customer stored on a Contact, a Customer, a
    Lead, a Deal, an Organization's Address or an explicitly allowed custom field is
    found by the same rules everywhere. An ambiguous or unknown number resolves to {}.
    """
    party = _party(number, user)
    if not party or not party.get("doctype"):
        return {}
    return {
        "reference_doctype": party["doctype"],
        "reference_docname": party["docname"],
        "full_name": _short(party.get("name")),
        "numbers": party.get("numbers") or [],
    }


def resolve_caller(number: str | None, user: str | None = None) -> dict:
    """One unambiguous party for a caller number, or an explicit «ناشناس».

    This is the browser popup's view of a caller, so it answers three questions and
    nothing else: which number arrived, how should it be shown, and who is it. Ambiguity
    is never guessed, and a record the operator may not read is treated as unknown, so
    the popup can never disclose a document the operator has no access to.

    ``party_label`` is the one line the popup shows for the caller, in the wording the
    settings choose for that kind of party — a colleague by name, an outside caller by
    name and number — and ``internal_label`` names our own side of the call. Both come
    from the central phonebook, which is also what the Call Log list reads, so one call
    can never be described two different ways.
    """
    from smartprocess_navatel.integrations.navatel import phonebook

    country = phonebook.settings()["country"]
    raw = "" if number is None else str(number).strip()
    # Our own side of the call is named for the operator the popup belongs to. A background
    # context has no operator at all, and «به: Guest» would be worse than no line.
    our_user = user or frappe.session.user
    if our_user == "Guest":
        our_user = None
    result = {
        "from_number": raw,
        "from_number_display": format_for_display(raw, country),
        "caller_name": UNKNOWN_CALLER_SHORT,
        "party_label": "",
        "party_internal": False,
        "internal_label": _short(phonebook.internal_label(our_user)),
        "reference_doctype": None,
        "reference_docname": None,
        "ambiguous": False,
        "internal": False,
    }
    if not raw:
        return result

    party = _party(raw, user)
    if party.get("internal"):
        result["internal"] = True
        result["party_internal"] = True
        result["caller_name"] = _short(party.get("name")) or UNKNOWN_CALLER_SHORT
        result["party_label"] = _short(phonebook.party_label(party)) or result["caller_name"]
        return result
    if party.get("ambiguous"):
        result["ambiguous"] = True
        result["party_label"] = _short(phonebook.party_label(party)) or result["from_number_display"]
        return result
    if not party.get("doctype") or not party.get("docname"):
        result["party_label"] = _short(phonebook.party_label(party)) or result["from_number_display"]
        return result
    if not caller_is_readable(party["doctype"], party["docname"]):
        # Somebody else's customer: the number is shown, the name is not.
        result["party_label"] = _short(phonebook.party_label(_unknown_party(result["from_number_display"])))
        return result

    result.update(
        reference_doctype=party["doctype"],
        reference_docname=party["docname"],
        caller_name=_short(party.get("name")) or UNKNOWN_CALLER_SHORT,
        party_label=_short(phonebook.party_label(party)) or result["from_number_display"],
    )
    return result


def _unknown_party(number_display: str) -> dict:
    """The party shape for a caller we must not name: the number, and nothing else."""
    return {"name": UNKNOWN_CALLER_SHORT, "number_display": number_display, "number_raw": ""}


def caller_is_readable(doctype: str, docname: str) -> bool:
    """Can the signed-in user read this record? A popup is not a permission bypass."""
    try:
        return bool(frappe.has_permission(doctype, "read", docname))
    except Exception:
        return False


def _party(number: str | None, user: str | None = None) -> dict:
    """One phonebook lookup. Never raises: a resolver failure is reported as unknown."""
    from smartprocess_navatel.integrations.navatel import phonebook

    try:
        return phonebook.resolve(number, user=user)
    except Exception:
        frappe.log_error(title="Navatel phonebook lookup failed", message=frappe.get_traceback())
        return {}


def _short(value) -> str:
    text = "" if value is None else str(value).strip()
    return text[:MAX_PARTY_TEXT]


# --------------------------------------------------------------- message payloads


def build_message(
    event,
    call_log: str | None,
    source: str | None = None,
    user: str | None = None,
    matched: str | None = None,
    mode: str | None = None,
) -> dict:
    """The minimal, user-safe payload sent to the browser. No credential, no raw body."""
    from smartprocess_navatel.integrations.navatel import phonebook

    country = phonebook.settings()["country"]
    from_number = source or event.source
    party = _party(from_number, user)
    reference_doctype = party.get("doctype") if not party.get("ambiguous") else None
    reference_docname = party.get("docname") if not party.get("ambiguous") else None

    return {
        "event": "incoming_call",
        "event_type": (event.event_type or "").lower(),
        "state": event.state,
        "status": crm_status(event.event_type, event.state),
        "call_log": call_log,
        "provider_call_id": event.provider_call_id,
        "linked_id": event.linked_id,
        "direction": "Incoming",
        "mode": mode or DEVICE_BROWSER,
        "from_number": from_number,
        "from_number_display": format_for_display(from_number, country),
        "from_number_normalized": normalize_phone(from_number, country),
        "to_number": event.destination,
        "extension": matched,
        # Who is on the other side, resolved once by the central phonebook.
        "party_name": _short(party.get("name")),
        "party_display": _short(phonebook.party_label(party)),
        "party_numbers": party.get("numbers") or [],
        "party_internal": bool(party.get("internal")),
        "party_ambiguous": bool(party.get("ambiguous")),
        # Who is on our side. Never a raw SIP username when a name is known.
        "internal_label": _short(phonebook.internal_label(user)) if user else "",
        # Kept for the existing popup contract.
        "caller_name": _short(party.get("name")) or UNKNOWN_CALLER,
        "caller_image": None,
        "reference_doctype": reference_doctype,
        "reference_docname": reference_docname,
        "received_at": frappe.utils.now(),
    }


def _phone_notice(message: dict) -> dict:
    """The informational popup for an IP-phone call: no SIP control, no SIP identity."""
    return {
        "event": "ip_phone_call",
        "mode": "ip_phone",
        "event_type": message.get("event_type"),
        "state": message.get("state"),
        "status": message.get("status"),
        "call_log": message.get("call_log"),
        "provider_call_id": message.get("provider_call_id"),
        "direction": message.get("direction"),
        "party_name": message.get("party_name"),
        "party_label": message.get("party_display"),
        "party_number": message.get("from_number_display") or message.get("from_number"),
        "party_internal": message.get("party_internal"),
        "party_ambiguous": message.get("party_ambiguous"),
        "internal_label": message.get("internal_label"),
        "reference_doctype": message.get("reference_doctype"),
        "reference_docname": message.get("reference_docname"),
        "received_at": message.get("received_at"),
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


def create_crm_notification(user: str, message: dict, call_log: str | None = None):
    """Create one native CRM Notification so the panel reacts on every page.

    Frappe CRM renders its notification panel from the ``CRM Notification`` doctype and
    the panel listens to the ``crm_notification`` realtime channel on every page. The
    panel's link only understands a CRM Lead or CRM Deal reference, so the caller's
    Lead/Deal is used when the call matched one; otherwise the notification is anchored to
    the CRM Call Log this app already created. Nothing is invented: an incoming call that
    resolved to no employee never reaches this function.
    """
    doctype = message.get("reference_doctype")
    docname = message.get("reference_docname")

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
    escape = frappe.utils.escape_html
    shown_number = message.get("from_number_display") or message.get("from_number")
    who = message.get("party_name") or message.get("caller_name") or UNKNOWN_CALLER
    lines = [
        "<div dir='rtl' style='line-height:1.7'>",
        f"<b>تماس ورودی</b> — {escape(str(who))}",
        f"<br>شماره: {escape(str(shown_number or ''))}",
    ]
    if message.get("internal_label"):
        lines.append(f"<br>کاربر: {escape(str(message['internal_label']))}")
    if message.get("reference_docname"):
        lines.append(f"<br>رکورد مرتبط: {escape(str(message['reference_docname']))}")
    lines.append("</div>")
    return "".join(lines)


def _unique(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result
