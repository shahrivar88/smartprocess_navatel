"""Fill defaults for new Navatel Settings fields and replace the old English status values.

Existing values are never overwritten, except status fields, which are recalculated.
"""

import frappe

from smartprocess_navatel.integrations.navatel.readiness import STATUS_RULES, refresh_statuses


def execute():
    stored = frappe.db.get_singles_dict("Navatel Settings")
    meta = frappe.get_meta("Navatel Settings")
    defaults = {
        df.fieldname: df.default
        for df in meta.fields
        if df.default is not None and df.fieldname not in STATUS_RULES and stored.get(df.fieldname) is None
    }
    if defaults:
        frappe.db.set_single_value("Navatel Settings", defaults, update_modified=False)

    settings = frappe.get_single("Navatel Settings")
    refresh_statuses(settings)
    frappe.db.set_single_value(
        "Navatel Settings",
        {field: settings.get(field) for field in STATUS_RULES},
        update_modified=False,
    )
