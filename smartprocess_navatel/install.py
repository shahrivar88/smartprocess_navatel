"""Install hooks. CRM Call Log rows are CRM data and are not deleted."""

DOCTYPES = (
    "navatel_settings",
    "navatel_user_mapping",
    "navatel_api_log",
    "navatel_webhook_event",
    "navatel_phone_field",
)

# The settings the code expects a saved Navatel Settings document to carry. A missing one
# means the schema on this site is behind the code, which is worth reporting rather than
# guessing about.
REQUIRED_SETTINGS_FIELDS = (
    "crm_base_url",
    "notify_incoming_calls",
    "call_popup_scope",
    "dialer_scope",
    "dial_actions_enabled",
    "cdr_reconciliation_enabled",
    "cdr_reconciliation_lookback_hours",
    "default_country_code",
    "party_resolver_enabled",
    "external_party_display",
    "internal_party_display",
    "phone_match_limit",
    "call_log_callback_enabled",
    "phone_field_allowlist",
)

REQUIRED_MAPPING_FIELDS = (
    "display_name",
    "sip_password",
    "sip_domain_override",
    "sip_server_host_override",
    "sip_port_override",
    "sip_transport_override",
    "sip_register_expires_override",
    "outbound_proxy_host_override",
    "outbound_proxy_port_override",
)


def reload_schema():
    """Apply this app's DocType, Custom Field and Workspace changes without a full migrate.

    ``frappe.reload_doc`` is the standard, targeted way to add new fields to the
    database. Only DocTypes owned by this app are touched, and the CRM Call Log Custom
    Fields are applied through the same idempotent function ``patches.txt`` runs, so a
    site that has not been migrated yet still gets them.
    """
    import frappe

    from smartprocess_navatel.integrations.navatel.form_scripts import sync_form_scripts
    from smartprocess_navatel.navatel_navigation import sync_navatel_sidebars
    from smartprocess_navatel.patches.add_call_log_party_fields import execute as add_party_fields

    for doctype in DOCTYPES:
        frappe.reload_doc("navatel", "doctype", doctype)
    frappe.reload_doc("navatel", "workspace", "navatel")
    add_party_fields()
    frappe.clear_cache()
    frappe.db.commit()

    sidebars = sync_navatel_sidebars()

    settings_fields = sorted(row.fieldname for row in frappe.get_meta("Navatel Settings").fields)
    mapping_fields = sorted(row.fieldname for row in frappe.get_meta("Navatel User Mapping").fields)
    missing = [
        name for name in REQUIRED_SETTINGS_FIELDS if name not in settings_fields
    ] + [
        name for name in REQUIRED_MAPPING_FIELDS if name not in mapping_fields
    ]
    scripts = sync_form_scripts()
    return {
        "navatel_settings_fields": len(settings_fields),
        "navatel_user_mapping_fields": len(mapping_fields),
        "missing": missing,
        "form_scripts": scripts,
        "call_log_party_fields": call_log_party_fields(),
        "sidebars": sidebars,
    }


def call_log_party_fields() -> list[str]:
    """The app-owned Custom Fields that are really present on CRM Call Log right now."""
    import frappe

    from smartprocess_navatel.integrations.navatel.crm_sink import PARTY_FIELDS

    try:
        return [name for name in PARTY_FIELDS if frappe.db.has_column("CRM Call Log", name)]
    except Exception:
        return []


def after_install():
    import frappe

    from smartprocess_navatel.integrations.navatel.form_scripts import sync_form_scripts
    from smartprocess_navatel.navatel_navigation import sync_navatel_sidebars

    frappe.get_single("Navatel Settings").save()
    sync_form_scripts()
    sync_navatel_sidebars()


def before_uninstall():
    return None


def verify():
    import frappe

    from smartprocess_navatel.integrations.navatel.form_scripts import FORM_TARGETS, LIST_TARGETS
    from smartprocess_navatel.www import navatel_my_phone, navatel_phone, navatel_status

    settings = frappe.get_single("Navatel Settings")
    status_context = frappe._dict()
    navatel_status.get_context(status_context)
    phone_context = frappe._dict()
    navatel_phone.get_context(phone_context)
    my_phone_context = frappe._dict()
    navatel_my_phone.get_context(my_phone_context)
    errors = frappe.get_all(
        "Error Log",
        fields=["creation", "method"],
        order_by="creation desc",
        limit=5,
    )
    return {
        "installed_apps": frappe.get_installed_apps(),
        "settings": settings.name,
        "webhook_enabled": int(settings.webhook_enabled or 0),
        "webrtc_enabled": int(settings.webrtc_enabled or 0),
        "sip_server_host": settings.sip_server_host,
        "sip_domain": settings.sip_domain,
        "api_base_url": settings.api_base_url,
        "webhook_public_url": settings.webhook_public_url,
        "workspace": frappe.db.exists("Workspace", "نواتل"),
        "shortcuts": frappe.get_all(
            "Workspace Shortcut",
            filters={"parent": "نواتل"},
            fields=["label", "type", "link_to"],
        ),
        "status_rows": [(row["name"], row["state"]) for row in status_context.rows],
        "phone_registered": bool(phone_context.phone["registered"]),
        "phone_state": phone_context.phone["state"],
        "my_phone": my_phone_context.phone,
        "crm_form_scripts": frappe.get_all(
            "CRM Form Script",
            filters={"dt": ["in", list(FORM_TARGETS) + list(LIST_TARGETS)]},
            fields=["name", "dt", "view", "enabled"],
        ),
        "call_log_party_fields": call_log_party_fields(),
        "recent_errors": [(str(row.creation), row.method) for row in errors],
    }
