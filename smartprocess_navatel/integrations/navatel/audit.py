"""Read-only audit of the CRM Call Log: what each stored call really is.

Why it exists
-------------
A pilot tenant collects rows that read like nonsense in the CRM list, because both sides
are our own numbers, and they cannot be told apart by their ``from``/``to`` text alone: a
company number is *also* an employee's own extension, so "the destination is one of our
numbers" is exactly what both a real customer call and an internal leg look like.

This module answers that question with evidence instead of a guess. Every row is put in
one of three groups:

``DEFINITE_INTERNAL_LEG``
    two *different* of our own identities hold the two sides, so no outside party was
    ever on the call;
``DEFINITE_EXTERNAL_CALL``
    one side is ours and the other is not, so an outside party really was involved;
``AMBIGUOUS``
    the row contradicts itself (a missing side, a missing direction, an outside number in
    the caller position of an incoming call, one identity reported on both sides, or
    neither side recognisable). Nothing is concluded about it.

What it never does
------------------
This module is a **read-only** report. It issues reads and returns dicts. It does not
write, update, delete, flag or backfill anything, and it holds no migration itself: the
cleanup decision is the operator's, and it is taken later and separately.
"""

import frappe

from smartprocess_navatel.integrations.navatel import phonebook
from smartprocess_navatel.integrations.navatel.normalization import identity

CALL_LOG = "CRM Call Log"
WEBHOOK_EVENT = "Navatel Webhook Event"

DEFINITE_INTERNAL_LEG = "DEFINITE_INTERNAL_LEG"
DEFINITE_EXTERNAL_CALL = "DEFINITE_EXTERNAL_CALL"
AMBIGUOUS = "AMBIGUOUS"

CLASSIFICATIONS = (DEFINITE_INTERNAL_LEG, DEFINITE_EXTERNAL_CALL, AMBIGUOUS)

# Every reason a row can be classified, with the sentence that explains it to a reader.
# The code is the stable contract tests assert on; the sentence is for the report.
REASONS = {
    "both_sides_are_our_identities": "هر دو سمت یکی از هویت‌های داخلی ماست",
    "one_identity_on_both_sides": "هر دو سمت یک هویت واحد است؛ حضور طرف بیرونی قابل اثبات نیست",
    "outside_caller_to_our_number": "تماس‌گیرنده‌ی بیرونی به یکی از شماره‌های ما",
    "our_employee_to_outside_number": "کارمند ما به یک شماره‌ی بیرونی",
    "incoming_reports_our_own_number_as_caller": (
        "تماس ورودی، شماره‌ی خودمان را در جایگاه تماس‌گیرنده گزارش کرده است"
    ),
    "outgoing_reports_an_outside_number_as_caller": (
        "تماس خروجی، شماره‌ی بیرونی را در جایگاه مبدأ گزارش کرده است"
    ),
    "neither_side_is_our_identity": "هیچ سمت به هویت‌های داخلی ما مربوط نیست",
    "direction_is_missing": "جهت تماس ثبت نشده است",
    "a_side_is_missing": "یکی از دو سمت تماس خالی است",
    "unknown_direction": "جهت تماس ناشناخته است",
}


def classify(direction: str | None, source: str | None, destination: str | None) -> dict:
    """Classify one call leg from its direction and its two raw numbers.

    Pure: it reads the phonebook and returns a dict. It writes nothing, so it is safe to
    run over a whole historical table and safe to call from a test.

    "Internal" is never inferred from the shape of a number, and never from a number
    being present in ``Navatel User Mapping`` alone: an internal leg is a leg whose
    **both** sides are our own identities, and they are two *different* identities. One
    identity reported on both sides is not a leg, and is not proof either, so it is
    reported as ambiguous. A customer calling our company number has one internal side,
    and that alone must never be read as an internal leg.
    """
    source_text = str(source or "").strip()
    destination_text = str(destination or "").strip()
    source_internal = phonebook.is_internal_identity(source_text)
    destination_internal = phonebook.is_internal_identity(destination_text)

    classification, reason = _decide(
        direction, source_text, destination_text, source_internal, destination_internal
    )
    return {
        "direction": str(direction or "").strip(),
        "source_raw": source_text,
        "destination_raw": destination_text,
        "source_internal": source_internal,
        "destination_internal": destination_internal,
        "classification": classification,
        "reason": reason,
        "reason_fa": REASONS.get(reason, ""),
    }


