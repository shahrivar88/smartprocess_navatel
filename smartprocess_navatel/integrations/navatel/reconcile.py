"""Reconcile CRM Call Logs against Navatel CDR.

The webhook is the source of identity. This service only updates a Call Log that
a webhook already created. It fills late duration, hang-up time and recording
paths when the same call later appears in CDR.

Verified Navatel CDR keys (from captured ``cdrLogs`` responses):

- envelope list: ``cdrs``
- stable join: ``x_cid`` equals webhook ``linkedId``
- direction: ``call_type`` (``enterprise_did`` incoming, ``enterprise_out`` outgoing)
- start: ``setup_time``
- CDR ``id`` is a 24-character row id and is **not** the webhook ``callID``

Rules:
- It is a no-op unless «تطبیق دوره‌ای CDR» is enabled in Navatel Settings.
- It never creates a CRM Call Log from CDR alone. A missed webhook stays missed.
- It joins only through ``x_cid`` → ``Navatel Webhook Event.linked_id`` →
  ``provider_call_id`` → ``CRM Call Log.id``.
- Every network call has a timeout, no retries, and errors are logged, not raised.
"""

import json

import frappe
from frappe import _

from smartprocess_navatel.integrations.navatel.api import read_cdr
from smartprocess_navatel.integrations.navatel.config import load_config
from smartprocess_navatel.integrations.navatel.crm_sink import upsert_call_log
from smartprocess_navatel.integrations.navatel.events import CallEvent
from smartprocess_navatel.integrations.navatel.recording import (
    STORAGE_PRIVATE_FILE,
    RecordingPathRejected,
    store_private_recording,
)

# ``id`` is a CDR-row id and must never become CRM Call Log.id.
ID_KEYS = ("x_cid", "callID", "call_id", "callid", "uniqueid", "uniqueId")
SOURCE_KEYS = ("source", "src", "caller", "from", "callerNumber")
DEST_KEYS = ("destination", "dst", "callee", "to", "destinationNumber")
DIRECTION_KEYS = ("call_type", "direction", "type", "callDirection")
DURATION_KEYS = ("duration", "billsec", "talkTime", "conversationDuration", "usge")
START_KEYS = ("setup_time", "eventTime", "startTime", "start", "calldate", "callDate")
END_KEYS = ("endtime", "endTime", "end")
STATE_KEYS = ("state", "disposition", "status", "disconnectionCause")
RECORDING_KEYS = ("rec_path", "rec_file", "recording", "recordingFile", "recordfile")

RECORD_LIST_KEYS = ("cdrs", "data", "result", "records", "items", "cdr", "cdrLogs", "rows")

# Captured Navatel ``call_type`` values. Anything else stays unknown.
CALL_TYPE_DIRECTION = {
    "enterprise_did": "incoming",
    "enterprise_out": "outgoing",
}


def reconcile_recent_calls(hours: int | None = None) -> dict:
    """Scheduler entry point. Safe to call often: it does nothing unless enabled."""
    config = load_config()
    if not (config.enabled and config.api_enabled and config.cdr_reconciliation_enabled):
        return {"skipped": True, "reason": "disabled"}
    try:
        return _reconcile(hours or config.cdr_reconciliation_lookback_hours)
    except Exception:
        frappe.log_error(title="Navatel CDR reconciliation failed", message=frappe.get_traceback())
        return {"skipped": True, "reason": "error"}


@frappe.whitelist(methods=["POST"])
def run_reconciliation_now(hours: int | None = None) -> dict:
    frappe.only_for("System Manager")
    return _reconcile(int(hours or load_config().cdr_reconciliation_lookback_hours))


def _reconcile(hours: int) -> dict:
    hours = max(1, min(168, int(hours)))
    result = read_cdr(full=False, offset=None, filters={})
    if result.status is None or not 200 <= result.status < 300:
        return {"ok": False, "status": result.status, "error": (result.error or "")[:200]}

    records = extract_records(result.body)
    created = updated = skipped = 0
    trusted_paths = set()
    pending_recordings = []

    for record in records:
        event = record_to_event(record)
        if event is None:
            skipped += 1
            continue
        if not _within_window(event.started_at or event.ended_at, hours):
            skipped += 1
            continue
        webhook_id = _webhook_provider_id(event.linked_id or event.provider_call_id)
        if not webhook_id:
            # No webhook claimed this call. Creating a log here would use ``x_cid``
            # as CRM Call Log.id, and a later webhook with a different ``callID``
            # would then insert a second row.
            skipped += 1
            continue
        event.provider_call_id = webhook_id
        before = _existing_call_log(webhook_id)
        if not before:
            skipped += 1
            continue
        try:
            name = upsert_call_log(event)
        except Exception:
            frappe.log_error(title="Navatel reconcile row failed", message=frappe.get_traceback())
            skipped += 1
            continue
        if not name:
            skipped += 1
            continue
        if before:
            updated += 1
        else:
            created += 1
        if event.recording_path:
            trusted_paths.add(event.recording_path)
            pending_recordings.append((event.recording_path, name))

    stored = _reconcile_recordings(pending_recordings, trusted_paths)
    return {
        "ok": True,
        "records": len(records),
        "created": created,
        "updated": updated,
        "skipped": skipped,
        "recordings_stored": stored,
    }


