"""The CRM activity timeline, with the Call Log rows the reader may not see removed.

Why a wrapper and not a filter in the browser
---------------------------------------------
CRM 1.85.1 builds a Lead's or a Deal's activity timeline in
``crm.api.activities.get_activities``. Its ``get_linked_calls`` helper reads ``CRM Call
Log`` through ``frappe.db.get_all`` and ``frappe.qb`` — the two query builders that
deliberately bypass ``permission_query_conditions`` — and each ordinary CRM user may read
every call. Without this module a salesperson who may read a Deal can therefore read its
linked calls in the timeline, including calls routed to a colleague, and neither
``permission_query_conditions`` nor ``has_permission`` is consulted.

How it works
------------
``override_whitelisted_methods`` is Frappe's supported way to put a method in front of
another app's whitelisted method. This module's ``get_activities`` calls CRM's own
function and passes its answer through ``keep_readable_calls``, which drops the Call Log
rows of the second element of the tuple. Everything else — activities, notes, tasks,
attachments — is handed back exactly as CRM produced it.

Nothing is copied from CRM: not the DocType queries, not the payload shape, not the
permission rule. The rule stays in ``permissions.may_read_call_log``, which asks
``frappe.has_permission`` — the very hook the rest of the app is already wired into — so a
list, a document and the timeline can never disagree about who may see a call.

Removing the ``override_whitelisted_methods`` entry in ``hooks.py`` restores CRM's exact
behaviour. No CRM file is edited.
"""

import frappe

from smartprocess_navatel.integrations.navatel import permissions

# The position of the Call Log list inside CRM's own timeline tuple. CRM returns
# ``(activities, calls, notes, tasks, attachments)``; if a future CRM version changes that
# shape, ``_call_rows`` finds no list to filter and the timeline is returned untouched
# rather than mangled.
CALLS_INDEX = 1

# The key CRM puts the Call Log name under, in every row it builds.
NAME_KEY = "name"


@frappe.whitelist(methods=["GET", "POST"])
def get_activities(name: str):
    """``crm.api.activities.get_activities`` with unreadable Call Log rows removed.

    Nothing is swallowed here. A permission check that fails is already answered as «not
    readable» inside ``may_read_call_log``, so this path cannot leak; and an unexpected
    error propagates instead of silently returning the timeline unfiltered.
    """
    from crm.api.activities import get_activities as crm_get_activities

    return keep_readable_calls(crm_get_activities(name))


def keep_readable_calls(timeline):
    """The timeline with only the Call Log rows this user is allowed to read.

    Accepts CRM's tuple (or a list, which is what JSON transport turns the tuple into) and
    returns the same shape. A row whose name is missing is dropped: an unidentifiable call
    cannot be proven readable, and «cannot prove it» must never mean «show it».
    """
    rows = _call_rows(timeline)
    if rows is None:
        return timeline

    kept = [row for row in rows if permissions.may_read_call_log(row.get(NAME_KEY))]
    if len(kept) == len(rows):
        return timeline
    return _with_calls(timeline, kept)


def _call_rows(timeline):
    """The Call Log rows of a timeline, or None when this is not the shape we know."""
    if not isinstance(timeline, (list, tuple)) or len(timeline) <= CALLS_INDEX:
        return None
    rows = timeline[CALLS_INDEX]
    return rows if isinstance(rows, list) else None


def _with_calls(timeline, rows):
    """The timeline with its Call Log element replaced, keeping the original container."""
    if isinstance(timeline, tuple):
        return timeline[:CALLS_INDEX] + (rows,) + timeline[CALLS_INDEX + 1 :]
    replaced = list(timeline)
    replaced[CALLS_INDEX] = rows
    return replaced
