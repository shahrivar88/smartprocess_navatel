"""Authenticated Navatel webhook. Idempotent, deadlock-resilient, user-scoped.

Public routes (served by ``router.before_request`` because Frappe reserves ``/api/*``
for its own router):

- ``POST /api/navatel/Voip/Call/``    (trailing slash optional) — ringing/answer/hangup
- ``POST /api/navatel/Voip/Answer/``  (trailing slash optional) — the answer callback
- ``POST /api/navatel/Voip/EndCall/`` (trailing slash optional) — captured and audited

Answer is handled exactly like Call: same authentication, same size and content
validation, same idempotency and the same user routing. It is a distinct endpoint
only because Navatel posts to a distinct path. An Answer carries no new business
field: it updates the one CRM Call Log already keyed by ``callID`` (or, when the
callback only carries ``linkedId``, the id an earlier event already stored), and
never fabricates a second Call Log.

All routes require the ``ApiKey`` header (or the ``Authorization: Bearer`` header when
configured) to match ``Navatel Settings.webhook_api_key`` with a timing-safe compare.
Nothing is processed without a valid key. The provided value is never echoed or logged.
"""

import hashlib
import hmac
import json
import time

import frappe
from frappe import _
from frappe.exceptions import QueryDeadlockError, QueryTimeoutError

from smartprocess_navatel.integrations.navatel import phonebook
from smartprocess_navatel.integrations.navatel.crm_sink import upsert_call_log
from smartprocess_navatel.integrations.navatel.events import crm_direction, event_from_payload
from smartprocess_navatel.integrations.navatel.mapping import DEVICE_BROWSER, device_mode_for_user
from smartprocess_navatel.integrations.navatel.normalization import normalize_phone
from smartprocess_navatel.integrations.navatel.notify import resolve_target
from smartprocess_navatel.integrations.navatel.states import CONNECTED

MAX_BODY = 1_000_000

ENDPOINT_CALL = "call"
ENDPOINT_ANSWER = "answer"
ENDPOINT_ENDCALL = "endcall"

PUBLIC_PATH = "/api/navatel/Voip/Call"
PUBLIC_PATH_ANSWER = "/api/navatel/Voip/Answer"
PUBLIC_PATH_ENDCALL = "/api/navatel/Voip/EndCall"
PUBLIC_PATHS = {
    PUBLIC_PATH.lower(): ENDPOINT_CALL,
    PUBLIC_PATH_ANSWER.lower(): ENDPOINT_ANSWER,
    PUBLIC_PATH_ENDCALL.lower(): ENDPOINT_ENDCALL,
}

AUTH_MODE_APIKEY_HEADER = "هدر ApiKey (ApiKey Header)"
AUTH_MODE_AUTHORIZATION_HEADER = "هدر Authorization (Authorization Header)"

# Status codes returned to Navatel. Never 5xx on a client mistake.
STATUS_OK = 200
STATUS_BAD_REQUEST = 400
STATUS_UNAUTHORIZED = 401
STATUS_FORBIDDEN = 403
STATUS_TOO_LARGE = 413

METHOD_NOT_ALLOWED = "این مسیر فقط POST را می‌پذیرد"
GENERIC_ERROR = "پردازش Webhook ناموفق بود"

# A bounded retry, only for the two transient MySQL conditions we can recover from
# (1213 deadlock, 1205 lock wait timeout). Processing is idempotent, so a retry can
# never create a second CRM Call Log or a second notification.
DEADLOCK_ATTEMPTS = 3
RETRY_EXCEPTIONS = (QueryDeadlockError, QueryTimeoutError)


def webhook_endpoint(path: str | None) -> str | None:
    """Return ``call`` / ``answer`` / ``endcall`` for an exact Navatel callback path."""
    if not path:
        return None
    cleaned = (path or "").strip()
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    return PUBLIC_PATHS.get(cleaned.rstrip("/").lower())


def is_public_webhook_path(path: str | None) -> bool:
    """True for any exact Navatel callback path (trailing slash optional)."""
    return webhook_endpoint(path) is not None


def handle_webhook_call(raw: bytes, get_header, endpoint: str = ENDPOINT_CALL) -> tuple[dict, int]:
    """Full request handling for the raw transport. Returns ``(payload, http_status)``.

    Never raises: the router needs a JSON body in every case, including refusals.
    """
    settings = frappe.db.get_singles_dict("Navatel Settings")
    if not _enabled(settings):
        return {"ok": False, "error": "Webhook غیرفعال است"}, STATUS_FORBIDDEN

    expected = _webhook_key()
    provided = provided_key(settings.get("webhook_auth_mode"), get_header)
    if not keys_match(provided, expected):
        # The provided value is never echoed or logged.
        return {"ok": False, "error": "احراز هویت Webhook ناموفق بود"}, STATUS_UNAUTHORIZED

    if len(raw) > MAX_BODY:
        return {"ok": False, "error": "حجم بدنهٔ Webhook بیش از حد مجاز است"}, STATUS_TOO_LARGE

    original_user = frappe.session.user
    frappe.set_user("Administrator")
    try:
        result = apply_webhook_body(raw, endpoint=endpoint)
    except _BadPayload as exc:
        return {"ok": False, "error": str(exc)}, STATUS_BAD_REQUEST
    except Exception:
        frappe.log_error(
            title="Navatel webhook failed",
            message=frappe.get_traceback(),
        )
        return {"ok": False, "error": GENERIC_ERROR}, STATUS_BAD_REQUEST
    finally:
        frappe.set_user(original_user)

    return {"ok": True, **result}, STATUS_OK