def classify_call_logs(limit: int = 0) -> dict:
    """The whole stored Call Log, classified, with the evidence kept per row.

    Read-only and permission-aware: rows are read through ``frappe.get_list``, so the
    report can never show a record the caller may not read. Distinct provider calls are
    joined to their ``linkedId`` with a single extra query, never one query per row.

    Returns ``{total, counts, groups, records}``.
    """
    rows = _call_log_rows(limit)
    linked = _linked_ids([row.get("id") for row in rows])
    records = []

    for row in rows:
        facts = classify(row.get("type"), row.get("from"), row.get("to"))
        facts.update(
            name=row.get("name"),
            provider_call_id=row.get("id") or "",
            linked_id=linked.get(row.get("id")) or "",
            status=row.get("status") or "",
            at=str(row.get("start_time") or row.get("creation") or ""),
        )
        facts.update(_evidence(facts))
        records.append(facts)

    groups = {name: [record for record in records if record["classification"] == name] for name in CLASSIFICATIONS}
    return {
        "total": len(records),
        "counts": {name: len(group) for name, group in groups.items()},
        "groups": groups,
        "records": records,
    }


def _decide(
    direction: str | None,
    source: str,
    destination: str,
    source_internal: bool,
    destination_internal: bool,
) -> tuple[str, str]:
    """The classification and the one reason that decided it."""
    if not (direction or "").strip():
        return AMBIGUOUS, "direction_is_missing"
    if not source or not destination:
        return AMBIGUOUS, "a_side_is_missing"

    shaped = str(direction).strip()

    if source_internal and destination_internal:
        if phonebook.is_same_identity(source, destination):
            # One identity cannot be a leg between two of our accounts, and it cannot be
            # proven that no outside party was on the call either: the provider reports
            # the same number on both sides when a ring lands on our own extension. The
            # write path records that call, so this report refuses to conclude anything.
            return AMBIGUOUS, "one_identity_on_both_sides"
        return DEFINITE_INTERNAL_LEG, "both_sides_are_our_identities"

    if shaped == "Incoming":
        if destination_internal:
            return DEFINITE_EXTERNAL_CALL, "outside_caller_to_our_number"
        if source_internal:
            # Our own number reported as the caller of an incoming call is a
            # contradiction, not a customer call: never conclude anything from it.
            return AMBIGUOUS, "incoming_reports_our_own_number_as_caller"
        return AMBIGUOUS, "neither_side_is_our_identity"

    if shaped == "Outgoing":
        if source_internal:
            return DEFINITE_EXTERNAL_CALL, "our_employee_to_outside_number"
        if destination_internal:
            return AMBIGUOUS, "outgoing_reports_an_outside_number_as_caller"
        return AMBIGUOUS, "neither_side_is_our_identity"

    return AMBIGUOUS, "unknown_direction"


def _evidence(facts: dict) -> dict:
    """The names behind the decision: which of ours, and which outside party."""
    internal = []
    for side in ("source", "destination"):
        raw = facts[f"{side}_raw"]
        if not facts[f"{side}_internal"]:
            continue
        user = phonebook.user_of_identity(raw)
        internal.append(
            {
                "side": side,
                "raw": raw,
                "canonical": _canonical(raw),
                "user": user or "",
                "label": phonebook.internal_label(user) if user else "",
            }
        )

    external_raw = _external_side(facts)
    external = None
    if external_raw:
        party = phonebook.resolve(external_raw)
        external = {
            "raw": external_raw,
            "canonical": _canonical(external_raw),
            "name": party.get("name") or "",
            "doctype": party.get("doctype") or "",
            "docname": party.get("docname") or "",
            "ambiguous": bool(party.get("ambiguous")),
        }

    return {
        "internal_identities": internal,
        "external_party": external,
        "source_canonical": _canonical(facts["source_raw"]),
        "destination_canonical": _canonical(facts["destination_raw"]),
    }


def _external_side(facts: dict) -> str:
    """The raw number that belongs to the outside world, or "" when none does."""
    source_internal = facts["source_internal"]
    destination_internal = facts["destination_internal"]
    if source_internal and not destination_internal:
        return facts["destination_raw"]
    if destination_internal and not source_internal:
        return facts["source_raw"]
    return ""


def _canonical(raw: str) -> str:
    """One stable key for a number, for comparison in a report."""
    value = identity(raw, phonebook.settings()["country"])
    return value.canonical or value.display or value.raw


def _call_log_rows(limit: int) -> list[dict]:
    if not frappe.db.exists("DocType", CALL_LOG):
        return []
    # ``from`` and ``to`` are the raw provider values. They are read here and never
    # rewritten: the report has to show what was actually stored.
    fields = ["name", "id", "type", "status", "start_time", "creation", "from", "to"]
    return frappe.get_list(
        CALL_LOG,
        fields=fields,
        order_by="creation asc",
        # 0 means "no limit": the whole historical table is the point of this audit.
        limit_page_length=int(limit) if limit else 0,
    )


def _linked_ids(provider_ids) -> dict:
    """``linkedId`` by provider call id, in one query for the whole page."""
    wanted = sorted({value for value in provider_ids if value})
    if not wanted or not frappe.db.exists("DocType", WEBHOOK_EVENT):
        return {}
    rows = frappe.get_all(
        WEBHOOK_EVENT,
        filters={"provider_call_id": ("in", wanted)},
        fields=["provider_call_id", "linked_id"],
        limit_page_length=0,
    )
    return {row.provider_call_id: row.linked_id for row in rows if row.linked_id}
