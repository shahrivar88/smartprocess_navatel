"""Ship Click-to-Call and the incoming-call popup into Frappe CRM.

Frappe CRM supports server-stored Form Scripts (``CRM Form Script``) that the CRM
SPA downloads and evaluates in the browser. This is an official, build-free
extension point, so no CRM file is edited and the feature survives CRM upgrades.

This module keeps one Form Script per target DocType in sync with the template.
"""

import os

import frappe

DOCTYPE = "CRM Form Script"
PREFIX = "Navatel — "
TARGETS = ("CRM Lead", "CRM Deal", "Contact", "CRM Organization")
TEMPLATE_FILE = "form_script_template.js"


def sync_form_scripts():
    """Create or refresh the Navatel Form Scripts. Safe to run any number of times."""
    if not frappe.db or not frappe.db.exists("DocType", DOCTYPE):
        return []

    template = _template()
    synced = []
    for doctype in TARGETS:
        if not frappe.db.exists("DocType", doctype):
            continue
        synced.append(_sync_one(doctype, template))
    frappe.db.commit()
    return synced


def _sync_one(doctype: str, template: str) -> str:
    name = PREFIX + doctype
    script = template.replace("__CLASS__", doctype.replace(" ", "")).replace("__DOCTYPE__", doctype)

    if frappe.db.exists(DOCTYPE, name):
        doc = frappe.get_doc(DOCTYPE, name)
        if (
            doc.dt == doctype
            and doc.view == "Form"
            and doc.enabled
            and doc.script == script
        ):
            return name
        doc.dt = doctype
        doc.view = "Form"
        doc.enabled = 1
        doc.script = script
        doc.save(ignore_permissions=True)
        return name

    frappe.get_doc(
        {
            "doctype": DOCTYPE,
            "name": name,
            "dt": doctype,
            "view": "Form",
            "enabled": 1,
            "is_standard": 0,
            "script": script,
        }
    ).insert(ignore_permissions=True)
    return name


def _template() -> str:
    path = os.path.join(os.path.dirname(__file__), TEMPLATE_FILE)
    with open(path, encoding="utf-8") as handle:
        return handle.read()
