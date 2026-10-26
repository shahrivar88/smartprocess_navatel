import frappe
from frappe import _

from smartprocess_navatel.integrations.navatel.selfservice import get_my_phone

no_cache = 1


def get_context(context):
    if frappe.session.user == "Guest":
        frappe.throw(_("برای دیدن این صفحه باید وارد شوید"), frappe.PermissionError)
    context.no_cache = 1
    context.title = "تنظیمات تلفن من"
    context.phone = get_my_phone()
