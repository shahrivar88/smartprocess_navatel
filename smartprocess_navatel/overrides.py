"""Navatel-meaningful default columns for the CRM Call Log list.

``CRM Call Log`` belongs to Frappe CRM. Its default list columns are produced by
``CRMCallLog.default_list_data`` and lead with ``caller`` and ``receiver`` — two links to
the ``User`` doctype. A Navatel customer is never a Frappe User, so on every incoming
call those columns read blank/«Unknown» and hide what the row actually is.

``override_doctype_class`` is Frappe's supported, removable way to change that without
editing CRM. This class subclasses CRM's controller and changes **only** the default
column list; CRM's own ``rows`` list, its form, its permissions and its recording proxy
are untouched. No core file is edited, no Property Setter and no custom field is added.
Removing the ``override_doctype_class`` entry in ``hooks.py`` restores CRM's exact
behaviour.

A customer *name* cannot appear here: CRM's list renderer only knows DocType fields, and
a name would need a computed column that the list does not support. The linked
Lead/Deal/Contact is reachable from the row itself.
"""

from crm.fcrm.doctype.crm_call_log.crm_call_log import CRMCallLog

# Only keys that already exist in CRM's default ``rows`` are used, so nothing the list
# renderer asks for goes missing.
NAVATEL_CALL_LOG_COLUMNS = [
    {"label": "جهت", "type": "Select", "key": "type", "width": "7rem"},
    {"label": "وضعیت", "type": "Select", "key": "status", "width": "9rem"},
    {"label": "از شماره", "type": "Data", "key": "from", "width": "10rem"},
    {"label": "به شماره", "type": "Data", "key": "to", "width": "10rem"},
    {"label": "مدت", "type": "Duration", "key": "duration", "width": "6rem"},
    {"label": "زمان", "type": "Datetime", "key": "creation", "width": "9rem"},
]


class NavatelCRMCallLog(CRMCallLog):
    """CRM Call Log with a column set that makes the business meaning obvious."""

    @staticmethod
    def default_list_data():
        data = CRMCallLog.default_list_data()
        data["columns"] = [dict(column) for column in NAVATEL_CALL_LOG_COLUMNS]
        return data
