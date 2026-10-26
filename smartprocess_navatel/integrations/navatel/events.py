"""Normalized call events. Missing Navatel fields stay None."""

from dataclasses import dataclass, field


STATUSES = {
    "ringing": "Ringing",
    "answer": "In Progress",
}
HANGUP_STATUSES = {
    "answered": "Completed",
    "missed": "No Answer",
    "unanswered": "No Answer",
}
# Navatel sends the call direction in ``callType`` with the short values
# ``in`` / ``out`` (confirmed from captured production webhooks), while some other
# providers use ``direction`` with ``incoming`` / ``outgoing``. Both are accepted.
DIRECTIONS = {
    "incoming": "Incoming",
    "outgoing": "Outgoing",
    "in": "Incoming",
    "out": "Outgoing",
}
STATUS_RANK = {
    "Initiated": 10,
    "Queued": 10,
    "Ringing": 20,
    "In Progress": 30,
    "Completed": 40,
    "No Answer": 40,
    "Failed": 40,
    "Busy": 40,
    "Canceled": 40,
}
WEBHOOK_FIELDS = (
    "callID",
    "source",
    "destination",
    "direction",
    "callType",
    "linkedId",
    "buildSeconds",
    "duration",
    "rec_file",
    "eventTime",
    "endtime",
    "eventType",
    "state",
)


@dataclass
class CallEvent:
    provider_call_id: str | None = None
    linked_id: str | None = None
    source: str | None = None
    destination: str | None = None
    direction: str | None = None
    event_type: str | None = None
    state: str | None = None
    started_at: str | None = None
    answered_at: str | None = None
    ended_at: str | None = None
    duration: int | None = None
    build_seconds: int | None = None
    recording_path: str | None = None
    queue_id: str | None = None
    queue_name: str | None = None
    raw_payload: dict = field(default_factory=dict)


def event_from_payload(payload: dict | None) -> CallEvent:
    data = payload or {}
    event_type = _text(data.get("eventType"))
    state = _text(data.get("state"))
    started = _text(data.get("eventTime"))
    ended = _text(data.get("endtime"))
    return CallEvent(
        provider_call_id=_text(data.get("callID")),
        linked_id=_text(data.get("linkedId")),
        source=_text(data.get("source")),
        destination=_text(data.get("destination")),
        # Real Navatel payloads carry ``callType`` ("in"/"out"), not ``direction``.
        direction=_text(data.get("direction")) or _text(data.get("callType")),
        event_type=event_type.lower() if event_type else None,
        state=state.lower() if state else None,
        started_at=started,
        answered_at=started if (event_type or "").lower() == "answer" else None,
        ended_at=ended,
        duration=_number(data.get("duration")),
        build_seconds=_number(data.get("buildSeconds")),
        recording_path=_text(data.get("rec_file")),
        queue_id=_text(data.get("queueID")) or _text(data.get("queue_id")),
        queue_name=_text(data.get("queueName")) or _text(data.get("queue_name")),
        raw_payload=dict(data),
    )


def crm_direction(value: str | None) -> str | None:
    if not value:
        return None
    return DIRECTIONS.get(value.strip().lower())


def crm_status(event_type: str | None, state: str | None) -> str | None:
    if not event_type:
        return None
    kind = event_type.strip().lower()
    if kind in STATUSES:
        return STATUSES[kind]
    if kind == "hangup":
        if not state:
            return None
        return HANGUP_STATUSES.get(state.strip().lower())
    return None


def next_status(current: str | None, proposed: str | None) -> str | None:
    """Do not downgrade a saved status when events arrive out of order."""
    if not proposed:
        return current
    if not current:
        return proposed
    if STATUS_RANK.get(proposed, 0) < STATUS_RANK.get(current, 0):
        return current
    if STATUS_RANK.get(current, 0) >= 40 and STATUS_RANK.get(proposed, 0) >= 40 and proposed != current:
        return current
    return proposed


def _text(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _number(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    return None
