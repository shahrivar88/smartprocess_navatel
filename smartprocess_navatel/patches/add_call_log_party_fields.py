"""Add the resolved-party Custom Fields on ``CRM Call Log``.

Additive and idempotent. The fields hold the *resolved* view of a call — who the internal
side is and who the outside party is — so the CRM list can be read by a business user.
They never replace the raw provider values in ``from``/``to``, and they are never
backfilled into historical rows by this patch: existing Call Logs keep exactly the data
they already had until a backfill is explicitly approved.
"""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

DOCTYPE = "CRM Call Log"

CUSTOM_FIELDS = {
    DOCTYPE: [
        {
            "fieldname": "navatel_internal_label",
            "label": "کاربر / داخلی",
            "fieldtype": "Data",
            "read_only": 1,
            "no_copy": 1,
        },
        {
            "fieldname": "navatel_party_label",
            "label": "طرف تماس",
            "fieldtype": "Data",
            "read_only": 1,
            "no_copy": 1,
        },
        {
            "fieldname": "navatel_party_number",
            "label": "شماره طرف تماس",
            "fieldtype": "Data",
            "read_only": 1,
            "no_copy": 1,
        },
        {
            "fieldname": "navatel_callback_number",
            "label": "شماره تماس مجدد",
            "fieldtype": "Data",
            "read_only": 1,
            "no_copy": 1,
        },
        {
            "fieldname": "navatel_party_doctype",
            "label": "نوع رکورد طرف تماس",
            "fieldtype": "Data",
            "read_only": 1,
            "hidden": 1,
            "no_copy": 1,
        },
        {
            "fieldname": "navatel_party_docname",
            "label": "شناسه رکورد طرف تماس",
            "fieldtype": "Data",
            "read_only": 1,
            "hidden": 1,
            "no_copy": 1,
        },
    ]
}


def execute():
    if not frappe.db.exists("DocType", DOCTYPE):
        return
    create_custom_fields(CUSTOM_FIELDS, update=True, ignore_validate=True)
    frappe.clear_cache(doctype=DOCTYPE)
    frappe.db.commit()
