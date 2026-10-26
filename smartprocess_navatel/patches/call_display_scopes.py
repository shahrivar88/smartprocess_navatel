"""Move «نمایش و اعلان تماس» onto stable codes, and fill the settings an upgrade added.

An earlier version stored the Persian option text itself as the value of a display scope.
It is rewritten as the stable code that same choice now means, so nothing an operator
picked changes effect. A field this upgrade added has no value in an existing row, so it
takes the default its own DocType declares. A value that is already a code is left exactly
as it is, and a schema that is behind the code is skipped instead of guessed at.

``frappe.db.set_single_value`` is used on purpose: the values being written are already
this DocType's own options, and going through a document save would run the whole settings
validation for a change that is only a storage spelling.
"""

import frappe

from smartprocess_navatel.integrations.navatel.mapping import (
    LEGACY_SURFACE_SCOPES,
    SURFACE_SCOPES,
)

SETTINGS = "Navatel Settings"

# The Select scopes. Stored as one of the stable codes; an older row stored the label.
SCOPE_FIELDS = ("call_popup_scope", "dialer_scope")
# The Check added by the same upgrade. Missing means «not saved yet», not «off».
CHECK_FIELDS = ("dial_actions_enabled",)


def execute():
    meta = frappe.get_meta(SETTINGS)
    row = frappe.db.get_singles_dict(SETTINGS)
    updates = {}

    for fieldname in SCOPE_FIELDS:
        field = meta.get_field(fieldname)
        if not field:
            # The schema is behind the code. There is nothing to migrate, and writing a
            # value for a field the DocType does not define would invent a row.
            continue
        offered = [line.strip() for line in (field.options or "").splitlines() if line.strip()]
        if not any(value in SURFACE_SCOPES for value in offered):
            # The migration that adds the stable codes has not been applied to this
            # DocType, so there is no code this site could accept yet.
            continue

        stored = (row.get(fieldname) or "").strip()
        code = LEGACY_SURFACE_SCOPES.get(stored) or (stored if stored in SURFACE_SCOPES else "")
        if not code:
            # Never chosen, or a value this build does not recognise: the field's own
            # declared default is the only defensible answer.
            code = (field.default or "").strip()
        if not code or code not in offered or stored == code:
            continue
        updates[fieldname] = code
        frappe.logger("navatel").info("Navatel Settings %s: %r -> %r", fieldname, stored, code)

    for fieldname in CHECK_FIELDS:
        if meta.has_field(fieldname) and row.get(fieldname) is None:
            updates[fieldname] = 1

    if updates:
        frappe.db.set_single_value(SETTINGS, updates, update_modified=False)

    return updates