@frappe.whitelist(allow_guest=True, methods=["POST"])
def receive():
    """Whitelisted entry point. Kept for backward compatibility with older setups."""
    settings = frappe.db.get_singles_dict("Navatel Settings")
    if not _enabled(settings):
        frappe.throw(_("Webhook غیرفعال است"), frappe.PermissionError)
    expected = _webhook_key()
    provided = provided_key(settings.get("webhook_auth_mode"), frappe.get_request_header)
    if not keys_match(provided, expected):
        frappe.throw(_("Webhook احراز هویت نشد"), frappe.PermissionError)
    raw = frappe.request.get_data(cache=False) or b""
    if len(raw) > MAX_BODY:
        frappe.throw(_("حجم بدنهٔ Webhook بیش از حد مجاز است"), frappe.ValidationError)
    original_user = frappe.session.user
    frappe.set_user("Administrator")
    try:
        return apply_webhook_body(raw)
    finally:
        frappe.set_user(original_user)


class _BadPayload(frappe.ValidationError):
    pass


def _refine_direction(event) -> str | None:
    """Correct the one direction the provider reports from the wrong side.

    A browser (WebRTC) call leaves the employee's SIP account and enters Navatel, so the
    provider labels it ``callType: in``. In CRM that call is outgoing: the employee made
    it. The mapping decides — a source that belongs to a WebRTC user, with a destination
    that belongs to nobody, is an outgoing call. Every other shape keeps the provider's
    own direction, and an internal leg between two mapped users is never rewritten.
    """
    if crm_direction(event.direction) != "Incoming":
        return event.direction
    if not event.source or not event.destination:
        return event.direction
    try:
        source_user = phonebook.user_of_identity(event.source)
        if not source_user or phonebook.user_of_identity(event.destination):
            return event.direction
        return "outgoing" if device_mode_for_user(source_user) == DEVICE_BROWSER else event.direction
    except Exception:
        return event.direction


def apply_webhook_body(raw: bytes, endpoint: str = ENDPOINT_CALL) -> dict:
    """Idempotent ingestion with a bounded, transient-only retry."""
    return _with_deadlock_retry(_apply_body, raw, endpoint)


def _apply_body(raw: bytes, endpoint: str) -> dict:
    key = idempotency_key(raw)
    existing = frappe.db.get_value("Navatel Webhook Event", {"idempotency_key": key}, "name")
    if existing:
        return {"duplicate": True, "event": existing}

    payload = _parse_json(raw)
    event = event_from_payload(payload)
    event.direction = _refine_direction(event)
    # An Answer callback may carry only ``linkedId``; reuse the provider call id an
    # earlier event already stored so the same CRM Call Log is updated, not recreated.
    event.provider_call_id = _resolve_provider_call_id(event)

    # Route first so the Call Log and the notification both use one resolution.
    user, extension = resolve_target(event, payload)
    call_log = upsert_call_log(event, resolved_user=user, resolved_extension=extension)

    # The Webhook Event row is the idempotency claim. Only the request that wins the
    # insert may notify, so a duplicate delivery can never open a second popup.
    row_name, claimed = _claim_event(key, event, payload, endpoint, call_log, user, extension)
    if not claimed:
        return {"duplicate": True, "event": row_name}

    _notify(event, call_log, payload, user, extension)
    record_webhook_receipt()
    return {"duplicate": False, "event": row_name, "crm_call_log": call_log}


def _resolve_provider_call_id(event) -> str | None:
    """Resolve the provider call id, falling back to a prior event's ``linkedId``.

    Navatel's Answer callback identifies the call by ``callID`` and, sometimes, only
    by ``linkedId``. The ringing event already stored both, so an update can always be
    bound to the same call. Nothing is invented: when neither id matches a stored
    event, the callback is stored for audit and no Call Log is touched.
    """
    if event.provider_call_id or not event.linked_id:
        return event.provider_call_id
    rows = frappe.get_all(
        "Navatel Webhook Event",
        filters={"linked_id": event.linked_id},
        fields=["provider_call_id"],
        order_by="creation desc",
        limit=5,
    )
    for row in rows:
        if row.provider_call_id:
            return row.provider_call_id
    return None


