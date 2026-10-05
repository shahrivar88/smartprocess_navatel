"""Write one Navatel call into CRM Call Log. No second call-log DocType."""

from frappe.utils import validate_phone_number

from smartprocess_navatel.integrations.navatel.events import CallEvent, crm_direction, crm_status, next_status
from smartprocess_navatel.integrations.navatel.mapping import user_for_extension
from smartprocess_navatel.integrations.navatel.normalization import digits_only, match_candidates

# CRM Call Log.medium is free text. telephony_medium stays Manual because its
# Select has no Navatel option. Private-file recordings do not need CRM's
# provider credential proxy, so a Property Setter is not required.
MEDIUM = "Navatel"


def upsert_call_log(
    event: CallEvent,
    resolved_user: str | None = None,
    resolved_extension: str | None = None,
) -> str | None:
    """Create or advance the single CRM Call Log for ``event.provider_call_id``.

    Idempotent: keyed by the provider call id, so ringing/answer/hangup and a
    duplicate delivery all touch the same row. Returns the log name, or None when
    the event cannot form a valid call log, so nothing is fabricated.

    An update callback (Answer) may omit ``callType`` and the numbers. When the Call
    Log already exists, those values are inherited from the stored row instead of
    being guessed; a brand-new log is still only created from a complete event.
    """
    import frappe

    if not event.provider_call_id:
        return None

    direction = crm_direction(event.direction)
    status = crm_status(event.event_type, event.state)

    existing_name = frappe.db.get_value("CRM Call Log", {"id": event.provider_call_id}, "name")
    if existing_name:
        log = frappe.get_doc("CRM Call Log", existing_name)
        # A call log owned by another medium keeps its own identity.
        if (log.medium or "") != MEDIUM:
            return None
        direction = direction or log.type
        source = phone_for_call_log(event.source) or str(getattr(log, "from") or "")
        destination = phone_for_call_log(event.destination) or str(log.to or "")
        # Never downgrade: an out-of-order or duplicate event must not reopen a
        # finished call or wipe a richer status.
        log.status = next_status(log.status, status) or log.status
        _fill_optional(log, event, direction, resolved_user)
        _link_matches(log, direction, source, destination)
        log.save()
        return log.name

    source = phone_for_call_log(event.source)
    destination = phone_for_call_log(event.destination)
    if not direction or not source or not destination:
        return None

    if direction == "Outgoing" and _is_internal_leg(destination):
        # The operator leg of a two-leg click2dial reports an internal PBX number
        # (e.g. 210/308) as the destination, not the customer. That leg must not
        # become a customer-facing "outgoing call to 210" in the CRM timeline.
        return None

    if not status:
        return None
    log = frappe.new_doc("CRM Call Log")
    log.id = event.provider_call_id
    log.telephony_medium = "Manual"
    log.medium = MEDIUM
    log.type = direction
    log.status = status
    setattr(log, "from", source)
    log.to = destination
    _fill_optional(log, event, direction, resolved_user)
    _link_matches(log, direction, source, destination)
    log.insert()
    return log.name


def phone_for_call_log(value: str | None) -> str:
    """CRM Call Log.from/to are Data fields and reject letters.

    Navatel sends a phone number on one side and usually a numeric extension on the
    other. A non-phone-shaped value is reduced to its digits so an odd extension can
    never lose the whole call. The raw value stays in ``Navatel Webhook Event``.

    CRM's native timeline resolver (``get_contact_by_phone_number``) cannot match a
    bare ``98XXXXXXXXXX`` number back to a Lead/Contact, so that one shape is turned
    into E.164 (``+98XXXXXXXXXX``). Other shapes (``09...``, ``+98...``) are already
    resolvable and are left untouched.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    if validate_phone_number(text):
        return _crm_friendly_number(text)
    digits = digits_only(text)[:20]
    return _crm_friendly_number(digits) if validate_phone_number(digits) else ""


def _crm_friendly_number(text: str) -> str:
    """Return a number CRM's native resolver can match. Only the bare country-code
    shape is rewritten; everything else is returned as-is."""
    digits = digits_only(text)
    if len(digits) == 12 and digits.startswith("98"):
        return "+" + digits
    return text


def _is_internal_leg(number: str) -> bool:
    """True when the customer-facing side is a short internal PBX number.

    Iranian mobile numbers are 10 digits and landlines with an area code are at least
    8, so anything under 7 digits is an internal extension/operator leg (210, 308),
    never a customer destination.
    """
    digits = digits_only(number)
    return 0 < len(digits) < 7


def _fill_optional(log, event: CallEvent, direction: str, resolved_user):
    """Copy only the fields CRM Call Log already has. Never invent a value."""
    if event.duration is not None:
        log.duration = event.duration

    _fill_times(log, event)

    if direction == "Outgoing":
        caller = resolved_user or user_for_extension(event.source)
        if caller:
            log.caller = caller
    elif direction == "Incoming":
        receiver = resolved_user or user_for_extension(event.destination)
        if receiver:
            log.receiver = receiver


def _fill_times(log, event: CallEvent):
    """Ring/answer/end times, only from values Navatel actually sent."""
    import frappe

    started = _as_datetime(event.started_at)
    ended = _as_datetime(event.ended_at)
    kind = (event.event_type or "").lower()

    if not log.start_time:
        if started:
            log.start_time = started
        elif kind in {"ringing", "answer"}:
            log.start_time = frappe.utils.now()

    if ended:
        log.end_time = ended
    elif kind == "hangup" and not log.end_time:
        log.end_time = frappe.utils.now()


def _as_datetime(value):
    if not value:
        return None
    import frappe

    try:
        return frappe.utils.get_datetime(value)
    except Exception:
        return None


def _link_matches(log, direction: str | None, source: str, destination: str):
    import frappe

    settings = frappe.get_single("Navatel Settings")
    number = source if direction == "Incoming" else destination
    for candidate in match_candidates(
        number,
        enabled=bool(settings.phone_normalization_enabled),
        default_country_code=settings.default_country_code or "98",
    ):
        linked = _link_candidate(log, candidate)
        if linked:
            return


def _link_candidate(log, number: str) -> bool:
    try:
        from crm.integrations.api import get_contact_lead_or_deal_from_number
    except Exception:
        return False
    docname, doctype = get_contact_lead_or_deal_from_number(number)
    if not docname or not doctype:
        return False
    # Link via the Dynamic Link table only, exactly like CRM's own Twilio/Exotel
    # integrations. Setting both `reference_docname` AND a Dynamic Link makes CRM's
    # `get_linked_calls` return the same call twice (it reads both sources and
    # concatenates without dedup), which duplicates the call in the timeline.
    log.link_with_reference_doc(doctype, docname)
    return True
