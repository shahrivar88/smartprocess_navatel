"""Test buttons. No test places a call. SIP and WebRTC checks never register a device."""

import json

import frappe
from frappe import _

from smartprocess_navatel.integrations.navatel.api import failure_detail, field_labels, read_cdr, read_missed
from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient
from smartprocess_navatel.integrations.navatel.config import all_secrets, load_config
from smartprocess_navatel.integrations.navatel.readiness import config_state
from smartprocess_navatel.integrations.navatel.states import CONNECTED, DISABLED, ERROR, READY, indicator

SETTINGS = "Navatel Settings"

CHECK_TITLES = {
    "api_connectivity_status": "تست اتصال API",
    "api_auth_status": "تست احراز هویت",
    "cdr_read_status": "تست دریافت CDR",
    "missed_calls_status": "تست تماس‌های بی‌پاسخ",
    "webhook_status": "بررسی Webhook",
    "sip_configuration_status": "بررسی تنظیمات SIP",
    "webrtc_configuration_status": "بررسی تنظیمات WebRTC",
    "recording_status": "بررسی تنظیمات ضبط مکالمه",
}

NOT_REGISTERED_NOTE = "این بررسی فقط تنظیمات را می‌سنجد و هیچ دستگاهی را ثبت (Register) نمی‌کند."

# A readiness check must never claim «متصل». These notes say exactly what the check
# proved, so a configured-but-not-yet-live service reads honestly.
READY_NOTES = {
    "webhook_status": "کلید و روش احراز هویت تنظیم است. تا دریافت یک Webhook معتبر، وضعیت «متصل» نمی‌شود.",
    "recording_status": "تنظیمات ضبط کامل است. دانلود واقعی فقط با فراخوانی یک فایل ضبط موجود انجام می‌شود.",
}



def test_api_connectivity() -> dict:
    return _run("api_connectivity_status", _probe_base_url)


def test_authentication() -> dict:
    return _run("api_auth_status", lambda: _auth_outcome(read_cdr(full=False, offset=None, filters={})))


def test_cdr_read() -> dict:
    return _run("cdr_read_status", lambda: _data_outcome(read_cdr(full=False, offset=None, filters={})))


def test_missed_calls() -> dict:
    return _run("missed_calls_status", lambda: _data_outcome(read_missed(offset=None, filters={})))


def test_sip_configuration() -> dict:
    return _run("sip_configuration_status", None)


def test_webrtc_configuration() -> dict:
    return _run("webrtc_configuration_status", None)


def test_webhook_configuration() -> dict:
    """Readiness only. «متصل» is set by an accepted webhook, never by this check."""
    return _run("webhook_status", None)


def test_recording_configuration() -> dict:
    """Readiness only. A real download needs one existing recording and is not run here."""
    return _run("recording_status", None)


def _run(status_field: str, live_test) -> dict:
    frappe.only_for("System Manager")
    settings = frappe.get_single(SETTINGS)
    state, missing = config_state(settings, status_field)
    if state == DISABLED:
        return _store(status_field, state, "اتصال نواتل یا این بخش غیرفعال است. تستی انجام نشد.")
    if state != READY:
        return _store(status_field, state, "فیلدهای لازم خالی است: " + field_labels(missing))
    if live_test is None:
        note = READY_NOTES.get(status_field, "تنظیمات کامل است. " + NOT_REGISTERED_NOTE)
        return _store(status_field, READY, note)
    try:
        state, detail = live_test()
    except frappe.ValidationError as exc:
        _drop_last_message()
        state, detail = ERROR, str(exc)
    return _store(status_field, state, detail)


def _probe_base_url() -> tuple[str, str]:
    config = load_config()
    result = NavatelClient(config.api_base_url, timeout=config.request_timeout, secrets=all_secrets()).request(
        "GET", "/", auth=False
    )
    if result.status is None:
        return ERROR, "پاسخی از سرور دریافت نشد: " + (result.error or "")
    return CONNECTED, f"سرور پاسخ داد (HTTP {result.status})."


def _auth_outcome(result: HttpResult) -> tuple[str, str]:
    if result.status in {401, 403}:
        return ERROR, f"توکن API پذیرفته نشد (HTTP {result.status})."
    if _ok(result):
        return CONNECTED, f"توکن API پذیرفته شد (HTTP {result.status})."
    return ERROR, _failure_text(result)


def _data_outcome(result: HttpResult) -> tuple[str, str]:
    if not _ok(result):
        return ERROR, _failure_text(result)
    try:
        data = json.loads(result.body or "null")
    except json.JSONDecodeError:
        return ERROR, f"پاسخ سرور JSON نیست (HTTP {result.status})."
    count = _record_count(data)
    suffix = f"، {count} رکورد" if count is not None else ""
    return CONNECTED, f"پاسخ دریافت شد (HTTP {result.status}{suffix})."


def _ok(result: HttpResult) -> bool:
    return bool(result.status) and 200 <= result.status < 300


def _failure_text(result: HttpResult) -> str:
    if result.status is None:
        return "پاسخی از سرور دریافت نشد: " + (result.error or "")
    reason = failure_detail(result)
    reason = f" پاسخ نواتل: {reason}" if reason else ""
    if result.status in {401, 403}:
        return f"توکن API پذیرفته نشد (HTTP {result.status}).{reason}"
    return f"پاسخ غیرمنتظره از سرور (HTTP {result.status}).{reason}"


def _record_count(data) -> int | None:
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict):
        for key in ("cdrs", "data", "result", "records", "items"):
            if isinstance(data.get(key), list):
                return len(data[key])
    return None


def _store(status_field: str, state: str, detail: str) -> dict:
    title = CHECK_TITLES.get(status_field, status_field)
    frappe.db.set_single_value(
        SETTINGS,
        {
            status_field: state,
            "last_test_result": f"{title}: {state} — {detail}"[:500],
            "last_test_at": frappe.utils.now(),
        },
    )
    return {"status": state, "detail": detail, "title": title, "indicator": indicator(state)}


def _drop_last_message():
    log = getattr(frappe.local, "message_log", None)
    if log:
        log.pop()


# One key per service shown next to its status in Navatel Settings.
SERVICE_TESTS = {
    "rest_api": ("api_connectivity_status", test_api_connectivity),
    "authentication": ("api_auth_status", test_authentication),
    "cdr": ("cdr_read_status", test_cdr_read),
    "missed_calls": ("missed_calls_status", test_missed_calls),
    "webhook": ("webhook_status", test_webhook_configuration),
    "sip": ("sip_configuration_status", test_sip_configuration),
    "webrtc": ("webrtc_configuration_status", test_webrtc_configuration),
    "recording": ("recording_status", test_recording_configuration),
}


def run_service_test(service: str) -> dict:
    """Run exactly one service check. Nothing else on Navatel Settings is touched."""
    frappe.only_for("System Manager")
    entry = SERVICE_TESTS.get((service or "").strip())
    if not entry:
        frappe.throw(_("سرویس ناشناخته: {0}").format(frappe.utils.escape_html(str(service))))
    return entry[1]()
