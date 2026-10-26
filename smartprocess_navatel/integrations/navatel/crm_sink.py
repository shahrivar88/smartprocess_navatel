"""Write one Navatel call into CRM Call Log. No second call-log DocType."""

from frappe.utils import validate_phone_number

from smartprocess_navatel.integrations.navatel import phonebook
from smartprocess_navatel.integrations.navatel.events import CallEvent, crm_direction, crm_status, next_status
from smartprocess_navatel.integrations.navatel.mapping import user_for_extension
from smartprocess_navatel.integrations.navatel.normalization import digits_only

# CRM Call Log.medium is free text. telephony_medium stays Manual because its
# Select has no Navatel option. Private-file recordings do not need CRM's
# provider credential proxy, so a Property Setter is not required.
MEDIUM = "Navatel"

# App-owned Custom Fields on CRM Call Log, added by
# ``patches.add_call_log_party_fields``. They carry the *resolved* view of the call so the
# list can be read by a business user. The raw provider values stay in ``from``/``to`` and
# in ``Navatel Webhook Event``; these fields are additive and are never backfilled
# silently, which is why historical rows may still be empty.
PARTY_FIELDS = (
    "navatel_internal_label",
    "navatel_party_label",
    "navatel_party_number",
    "navatel_callback_number",
    "navatel_party_doctype",
    "navatel_party_docname",
)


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
        _set_party_fields(log, direction, source, destination, resolved_user)
        _link_matches(log, direction, source, destination)
        log.save()
        return log.name

    source = phone_for_call_log(event.source)
    destination = phone_for_call_log(event.destination)
    if not direction or not source or not destination:
        return None

    if _is_internal_leg(source, destination):
        # Two *different* of this tenant's own identities hold the two sides (an extension
        # or a SIP username), so this is a PBX leg between two of our accounts and not a
        # customer call. It must not appear in the CRM timeline as a call to a customer.
        # The provider body is still kept in ``Navatel Webhook Event``.
        return None

    if direction == "Outgoing" and (
        _is_short_internal(destination) or phonebook.is_internal_identity(destination)
    ):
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
    _set_party_fields(log, direction, source, destination, resolved_user)
    _link_matches(log, direction, source, destination)
    log.insert()
    return log.name


def customer_side(direction: str | None, source: str, destination: str) -> str:
    """The side of the call that belongs to the outside world.

    Incoming: the caller. Outgoing: the destination. This is the only place the rule
    lives, so a callback can never be pointed at our own extension by accident.
    """
    return source if direction == "Incoming" else destination


def internal_side(direction: str | None, source: str, destination: str) -> str:
    """The side of the call that belongs to us: the employee, never a customer."""
    return destination if direction == "Incoming" else source


def _is_internal_leg(source: str, destination: str) -> bool:
    """True when two *different* of our own identities hold the two sides.

    A leg has two sides, so a leg between two of our accounts takes two accounts. This is
    decided from ``Navatel User Mapping`` only: a numeric *shape* is never used as proof,
    because an Iranian mobile, an internal extension and a SIP username can all be digits,
    and a length rule would silently drop real customer calls.

    One identity reported on both sides is deliberately not a leg. Navatel reports exactly
    that for a ring that lands on one of our own extensions while the caller CLI is that
    same number, which is what this tenant sees: the company number is also one employee's
    own extension. Reading it as a leg dropped a real ring — no CRM Call Log and no
    notification to anchor — so the two values are compared as identities, and only two
    *different* identities are refused.
    """
    if not source or not destination:
        return False
    if phonebook.is_same_identity(source, destination):
        return False
    return phonebook.is_internal_identity(source) and phonebook.is_internal_identity(destination)


def party_presentation(
    direction: str | None,
    source: str,
    destination: str,
    resolved_user: str | None = None,
) -> dict:
    """The resolved, human-readable view of one call, as plain values.

    This is the *single* presentation service: the Call Log write path stores exactly these
    fields, the CRM list reads them, and both popups ask the same phonebook for them, so a
    colleague can never be named one way in the list and another way in the popup. It is
    read-only — it computes and returns, and stores nothing.
    """
    external = customer_side(direction, source, destination)
    internal = internal_side(direction, source, destination)

    owner = resolved_user or phonebook.user_of_identity(internal) or user_for_extension(internal)
    label = phonebook.internal_label(owner) if owner else ""

    party = phonebook.resolve(external)
    return {
        "navatel_internal_label": _short(label or _internal_fallback(internal)),
        "navatel_party_label": _short(phonebook.party_label(party)),
        "navatel_party_number": _short(party.get("number_display") or external),
        "navatel_callback_number": _short(phonebook.callable_number(external)),
        "navatel_party_doctype": party.get("doctype") or "",
        "navatel_party_docname": party.get("docname") or "",
    }


def _set_party_fields(log, direction: str | None, source: str, destination: str, resolved_user: str | None):
    """Fill the resolved, human-readable view of the call. Never a guess."""
    if not _has_party_fields():
        return
    for fieldname, value in party_presentation(direction, source, destination, resolved_user).items():
        setattr(log, fieldname, value)


def _has_party_fields() -> bool:
    """The Custom Fields may not exist yet (a fresh install, or a rolled-back patch)."""
    import frappe

    try:
        return frappe.db.has_column("CRM Call Log", "navatel_party_label")
    except Exception:
        return False


def _internal_fallback(number: str) -> str:
    """Nothing to name it with, so the extension is shown as it is — never hidden."""
    return str(number or "").strip()


def _short(value) -> str:
    text = "" if value is None else str(value).strip()
    return text[:140]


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
    country = _stored_country_code()
    if country and len(digits) == len(country) + 10 and digits.startswith(country):
        return "+" + digits
    return text


def _stored_country_code() -> str:
    """The site's own country code from Navatel Settings. Never a hardcoded tenant."""
    import frappe

    try:
        value = frappe.db.get_single_value("Navatel Settings", "default_country_code")
    except Exception:
        value = None
    return digits_only(value) or "98"


def _is_short_internal(number: str) -> bool:
    """True when a value is shaped like a short PBX extension (210, 308, 9001).

    Iranian mobile numbers are 10 digits and landlines with an area code are at least 8,
    so anything under 7 digits on the *destination* of an outgoing leg is an internal
    operator leg. This is only ever used as a secondary guard beside the mapping-based
    ``_is_internal_leg``: the numeric shape is never the primary evidence.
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
    """Link the call to the one resolved party, through the Dynamic Link table only.

    CRM's own Twilio/Exotel integrations do the same. Setting both ``reference_docname``
    AND a Dynamic Link makes CRM's ``get_linked_calls`` return the same call twice (it
    reads both sources and concatenates without dedup), which duplicates the call in the
    timeline — so exactly one link is written, and only for an unambiguous party.
    """
    number = customer_side(direction, source, destination)
    if not number:
        return
    party = phonebook.resolve(number)
    if party.get("ambiguous") or not party.get("doctype") or not party.get("docname"):
        return
    log.link_with_reference_doc(party["doctype"], party["docname"])
