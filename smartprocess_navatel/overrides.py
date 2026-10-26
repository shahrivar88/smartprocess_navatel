"""How the CRM Call Log list reads: which columns it offers, and what they say.

``CRM Call Log`` belongs to Frappe CRM, and this module changes **only how the list
presents a row**. CRM's form, its permissions and its recording proxy are untouched.

``override_doctype_class`` is Frappe's supported, removable way to do that without editing
CRM; removing the ``override_doctype_class`` entry in ``hooks.py`` restores CRM's exact
behaviour. Two jobs live here.

**Columns.** CRM's own default columns lead with ``caller`` and ``receiver`` — two links to
the ``User`` doctype. A customer is never a Frappe User, so on an incoming call those
columns read blank/«Unknown» and hide what the row actually is. ``default_list_data``
replaces them with the resolved ones that ``crm_sink`` writes into app-owned Custom Fields
(added by ``patches.add_call_log_party_fields``). When those fields are not installed yet —
a fresh install before migrate, or a rolled-back patch — CRM's own set is returned unchanged
rather than asking the API for a field that does not exist.

**Row text.** ``default_list_data`` only decides the columns of a view nobody has
customised. A saved view keeps the column list it was saved with, and a view saved before
the app-owned fields existed keeps rendering the raw transport numbers. ``parse_list_data``
therefore presents the numbers as people for such a view too, using the stored resolved
values first and the same central resolver for a row that predates them. The stored
``from``/``to`` are never rewritten — in the database or in the response — and no write of
any kind is issued from this module.
"""

import frappe
from crm.fcrm.doctype.crm_call_log.crm_call_log import CRMCallLog

from smartprocess_navatel.integrations.navatel import crm_sink

# The readable set, used when the app-owned fields exist.
NAVATEL_CALL_LOG_COLUMNS = [
    {"label": "جهت", "type": "Select", "key": "type", "width": "7rem"},
    {"label": "کاربر / داخلی", "type": "Data", "key": "navatel_internal_label", "width": "12rem"},
    {"label": "طرف تماس", "type": "Data", "key": "navatel_party_label", "width": "14rem"},
    {"label": "شماره طرف تماس", "type": "Data", "key": "navatel_party_number", "width": "11rem"},
    {"label": "وضعیت", "type": "Select", "key": "status", "width": "9rem"},
    {"label": "مدت", "type": "Duration", "key": "duration", "width": "6rem"},
    {"label": "زمان", "type": "Datetime", "key": "creation", "width": "9rem"},
]

# ``rows`` is the field list the CRM list API fetches. A column whose key is not in this
# list renders empty, so the app-owned fields have to be added here as well as above.
NAVATEL_CALL_LOG_ROWS = ("navatel_internal_label", "navatel_party_label", "navatel_party_number")


def resolved_columns_available() -> bool:
    """Are the app-owned Custom Fields on CRM Call Log installed?"""
    try:
        return bool(frappe.db.has_column("CRM Call Log", "navatel_party_label"))
    except Exception:
        return False


class NavatelCRMCallLog(CRMCallLog):
    """CRM Call Log with a column set that makes the business meaning obvious."""

    @staticmethod
    def default_list_data():
        data = CRMCallLog.default_list_data()
        if not resolved_columns_available():
            return data
        data["columns"] = [dict(column) for column in NAVATEL_CALL_LOG_COLUMNS]
        rows = list(data.get("rows") or [])
        for fieldname in NAVATEL_CALL_LOG_ROWS:
            if fieldname not in rows:
                rows.append(fieldname)
        data["rows"] = rows
        return data

    @staticmethod
    def parse_list_data(calls):
        """CRM's own row decoration, then the Navatel presentation of every row.

        ``default_list_data`` only decides the columns of a view a user has never
        customised. A saved view ("CRM View Settings") keeps whatever column list it was
        saved with — and a view saved before the app-owned fields existed keeps showing
        the raw transport numbers. Presenting the rows here fixes what such a view
        *reads* without touching what it *stored*: ``from``/``to`` keep their value in the
        database, and this method issues no write of any kind.
        """
        calls = CRMCallLog.parse_list_data(calls)
        if not calls or not resolved_columns_available():
            return calls
        return [present_call_row(call) for call in calls]


def present_call_row(call):
    """One list row whose transport numbers read as people.

    The stored resolved values are used as they are. A row that predates them — created
    before the app-owned fields existed — is resolved here, read-only, so a historical
    row reads like a call too. Nothing is guessed, nothing is written, and a row that
    cannot be presented is returned exactly as CRM produced it.
    """
    direction = _text(call.get("type"))
    source = _text(call.get("from"))
    destination = _text(call.get("to"))
    if direction not in ("Incoming", "Outgoing") or not source or not destination:
        return call

    other_side = _text(call.get("navatel_party_label")) or _text(call.get("navatel_party_number"))
    our_side = _text(call.get("navatel_internal_label"))
    if not other_side or not our_side:
        values = crm_sink.party_presentation(direction, source, destination)
        for fieldname, value in values.items():
            # Assigning to the response is not a write: the field stays empty in the
            # database until this app fills it for a call it actually ingests.
            if not _text(call.get(fieldname)):
                call[fieldname] = value
        other_side = other_side or _text(values.get("navatel_party_label")) or _text(
            values.get("navatel_party_number")
        )
        our_side = our_side or _text(values.get("navatel_internal_label"))

    if not other_side or not our_side:
        return call
    if direction == "Outgoing":
        call["from"], call["to"] = our_side, other_side
    else:
        call["from"], call["to"] = other_side, our_side
    return call


def _text(value) -> str:
    return "" if value is None else str(value).strip()
