"""Keep the Navatel desk navigation stable inside the module.

Frappe builds the desk sidebar from two independent sources, and both are offered for
the same Navatel routes:

1. ``Workspace Sidebar`` documents. ``create_workspace_sidebar_for_workspaces`` makes one
   per public Workspace from that Workspace's **shortcuts**. The Navatel workspace has
   its own row, titled «نواتل». Such a row is only created once, so it silently keeps a
   shortcut set that is older than the Workspace itself.
2. ``auto_generate_sidebar_from_module`` builds an in-memory sidebar for every module
   that has no ``Workspace Sidebar`` **named exactly like the module**. That row is
   derived from the module's Workspace/DocType/Report/Page entities and caps DocTypes at
   three, so it can never list four Navatel DocTypes.

Because the two rows disagreed, the menu changed while the user moved around the module:
the workspace row was missing ``Navatel API Log``, and the derived row had no stable
Home entry. This module makes both rows carry the same item list and creates the
module-named row, so Frappe stops deriving a separate, incomplete one.

The sync is idempotent: it rewrites a row only when its items actually differ.
"""

import frappe

WORKSPACE = "نواتل"
MODULE = "Navatel"
MODULE_SIDEBAR_TITLE = "Navatel"
WORKSPACE_SIDEBAR_TITLE = WORKSPACE
APP = "smartprocess_navatel"
HEADER_ICON = "phone"

# The single navigation the module must always show, in order. Labels match the
# Workspace shortcuts so a regenerated workspace row stays identical.
NAVATEL_NAVIGATION = (
    {"label": "خانه", "link_type": "Workspace", "link_to": WORKSPACE, "type": "Link", "icon": "home"},
    {
        "label": "تنظیمات نواتل",
        "link_type": "DocType",
        "link_to": "Navatel Settings",
        "type": "Link",
        "icon": "settings",
    },
    {
        "label": "نگاشت کاربران/داخلی‌ها",
        "link_type": "DocType",
        "link_to": "Navatel User Mapping",
        "type": "Link",
        "icon": "users",
    },
    {
        "label": "لاگ تماس‌ها و API",
        "link_type": "DocType",
        "link_to": "Navatel API Log",
        "type": "Link",
        "icon": "file-text",
    },
    {
        "label": "رویدادهای Webhook",
        "link_type": "DocType",
        "link_to": "Navatel Webhook Event",
        "type": "Link",
        "icon": "list",
    },
)

_ITEM_FIELDS = ("label", "link_type", "link_to", "type", "icon")


def sync_navatel_sidebars() -> dict:
    """Make both Navatel sidebar rows carry the same, complete navigation."""
    return {
        title: _ensure_sidebar(title)
        for title in (MODULE_SIDEBAR_TITLE, WORKSPACE_SIDEBAR_TITLE)
    }


def _ensure_sidebar(title: str) -> str:
    exists = bool(frappe.db.exists("Workspace Sidebar", title))
    doc = frappe.get_doc("Workspace Sidebar", title) if exists else frappe.new_doc("Workspace Sidebar")
    if exists and _is_current(doc):
        return "unchanged"

    doc.title = title
    doc.module = MODULE
    doc.app = APP
    doc.standard = 1
    doc.header_icon = HEADER_ICON
    doc.set("items", [])
    for item in NAVATEL_NAVIGATION:
        # ``idx`` is left to Frappe: setting it here collides with the index the child
        # table assigns on append and makes the stored order unstable.
        doc.append("items", dict(item))
    doc.flags.ignore_permissions = True
    doc.save()
    return "updated" if exists else "created"


def _is_current(doc) -> bool:
    if doc.module != MODULE or doc.app != APP or not doc.standard:
        return False
    current = [
        {field: row.get(field) for field in _ITEM_FIELDS}
        for row in doc.items
        if row.type != "Section Break"
    ]
    expected = [{field: item[field] for field in _ITEM_FIELDS} for item in NAVATEL_NAVIGATION]
    return current == expected
