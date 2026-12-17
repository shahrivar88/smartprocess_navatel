"""Ship the «تماس» action into Frappe CRM, and keep it in sync.

Frappe CRM supports server-stored Form Scripts and List Scripts (``CRM Form Script``
with ``Apply To = Form | List``) that its single-page app downloads and evaluates in the
browser. This is an official, build-free extension point, so no CRM file is edited and the
feature survives CRM upgrades.

Two contracts matter, and both are stated by CRM's own frontend:

* a **Form** script is only evaluated when its text contains ``setupForm(`` — CRM looks
  for that literal name and silently skips everything else. The function is called with
  ``{ doc, toast, call, router, ... }`` and returns ``{ actions: [{ label, onClick }] }``.
* a **List** script must define ``setupList``, is called with ``{ list, call, toast,
  $dialog, $socket, router }`` and returns ``{ actions, bulk_actions }``. CRM renders list
  rows itself and offers no per-row slot, so a call-back is a bulk (selection) action.

This module keeps one script per target DocType and per view in sync with its template.
It only ever writes the documents it owns, keyed by the ``Navatel — `` name prefix.
"""

import os

import frappe

DOCTYPE = "CRM Form Script"
PREFIX = "Navatel — "

VIEW_FORM = "Form"
VIEW_LIST = "List"

# Labels differ by purpose: a party page calls the party, a call log calls the party back.
CALL_LABEL = "تماس"
CALLBACK_LABEL = "تماس مجدد"

# DocTypes that receive the call action on their own form. Every entry is either a CRM
# page that renders Form Scripts (CRM Lead, CRM Deal, Contact, CRM Organization) or a
# record CRM opens in its generic modal, which renders them too (CRM Call Log).
FORM_TARGETS = ("CRM Lead", "CRM Deal", "Contact", "CRM Organization", "CRM Call Log")
# DocTypes that receive the call-back action on their list.
LIST_TARGETS = ("CRM Call Log",)

# Kept as the public name for "the DocTypes this app extends in CRM".
TARGETS = FORM_TARGETS

FORM_TEMPLATE_FILE = "form_script_template.js"
LIST_TEMPLATE_FILE = "list_script_template.js"


def sync_form_scripts():
    """Create or refresh the Navatel scripts. Safe to run any number of times."""
    if not frappe.db or not frappe.db.exists("DocType", DOCTYPE):
        return []

    form_template = _template(FORM_TEMPLATE_FILE)
    list_template = _template(LIST_TEMPLATE_FILE)

    synced = []
    for doctype in FORM_TARGETS:
        if not _installed(doctype):
            continue
        synced.append(_sync_one(doctype, VIEW_FORM, _form_script(doctype, form_template)))
    for doctype in LIST_TARGETS:
        if not _installed(doctype):
            continue
        synced.append(_sync_one(doctype, VIEW_LIST, _list_script(doctype, list_template)))
    frappe.db.commit()
    return synced


def _installed(doctype: str) -> bool:
    return bool(frappe.db.exists("DocType", doctype))


def _form_script(doctype: str, template: str) -> str:
    label = CALLBACK_LABEL if doctype == "CRM Call Log" else CALL_LABEL
    return template.replace("__DOCTYPE__", doctype).replace("__CALL_LABEL__", label)


def _list_script(doctype: str, template: str) -> str:
    label = CALLBACK_LABEL if doctype == "CRM Call Log" else CALL_LABEL
    return template.replace("__DOCTYPE__", doctype).replace("__CALL_LABEL__", label)


def _sync_one(doctype: str, view: str, script: str) -> str:
    name = f"{PREFIX}{doctype} ({view})" if view == VIEW_LIST else f"{PREFIX}{doctype}"
    if frappe.db.exists(DOCTYPE, name):
        doc = frappe.get_doc(DOCTYPE, name)
        if doc.dt == doctype and doc.view == view and doc.enabled and doc.script == script:
            return name
        doc.dt = doctype
        doc.view = view
        doc.enabled = 1
        doc.script = script
        doc.save(ignore_permissions=True)
        return name

    frappe.get_doc(
        {
            "doctype": DOCTYPE,
            "name": name,
            "dt": doctype,
            "view": view,
            "enabled": 1,
            "is_standard": 0,
            "script": script,
        }
    ).insert(ignore_permissions=True)
    return name


def remove_obsolete_scripts():
    """Delete only the scripts this app created and no longer ships.

    A synced script whose target was dropped leaves a stale action in the CRM UI, and the
    CRM Form Script list is not something an operator should have to clean by hand. Only
    names carrying this app's prefix are considered.
    """
    wanted = {
        *(f"{PREFIX}{doctype}" for doctype in FORM_TARGETS),
        *(f"{PREFIX}{doctype} ({VIEW_LIST})" for doctype in LIST_TARGETS),
    }
    existing = frappe.get_all(DOCTYPE, filters={"name": ["like", f"{PREFIX}%"]}, pluck="name")
    removed = [name for name in existing if name not in wanted]
    for name in removed:
        frappe.delete_doc(DOCTYPE, name, ignore_permissions=True, force=True)
    if removed:
        frappe.db.commit()
    return removed


def _template(filename: str = FORM_TEMPLATE_FILE) -> str:
    # Only a file name is accepted: the templates live next to this module and a
    # caller must never be able to walk out of it.
    path = os.path.join(os.path.dirname(__file__), os.path.basename(filename))
    with open(path, encoding="utf-8") as handle:
        return handle.read()
