"""Operation-specific Navatel REST calls and Click-to-Dial."""

import frappe
from frappe import _

from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient, click_to_dial_payload
from smartprocess_navatel.integrations.navatel.config import NavatelConfig, all_secrets, load_config
from smartprocess_navatel.integrations.navatel.endpoints import (
    ENDPOINT_PLACEHOLDERS,
    EndpointError,
    render_endpoint,
)
from smartprocess_navatel.integrations.navatel.mapping import (
    REASON_MULTIPLE,
    REASON_NONE,
    resolve_from_number,
    resolve_user_from,
)
from smartprocess_navatel.integrations.navatel.normalization import format_for_dial
from smartprocess_navatel.integrations.navatel.recording import assert_trusted_recording_path

OPERATION_FIELDS = {
    "connectivity": ("api_base_url", "request_timeout"),
    "auth": ("api_base_url", "api_token", "tenant", "cdr_logs_endpoint", "request_timeout"),
    "cdr": ("api_base_url", "api_token", "tenant", "cdr_logs_endpoint", "request_timeout"),
    "cdr_full": ("api_base_url", "api_token", "tenant", "cdr_full_logs_endpoint", "request_timeout"),
    "missed": ("api_base_url", "api_token", "missed_calls_endpoint", "request_timeout"),
    "dial": (
        "api_base_url",
        "api_token",
        "admin_phone",
        "from_number",
        "destination",
        "click_to_dial_endpoint",
        "request_timeout",
    ),
    "recording": ("recording_base", "api_token", "recording_download_endpoint", "recording_path", "request_timeout"),
}

DETAIL_LIMIT = 300

# Click-to-Call cooldown: refuses an identical request from the same user.
DIAL_COOLDOWN_SECONDS = 15
DIAL_AUDIT_OPERATIONS = ("click-to-dial", "crm-click-to-dial")

# DocTypes the CRM Form Scripts can dial. Only these are accepted from the client.
DIAL_REFERENCE_DOCTYPES = ("CRM Lead", "CRM Deal", "Contact", "CRM Organization")

EXTRA_LABELS = {
    "from_number": "اپراتور / مبدأ (Operator / From)",
    "destination": "شماره مقصد",
    "recording_path": "مسیر فایل ضبط",
    "recording_base": "آدرس پایهٔ ضبط یا API",
}


def missing_fields(operation: str, values: dict) -> list[str]:
    return [name for name in OPERATION_FIELDS[operation] if not str(values.get(name) or "").strip()]


def field_labels(fieldnames: list[str]) -> str:
    meta = frappe.get_meta("Navatel Settings")
    labels = []
    for name in fieldnames:
        labels.append(EXTRA_LABELS.get(name) or (meta.get_label(name) if meta.has_field(name) else name))
    return "، ".join(labels)


@frappe.whitelist()
def click_to_dial(destination: str, execute: int = 0) -> dict:
    """Build a Click-to-Dial request. A real call is placed only when execute is 1."""
    _require_dial_user()
    destination = (destination or "").strip()
    if not destination or "://" in destination:
        frappe.throw(_("شماره مقصد معتبر نیست"), frappe.ValidationError)
    config = load_config()
    from_number = resolve_from_number(frappe.session.user) or ""
    sent_to = format_for_dial(destination, config.dial_number_format, config.default_country_code)
    payload = click_to_dial_payload(from_number, sent_to, config.admin_phone)
    values = {**config.values(), "from_number": from_number, "destination": sent_to}
    missing = missing_fields("dial", values)
    preview = {
        "executed": False,
        "active": config.api_active,
        "payload": payload,
        "missing": missing,
        "missing_labels": field_labels(missing) if missing else "",
    }
    path = config.endpoints.get("click_to_dial_endpoint") or ""
    if int(execute) != 1:
        _audit("click-to-dial", path, None, destination, False, "dry-run", source=from_number, direction="خروجی", extension=from_number)
        return preview
    if not config.api_active:
        frappe.throw(_("اتصال نواتل یا REST API غیرفعال است"), frappe.ValidationError)
    if preview["missing"]:
        frappe.throw(
            _("تنظیمات Click-to-Dial کامل نیست: {0}").format(field_labels(preview["missing"])),
            frappe.ValidationError,
        )
    path = _render(config, "click_to_dial_endpoint")
    result = _client(config).request("POST", path, payload, auth=True)
    detail = failure_detail(result)
    _audit("click-to-dial", path, result.status, destination, True, detail, source=from_number, direction="خروجی", extension=from_number)
    return {"executed": True, "status": result.status, "error": detail or None, "payload": payload}


