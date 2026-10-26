"""One explicitly allowed extra phone field for the Navatel phonebook.

The phonebook never scans a DocType for anything phone-shaped. A System Manager adds
a row here and only then does the resolver read that field. Validation runs on save so
a typo cannot silently disable a number.
"""

from frappe.model.document import Document


class NavatelPhoneField(Document):
    def validate(self):
        from smartprocess_navatel.integrations.navatel.phonebook import validate_allowlist_row

        validate_allowlist_row(self)