def _claim_event(key, event, payload, endpoint, call_log, user, extension) -> tuple[str | None, bool]:
    """Insert the audit row and report whether this request owns the event."""
    row = frappe.get_doc(
        {
            "doctype": "Navatel Webhook Event",
            "idempotency_key": key,
            "provider_call_id": event.provider_call_id,
            "event_type": event.event_type,
            "endpoint": endpoint,
            "linked_id": event.linked_id,
            "direction": crm_direction(event.direction),
            "state": event.state,
            "source": event.source,
            "destination": event.destination,
            "normalized_source": normalize_phone(event.source),
            "normalized_destination": normalize_phone(event.destination),
            "resolved_user": user,
            "resolved_extension": extension,
            "crm_call_log": call_log,
            "build_seconds": event.build_seconds,
            "duration": event.duration,
            "event_time": event.started_at,
            "ended_at": event.ended_at,
            "raw_payload": json.dumps(payload, ensure_ascii=False),
            "received_at": frappe.utils.now(),
        }
    )
    try:
        row.insert(ignore_permissions=True)
        return row.name, True
    except frappe.UniqueValidationError:
        # A duplicate webhook arrived concurrently; the first request owns the event.
        name = frappe.db.get_value("Navatel Webhook Event", {"idempotency_key": key}, "name")
        return name, False


def record_webhook_receipt():
    """Record the last accepted webhook without the delete+insert that deadlocks.

    ``frappe.db.set_single_value`` DELETEs and re-INSERTs the ``tabSingles`` rows, and
    two concurrent webhooks deadlocked on that DELETE (MySQL 1213). A plain UPDATE takes
    the row lock in place, so there is no delete/insert lock-order inversion.
    """
    _set_single_field("last_webhook_received_at", frappe.utils.now())
    _set_single_field("webhook_status", CONNECTED)
    frappe.clear_document_cache("Navatel Settings", "Navatel Settings")


def _set_single_field(field: str, value):
    doctype = "Navatel Settings"
    exists = frappe.db.sql(
        "select 1 from `tabSingles` where doctype=%s and field=%s limit 1", (doctype, field)
    )
    if exists:
        frappe.db.sql(
            "update `tabSingles` set value=%s where doctype=%s and field=%s", (value, doctype, field)
        )
    else:
        frappe.db.sql(
            "insert into `tabSingles` (doctype, field, value) values (%s, %s, %s)",
            (doctype, field, value),
        )


def _with_deadlock_retry(function, *args):
    """Retry only transient MySQL deadlock / lock-wait errors, a few times at most."""
    attempt = 0
    while True:
        try:
            return function(*args)
        except RETRY_EXCEPTIONS:
            attempt += 1
            if attempt >= DEADLOCK_ATTEMPTS:
                raise
            # The victim transaction was rolled back by InnoDB; start it over cleanly.
            frappe.db.rollback()
            time.sleep(0.05 * attempt)


def _notify(event, call_log: str | None, payload: dict, user, extension):
    """Route an incoming call to the mapped employee. Failure must not lose the call."""
    from smartprocess_navatel.integrations.navatel.notify import notify_incoming_call

    try:
        notify_incoming_call(
            event,
            call_log,
            payload,
            target_user=user,
            extension=extension,
            direction=_effective_direction(event, call_log),
        )
    except Exception:
        frappe.log_error(title="Navatel incoming call notify failed", message=frappe.get_traceback())


def _effective_direction(event, call_log: str | None) -> str | None:
    """The event's own direction, or the one already stored on the Call Log.

    An Answer callback that omits ``callType`` must still reach the popup, so the
    direction is inherited from the call the ringing event already created. This reads
    stored data; it does not guess a missing field.
    """
    if crm_direction(event.direction) or not call_log:
        return event.direction
    return frappe.db.get_value("CRM Call Log", call_log, "type") or event.direction


def _parse_json(raw: bytes) -> dict:
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise _BadPayload("بدنهٔ Webhook JSON نیست")
    if not isinstance(payload, dict):
        raise _BadPayload("بدنهٔ Webhook باید یک شیء JSON باشد")
    return payload


def idempotency_key(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def provided_key(auth_mode: str | None, get_header) -> str:
    if auth_mode == AUTH_MODE_AUTHORIZATION_HEADER:
        value = (get_header("Authorization") or "").strip()
        if value[:7].lower() == "bearer ":
            value = value[7:].strip()
        return value
    if auth_mode == AUTH_MODE_APIKEY_HEADER:
        return (get_header("ApiKey") or "").strip()
    return ""


def _enabled(settings) -> bool:
    return bool(int(settings.get("enabled") or 0)) and bool(int(settings.get("webhook_enabled") or 0))


def _webhook_key() -> str:
    from frappe.utils.password import get_decrypted_password

    return get_decrypted_password(
        "Navatel Settings", "Navatel Settings", "webhook_api_key", raise_exception=False
    ) or ""


def keys_match(provided: str, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(
        hashlib.sha256(provided.encode()).digest(),
        hashlib.sha256(expected.encode()).digest(),
    )