@frappe.whitelist()
def crm_call(
    reference_doctype: str | None = None,
    reference_docname: str | None = None,
    phone: str | None = None,
) -> dict:
    """Click-to-Call used by the CRM Form Scripts.

    ``from`` is always the current user's own extension. It is never another
    employee's number, and a user without a usable mapping cannot place a call.
    """
    _require_dial_user()
    config = load_config()
    if not config.enabled or not config.api_enabled:
        frappe.throw(
            _("اتصال نواتل یا REST API غیرفعال است. با مدیر سیستم تماس بگیرید."),
            frappe.ValidationError,
        )

    destination = (phone or "").strip() or _phone_from_reference(reference_doctype, reference_docname)
    if not destination or "://" in destination:
        frappe.throw(_("شماره‌ای برای تماس پیدا نشد"), frappe.ValidationError)

    from_number, reason, _row = resolve_user_from(frappe.session.user)
    if reason == REASON_NONE:
        frappe.throw(
            _("برای شما داخلی نواتل تنظیم نشده است. از «تنظیمات تلفن من» داخلی خود را ثبت کنید."),
            frappe.ValidationError,
        )
    if reason == REASON_MULTIPLE:
        frappe.throw(
            _("برای شما چند داخلی ثبت شده و هیچ‌کدام پیش‌فرض نیست. یک «پیش‌فرض تماس خروجی» تعیین کنید."),
            frappe.ValidationError,
        )

    sent_to = format_for_dial(destination, config.dial_number_format, config.default_country_code)
    _guard_duplicate_dial(frappe.session.user, sent_to)
    values = {**config.values(), "from_number": from_number, "destination": sent_to}
    missing = missing_fields("dial", values)
    if missing:
        frappe.throw(
            _("تنظیمات Click-to-Dial کامل نیست: {0}").format(field_labels(missing)),
            frappe.ValidationError,
        )

    payload = click_to_dial_payload(from_number, sent_to, config.admin_phone)
    path = _render(config, "click_to_dial_endpoint")
    result = _client(config).request("POST", path, payload, auth=True)
    detail = failure_detail(result)
    _audit(
        "crm-click-to-dial",
        path,
        result.status,
        sent_to,
        True,
        detail,
        source=from_number,
        direction="خروجی",
        extension=from_number,
        crm_party=reference_docname or None,
    )
    if detail or result.status is None or not 200 <= result.status < 300:
        frappe.throw(
            _("درخواست تماس ناموفق بود: {0}").format(detail or _("پاسخی از سرور دریافت نشد")),
            frappe.ValidationError,
        )
    return {
        "ok": True,
        "status": result.status,
        "from": from_number,
        "to": sent_to,
        "message": _(
            "درخواست تماس ارسال شد. تلفن داخلی شما در حال زنگ خوردن است؛ پس از پاسخ، تماس با مشتری برقرار می‌شود."
        ),
    }


def read_cdr(full: bool = False, offset: int | None = None, filters: dict | None = None) -> HttpResult:
    """Offset defaults to Settings. Callers that page through CDR pass their own offset."""
    frappe.only_for("System Manager")
    config = _active_config()
    operation = "cdr_full" if full else "cdr"
    endpoint = "cdr_full_logs_endpoint" if full else "cdr_logs_endpoint"
    _reject_if_missing(operation, config.values())
    path = _render(config, endpoint, tenant=config.tenant, offset=_offset(config, offset))
    result = _client(config).request("POST", path, filters or {}, auth=True)
    _audit("cdr-full" if full else "cdr", path, result.status, "", True, failure_detail(result))
    return result


def read_missed(offset: int | None = None, filters: dict | None = None) -> HttpResult:
    frappe.only_for("System Manager")
    config = _active_config()
    _reject_if_missing("missed", config.values())
    path = _render(config, "missed_calls_endpoint", offset=_offset(config, offset))
    result = _client(config).request("POST", path, filters or {}, auth=True)
    _audit("missed", path, result.status, "", True, failure_detail(result))
    return result


def download_recording(rec_path: str, trusted_paths: set[str]) -> HttpResult:
    frappe.only_for("System Manager")
    config = _active_config(require_api=False)
    if not config.recording_enabled:
        frappe.throw(_("دریافت فایل ضبط مکالمه غیرفعال است"), frappe.ValidationError)
    safe = assert_trusted_recording_path(rec_path, trusted_paths)
    base = config.recording_base_url or config.api_base_url
    _reject_if_missing("recording", {**config.values(), "recording_base": base, "recording_path": safe})
    path = _render(config, "recording_download_endpoint", path=safe)
    result = _client(config, base_url=base).request("GET", path, auth=True)
    _audit("recording", path, result.status, "", True, failure_detail(result))
    return result


def failure_detail(result: HttpResult) -> str:
    """Navatel's reason for a failed request. The client already removed secrets from it."""
    if result.status and 200 <= result.status < 300:
        return ""
    text = result.error or " ".join((result.body or "").split())
    return text[:DETAIL_LIMIT]


def _active_config(require_api: bool = True) -> NavatelConfig:
    config = load_config()
    if not config.enabled or (require_api and not config.api_enabled):
        frappe.throw(_("اتصال نواتل یا REST API غیرفعال است"), frappe.ValidationError)
    return config


