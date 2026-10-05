import frappe

from smartprocess_navatel.integrations.navatel.webrtc import phone_state

no_cache = 1


def get_context(context):
    frappe.only_for("System Manager")
    settings = frappe.get_single("Navatel Settings")
    context.title = "تلفن نواتل"
    context.phone = phone_state(settings)
    context.no_cache = 1
