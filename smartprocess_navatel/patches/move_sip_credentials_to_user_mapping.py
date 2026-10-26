"""Move the SIP account identity from the shared DocType to the per-user mapping.

Audit result: the shared ``sip_username`` / ``sip_password`` on ``Navatel Settings``
were only ever used to compute a readiness status. No part of this app authenticates
a SIP account with them, so the SIP identity now belongs to ``Navatel User Mapping``,
where every employee can own a different account.

What this patch does:

* It never copies the shared SIP password to any user. The shared value has no
  reliable owner, so every per-user password stays empty and an administrator enters
  it on the mapping itself.
* It derives a register name from a mapping's own extension when SIP is enabled and
  the register name is empty. The extension is already unique per employee, so this
  is deterministic and cannot leak one employee's identity to another.
* It never reads a secret into its report and never prints one.

The deprecated shared fields stay in the database, hidden from the UI, so no stored
value is destroyed and the change stays reversible.
"""

import frappe

MAPPING = "Navatel User Mapping"


def execute():
    filled = _fill_missing_register_names()
    settings = _mapping_counts()
    print(
        "Navatel: SIP identity moved to Navatel User Mapping. "
        f"Register names derived from their own extension: {filled}. "
        f"Enabled mappings: {settings['enabled']}, still missing a SIP password: "
        f"{settings['missing_password']}."
    )


def _fill_missing_register_names() -> int:
    """A mapping's own extension is a safe register name. Nothing is invented."""
    filled = 0
    for row in frappe.get_all(
        MAPPING, filters={"sip_enabled": 1}, fields=["name", "extension", "sip_username"]
    ):
        if (row.sip_username or "").strip():
            continue
        extension = (row.extension or "").strip()
        if not extension:
            continue
        frappe.db.set_value(MAPPING, row.name, "sip_username", extension, update_modified=False)
        filled += 1
    if filled:
        frappe.db.commit()
    return filled


def _mapping_counts() -> dict:
    """Counts only. A password value is never read into this report."""
    from frappe.utils.password import get_decrypted_password

    rows = frappe.get_all(MAPPING, filters={"sip_enabled": 1}, pluck="name")
    missing = sum(
        1
        for name in rows
        if not get_decrypted_password(MAPPING, name, "sip_password", raise_exception=False)
    )
    return {"enabled": len(rows), "missing_password": missing}