def _offset(config: NavatelConfig, offset: int | None) -> int:
    return config.default_offset if offset is None else int(offset)


def _render(config: NavatelConfig, endpoint: str, **values) -> str:
    try:
        return render_endpoint(config.endpoints.get(endpoint) or "", ENDPOINT_PLACEHOLDERS[endpoint], **values)
    except EndpointError as exc:
        frappe.throw(
            _("آدرس «{0}» معتبر نیست: {1}").format(field_labels([endpoint]), str(exc)),
            frappe.ValidationError,
        )


def _phone_from_reference(reference_doctype: str | None, reference_docname: str | None) -> str:
    """Resolve a dialable number from a CRM record. Reuses CRM data, invents nothing."""
    doctype = (reference_doctype or "").strip()
    docname = (reference_docname or "").strip()
    if not doctype or not docname:
        return ""
    if doctype not in DIAL_REFERENCE_DOCTYPES:
        frappe.throw(_("این نوع رکورد برای تماس پشتیبانی نمی‌شود"), frappe.ValidationError)
    if not frappe.db.exists(doctype, docname):
        frappe.throw(_("رکورد مورد نظر پیدا نشد"), frappe.DoesNotExistError)
    if not frappe.has_permission(doctype, "read", docname):
        frappe.throw(_("دسترسی به این رکورد مجاز نیست"), frappe.PermissionError)

    for fieldname in ("mobile_no", "phone"):
        if frappe.db.has_column(doctype, fieldname):
            value = (frappe.db.get_value(doctype, docname, fieldname) or "").strip()
            if value:
                return value

    if doctype == "Contact":
        for fieldname in ("phone", "mobile_no"):
            if frappe.db.has_column("Contact Phone", fieldname):
                rows = frappe.get_all(
                    "Contact Phone",
                    filters={"parent": docname, "parenttype": "Contact"},
                    pluck=fieldname,
                    limit=1,
                )
                if rows and (rows[0] or "").strip():
                    return rows[0].strip()

    if doctype == "CRM Organization" and frappe.db.has_column(doctype, "address"):
        address = frappe.db.get_value(doctype, docname, "address")
        if address and frappe.db.exists("Address", address):
            for fieldname in ("phone", "mobile_no"):
                if frappe.db.has_column("Address", fieldname):
                    value = (frappe.db.get_value("Address", address, fieldname) or "").strip()
                    if value:
                        return value
    return ""


def _guard_duplicate_dial(user: str, destination: str):
    """Refuse the same number from the same user within the cooldown window."""
    recent = frappe.get_all(
        "Navatel API Log",
        filters={
            "user": user,
            "destination": destination,
            "executed": 1,
            "operation": ("in", DIAL_AUDIT_OPERATIONS),
        },
        fields=["creation"],
        order_by="creation desc",
        limit=1,
    )
    if not recent or not recent[0].creation:
        return
    cutoff = frappe.utils.add_to_date(None, seconds=-DIAL_COOLDOWN_SECONDS)
    if frappe.utils.get_datetime(recent[0].creation) > frappe.utils.get_datetime(cutoff):
        frappe.throw(_("درخواست تماس تکراری است. چند لحظه صبر کنید."), frappe.ValidationError)


def _require_dial_user():
    """Any signed-in CRM user may dial, but only from their own extension.

    A user without a usable mapping is refused later with a clear message that
    explains how to register an extension, instead of a bare permission error.
    """
    if not frappe.session.user or frappe.session.user == "Guest":
        frappe.throw(_("دسترسی مجاز نیست"), frappe.PermissionError)


def _reject_if_missing(operation: str, values: dict):
    missing = missing_fields(operation, values)
    if missing:
        frappe.throw(_("تنظیمات ناقص است: {0}").format(field_labels(missing)), frappe.ValidationError)


def _client(config: NavatelConfig, base_url: str | None = None) -> NavatelClient:
    return NavatelClient(
        base_url or config.api_base_url,
        timeout=config.request_timeout,
        token=config.api_token,
        secrets=all_secrets(),
    )


def _audit(
    operation: str,
    endpoint: str,
    status: int | None,
    destination: str,
    executed: bool,
    detail: str,
    source: str | None = None,
    direction: str | None = None,
    extension: str | None = None,
    crm_party: str | None = None,
    duration: int | None = None,
):
    frappe.get_doc(
        {
            "doctype": "Navatel API Log",
            "operation": operation,
            "endpoint": endpoint,
            "http_status": status,
            "destination": destination,
            "executed": 1 if executed else 0,
            "detail": (detail or "")[:DETAIL_LIMIT],
            "user": frappe.session.user if frappe.session.user != "Guest" else None,
            "source": source,
            "direction": direction,
            "extension": extension,
            "crm_party": crm_party,
            "duration": duration,
        }
    ).insert(ignore_permissions=True)
