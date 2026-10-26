"""Who may read a CRM Call Log: the call's own people, and nothing more.

Why this exists
---------------
Frappe CRM ships ``CRM Call Log`` with a plain role permission: every ``Sales User`` may
read every call. On a shared queue that means a salesperson can open the CRM, remove the
list filter, or call the API directly and read the calls of a colleague — the number, the
customer, the recording. A client-side filter or a saved view cannot fix that, because
the row is already in the response by the time the browser filters it.

So the rule is enforced where Frappe enforces every other permission, through the two
hooks Frappe itself provides for a scripted DocType permission:

* ``permission_query_conditions`` narrows every ``frappe.get_list`` /
  ``frappe.desk.reportview`` query, which is what the CRM list API
  (``crm.api.doc.get_data``), the Desk list, the report view and CSV export all use.
* ``has_permission`` refuses a single document, which is what an explicit
  ``frappe.has_permission("CRM Call Log", "read", name)``,
  ``frappe.client.get`` and CRM's own ``get_call_log`` rely on.

Both are Frappe's supported extension points. No CRM file is edited, no DocPerm is
rewritten and no core permission is monkey patched, so removing the two entries in
``hooks.py`` restores CRM's exact behaviour.

The rule
--------
* ``System Manager`` and ``Sales Manager`` see every call. Management access that already
  exists is never taken away by this module.
* Everyone else sees a call only when they are one of its people: the routed ``receiver``
  of an incoming call, the ``caller`` of an outgoing one, or the ``owner``.
* A call whose people are all empty — an unmapped extension, or a row created before the
  routing existed — is therefore not shown to a normal user. It is not hidden from
  management. No row is backfilled or deleted to make this work.

``Administrator`` is never reached: Frappe answers ``True`` for that user before any hook
runs, so a management account always sees everything.

Ownership is read from canonical stored fields (``receiver`` / ``caller`` / ``owner``),
never from a display label. A label is text a user can read, not an identity.
"""

import frappe

CALL_LOG = "CRM Call Log"

# Roles that keep the full view. A management role that already existed is left untouched:
# this module only ever *removes* access from a user who is not one of the call's people.
MANAGEMENT_ROLES = ("System Manager", "Sales Manager")

# The fields that name the people of a call. ``receiver`` is the routed employee of an
# incoming call, ``caller`` the operator of an outgoing one, and ``owner`` the record's
# creator. Read in this order and compared case-insensitively, like Frappe's own
# ``if_owner`` rule.
OWNERSHIP_FIELDS = ("receiver", "caller", "owner")

# What is refused for a non-owner. ``create`` is deliberately absent: a new call log has
# no people yet, and refusing it would block the write path that gives it its ``receiver``.
# ``write`` and ``delete`` are included because a read-only rule would be undone by a user
# who simply reassigns the row to themselves first.
ENFORCED_PERMISSIONS = frozenset(
    {"read", "select", "report", "export", "print", "email", "write", "delete"}
)


def get_call_log_permission_query_conditions(user: str | None = None, doctype: str | None = None) -> str:
    """The SQL that narrows every list query to the calls this user may see.

    Returns an empty string for a management user, which is how Frappe is told to add no
    restriction at all. The user is escaped by ``frappe.db.escape(..., percent=False)``:
    the value is compared with ``=``, so a ``%`` or ``_`` inside an email must be left
    alone rather than escaped into a literal that matches nothing.
    """
    user = user or frappe.session.user
    if sees_every_call(user):
        return ""

    escaped = frappe.db.escape(user, percent=False)
    conditions = [
        f"`tab{CALL_LOG}`.`{fieldname}` = {escaped}" for fieldname in OWNERSHIP_FIELDS
    ]
    return "(" + " or ".join(conditions) + ")"


def has_call_log_permission(doc, ptype="read", user=None, debug=False) -> bool:
    """May this user do ``ptype`` on this one call?

    Frappe calls this after its own role check and lets a controller only *deny*, so a
    ``True`` here never grants anything that the DocPerm did not already allow. A hook
    that raised or returned ``None`` would silently deny; this one always returns a bool.
    """
    if ptype not in ENFORCED_PERMISSIONS:
        return True

    user = user or frappe.session.user
    if sees_every_call(user):
        return True
    return is_one_of_the_call_people(doc, user)


def sees_every_call(user: str | None) -> bool:
    """Is this user allowed the full Call Log view? Never true for ``Guest``."""
    if not user:
        return False
    if user == "Administrator":
        return True
    try:
        roles = set(frappe.get_roles(user))
    except Exception:
        return False
    return bool(roles.intersection(MANAGEMENT_ROLES))


def is_one_of_the_call_people(doc, user: str) -> bool:
    """Is ``user`` the receiver, the caller or the owner of this call?

    An empty field never matches, so a call with no routed user belongs to nobody and is
    shown to management only. Nothing here is guessed from a label or a display value.
    """
    wanted = user.lower()
    for fieldname in OWNERSHIP_FIELDS:
        value = doc.get(fieldname) if hasattr(doc, "get") else None
        if value and str(value).lower() == wanted:
            return True
    return False


def may_read_call_log(docname: str, user: str | None = None) -> bool:
    """The one answer to «may this user read this call?», for a reader outside Frappe's hooks.

    ``permission_query_conditions`` and ``has_permission`` cover every query and every
    document Frappe itself loads. A caller that builds its own SQL — CRM's activity
    timeline reads Call Log through ``frappe.db.get_all`` and ``frappe.qb`` — bypasses both,
    so it has to ask this question itself. It asks it *here*, by name, so the timeline
    filter and the two hooks can never disagree: this function deliberately goes through
    ``frappe.has_permission``, which is what the hooks are wired into, instead of
    re-implementing the rule a second time.

    A permission check that raises is never a permission granted: it answers False.
    """
    if not docname:
        return False
    try:
        return bool(frappe.has_permission(CALL_LOG, "read", docname, user=user))
    except Exception:
        return False
