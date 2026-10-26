import frappe

from smartprocess_navatel.integrations.navatel.api import field_labels
from smartprocess_navatel.integrations.navatel.readiness import config_state
from smartprocess_navatel.integrations.navatel.states import READY, TESTED_STATES

no_cache = 1

ROWS = (
    ("api_connectivity_status", "REST API"),
    ("api_auth_status", "احراز هویت"),
    ("cdr_read_status", "CDR"),
    ("missed_calls_status", "تماس‌های بی‌پاسخ"),
    ("webhook_status", "Webhook"),
    ("sip_configuration_status", "تنظیمات SIP"),
    ("webrtc_configuration_status", "تنظیمات WebRTC"),
    ("recording_status", "ضبط مکالمه"),
)


def get_context(context):
    frappe.only_for("System Manager")
    settings = frappe.get_single("Navatel Settings")
    context.title = "گزارش وضعیت اتصال"
    context.rows = [_row(settings, field, name) for field, name in ROWS]
    context.last_webhook = settings.last_webhook_received_at or ""
    context.last_test_result = settings.last_test_result or ""
    context.last_test_at = settings.last_test_at or ""
    context.no_cache = 1


def _row(settings, status_field: str, name: str) -> dict:
    state, missing = config_state(settings, status_field)
    saved = settings.get(status_field)
    if state == READY and saved in TESTED_STATES:
        state = saved
    if missing:
        detail = "فیلدهای لازم خالی است: " + field_labels(missing)
    elif state in TESTED_STATES:
        detail = "نتیجهٔ آخرین تست یا آخرین Webhook دریافتی."
    else:
        detail = "باز کردن این صفحه به نواتل درخواست نمی‌فرستد."
    return {"name": name, "state": state, "detail": detail}