def extract_records(body: str | None) -> list[dict]:
    """Accept a bare list or an envelope dict. Unknown shapes yield no records."""
    try:
        data = json.loads(body or "null")
    except (TypeError, json.JSONDecodeError):
        return []
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        for key in RECORD_LIST_KEYS:
            value = data.get(key)
            if isinstance(value, list):
                return [row for row in value if isinstance(row, dict)]
    return []


def record_to_event(record: dict) -> CallEvent | None:
    """Map a CDR row to a CallEvent. Returns None when the row is unidentifiable."""
    provider_call_id = _first(record, ID_KEYS)
    source = _first(record, SOURCE_KEYS)
    destination = _first(record, DEST_KEYS)
    if not provider_call_id or not source or not destination:
        return None
    linked_id = _text(_first(record, ("x_cid", "linkedId", "linked_id"))) or _text(provider_call_id)
    return CallEvent(
        provider_call_id=_text(provider_call_id),
        linked_id=linked_id,
        source=_text(source),
        destination=_text(destination),
        direction=_direction(_first(record, DIRECTION_KEYS)),
        event_type="hangup",
        state=_state(_first(record, STATE_KEYS)),
        started_at=_text(_first(record, START_KEYS)),
        ended_at=_text(_first(record, END_KEYS)),
        duration=_int(_first(record, DURATION_KEYS)),
        recording_path=_text(_first(record, RECORDING_KEYS)),
        raw_payload=record,
    )


def _reconcile_recordings(pending: list[tuple[str, str]], trusted_paths: set[str]) -> int:
    if not pending:
        return 0
    settings = frappe.get_single("Navatel Settings")
    if not settings.recording_enabled or settings.recording_storage_mode != STORAGE_PRIVATE_FILE:
        return 0

    from smartprocess_navatel.integrations.navatel.api import download_recording

    stored = 0
    for rec_path, call_log in pending:
        if frappe.db.exists(
            "File", {"attached_to_doctype": "CRM Call Log", "attached_to_name": call_log}
        ):
            continue
        try:
            result = download_recording(rec_path, trusted_paths)
        except RecordingPathRejected:
            continue
        except frappe.ValidationError:
            continue
        if result.status is None or not 200 <= result.status < 300:
            continue
        try:
            file_url = store_private_recording(result.body.encode("utf-8"), rec_path, call_log)
        except Exception:
            frappe.log_error(title="Navatel recording store failed", message=frappe.get_traceback())
            continue
        frappe.db.set_value("CRM Call Log", call_log, "recording_url", file_url)
        stored += 1
    return stored


def _existing_call_log(provider_call_id: str | None) -> str | None:
    if not provider_call_id:
        return None
    return frappe.db.get_value("CRM Call Log", {"id": provider_call_id}, "name")


def _webhook_provider_id(linked_id: str | None) -> str | None:
    """The webhook ``callID`` already stored for this CDR ``x_cid``, or None."""
    if not linked_id:
        return None
    return frappe.db.get_value("Navatel Webhook Event", {"linked_id": linked_id}, "provider_call_id")


def _within_window(value: str | None, hours: int) -> bool:
    if not value:
        # No timestamp in the row: keep it rather than dropping a real call.
        return True
    try:
        moment = frappe.utils.get_datetime(value)
    except Exception:
        return True
    cutoff = frappe.utils.add_to_date(None, hours=-hours)
    return moment >= frappe.utils.get_datetime(cutoff)


def _first(record: dict, keys) -> object:
    for key in keys:
        if key in record and record[key] not in (None, "", []):
            return record[key]
    return None


def _direction(value) -> str | None:
    text = _text(value)
    if not text:
        return None
    lowered = text.lower()
    if lowered in CALL_TYPE_DIRECTION:
        return CALL_TYPE_DIRECTION[lowered]
    if lowered.startswith("in"):
        return "incoming"
    if lowered.startswith("out"):
        return "outgoing"
    return None


def _state(value) -> str | None:
    text = _text(value)
    if not text:
        return None
    lowered = text.lower()
    if "miss" in lowered or "no answer" in lowered or "unanswered" in lowered:
        return "missed"
    if "answer" in lowered or "complete" in lowered:
        return "answered"
    return lowered


def _int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None
