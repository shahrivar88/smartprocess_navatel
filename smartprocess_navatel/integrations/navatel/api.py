"""Operation-specific Navatel REST calls and Click-to-Dial."""

import frappe
from frappe import _

from smartprocess_navatel.integrations.navatel import phonebook
from smartprocess_navatel.integrations.navatel.client import HttpResult, NavatelClient, click_to_dial_payload
from smartprocess_navatel.integrations.navatel.config import NavatelConfig, all_secrets, load_config
from smartprocess_navatel.integrations.navatel.crm_sink import customer_side
from smartprocess_navatel.integrations.navatel.endpoints import (
    ENDPOINT_PLACEHOLDERS,
    EndpointError,
    render_endpoint,
)
from smartprocess_navatel.integrations.navatel.mapping import (
    DEVICE_BROWSER,
    REASON_MULTIPLE,
    REASON_NONE,
    device_mode_for_user,
    normalize_surface_scope,
    resolve_user_from,
)
from smartprocess_navatel.integrations.navatel.normalization import (
    digits_only,
    format_for_dial,
    normalize_phone,
)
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

# DocTypes the record call action accepts. The CRM Form Scripts, the «تماس» button on the
# Desk forms (``hooks.doctype_js``) and the number selector all resolve a record through
# this one list, so it must name every party those surfaces are already offered on.
#
# The Desk button is registered for Contact, Customer, Supplier, Lead and CRM Call Log, and
# ``phonebook.PARTY_PRIORITY``/``SOURCE_FIELDS`` already resolve all of them — an incoming
# call from a customer's number is matched to that Customer. Leaving Customer, Supplier and
# Lead out of this list made the button the app itself renders answer «این نوع رکورد برای
# تماس پشتیبانی نمیشود» on the very forms it was added to. The two halves of the app now
# agree on what a party is. Every entry is still checked for existence and read permission
# in ``_callable_reference`` before a number is resolved.
DIAL_REFERENCE_DOCTYPES = (
    "CRM Lead",
    "CRM Deal",
    "CRM Organization",
    "Contact",
    "Lead",
    "Customer",
    "Supplier",
)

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


@frappe.whitelist(methods=["POST"])
def click_to_dial(destination: str, execute: int = 0) -> dict:
    """Build a Click-to-Dial request. A real call is placed only when execute is 1.

    ``from`` is the current user's own extension. There is no fallback to the
    shared ``operator_from`` number.
    """
    _require_dial_user()
    destination = (destination or "").strip()
    if not destination or "://" in destination:
        frappe.throw(_("شماره مقصد معتبر نیست"), frappe.ValidationError)
    config = load_config()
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
        return {**preview, "payload": _public_dial_payload(payload)}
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
    return {
        "executed": True,
        "status": result.status,
        "error": detail or None,
        "payload": _public_dial_payload(payload),
    }


@frappe.whitelist(methods=["POST"])
def crm_call(
    reference_doctype: str | None = None,
    reference_docname: str | None = None,
    phone: str | None = None,
) -> dict:
    """Click-to-Call over the Navatel REST API. The IP-phone transport.

    ``from`` is always the current user's own extension. It is never another
    employee's number, and a user without a usable mapping cannot place a call.

    This is the transport, not the user entry point: the unified «تماس» action is
    ``call_party``, which chooses between this and the browser softphone. Nothing here
    knows about device mode, so the REST behaviour stays exactly as it always was.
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


# ---------------------------------------------------------------------------
# The unified «تماس» action
# ---------------------------------------------------------------------------
#
# One entry point for every call button in the app. It answers exactly one question —
# "how does *this* user make a call?" — from that user's own «روش استفاده از تلفن», and
# then hands the work to the transport that already exists:
#
#   «کامپیوتر / WebRTC» -> the browser's single JsSIP user agent, told to dial
#   «تلفن IP»           -> ``crm_call``, the Natavel Click-to-Dial REST flow
#
# No surface re-implements any of that: a Form Script, a Desk button and a popup button
# all call the same method and all get the same decision.

# Records the action accepts. A CRM Call Log is dialled through its own resolved
# callback number, so a call-back can never be pointed at our own extension.
CALLABLE_DOCTYPES = DIAL_REFERENCE_DOCTYPES + ("CRM Call Log",)

MODE_WEBRTC = "webrtc"
MODE_IP_PHONE = "ip_phone"

# A typed destination is refused below three digits: no extension and no real number is
# shorter, so anything shorter is a slip of the finger rather than a number to dial.
MIN_TYPED_DESTINATION_DIGITS = 3


@frappe.whitelist()
def party_numbers(reference_doctype: str | None = None, reference_docname: str | None = None) -> dict:
    """Every dialable number of one party, for the call button's number selector.

    The list is built server side, already normalised and already filtered by
    ``frappe.has_permission``, so the browser only chooses between numbers it may see.
    """
    _require_dial_user()
    _require_record_dial_enabled()
    doctype, docname = _callable_reference(reference_doctype, reference_docname)
    return {"ok": True, "numbers": phonebook.party_numbers(doctype, docname, user=frappe.session.user)}


@frappe.whitelist()
def call_ui_settings() -> dict:
    """What a call surface in this browser needs to know, for this user, from one place.

    The display scopes are read here rather than shipped in the page, because they are site
    settings that may change while a tab is open. A site that has not yet migrated the
    fields gets the documented default instead of an error: the scope is read through the
    settings row and normalised, and a field that is absent reads as empty.

    Only presentation settings are returned. No token, key or SIP credential is ever part
    of this answer, so an ordinary user receives nothing they could use against the PBX.
    """
    _require_dial_user()
    return {"ok": True, **_display_settings(), "device_mode": device_mode_for_user(frappe.session.user)}


def _display_settings() -> dict:
    """The «نمایش و اعلان تماس» answer every surface reads, in stable codes.

    The stored value is normalised here so a client never has to understand an older
    version's option text, and ``dial_actions_enabled`` is spelled as a boolean so no
    caller has to remember whether a check is stored as ``0`` or ``"0"``.

    A row that carries no scope — a site whose schema is still behind the migration — reads
    as «در CRM و ERPNext», which is what the setting's own default is, what the migration
    writes, and what every surface already did before the setting existed. An upgrade must
    never take a working surface away from a shell.
    """
    row = frappe.db.get_singles_dict("Navatel Settings")
    return {
        "popup_scope": normalize_surface_scope(row.get("call_popup_scope")),
        "dialer_scope": normalize_surface_scope(row.get("dialer_scope")),
        "dial_actions_enabled": _record_dial_enabled(row),
        "call_log_callback_enabled": _call_back_enabled(),
        "country_code": (row.get("default_country_code") or "98").strip() or "98",
    }


def _record_dial_enabled(row: dict | None = None) -> bool:
    """The «دکمهٔ تماس روی رکوردها» switch. On unless it was explicitly turned off."""
    if row is None:
        row = frappe.db.get_singles_dict("Navatel Settings")
    return row.get("dial_actions_enabled") not in (0, "0", False)


@frappe.whitelist()
def search_phonebook(query: str | None = None, limit: int | None = None) -> dict:
    """Search the phonebook from the dialer: by name, by a piece of a number, or by extension.

    Results are already permission filtered by ``phonebook.search``, already normalised,
    and already capped — a search answers with a bounded list or says it was truncated,
    never with the whole table.
    """
    _require_dial_user()
    return {"ok": True, **phonebook.search(query, limit=limit, user=frappe.session.user)}


@frappe.whitelist()
def lookup_number(number: str | None = None) -> dict:
    """Who is this number? The same answer the popup and the Call Log are given.

    The dialer uses it for the contact name under the number being typed. There is one
    resolver in this app, so the dialer cannot name a caller differently from the way the
    incoming-call popup names them.
    """
    _require_dial_user()
    party = phonebook.resolve(number, user=frappe.session.user)
    return {
        "ok": True,
        "known": bool(party.get("doctype") or party.get("internal")),
        "internal": bool(party.get("internal")),
        "ambiguous": bool(party.get("ambiguous")),
        "name": party.get("name") or "",
        "label": phonebook.party_label(party),
        "display": party.get("number_display") or "",
        "doctype": party.get("doctype") or "",
        "docname": party.get("docname") or "",
        "user": party.get("user") or "",
    }


@frappe.whitelist(methods=["POST"])
def call_party(
    reference_doctype: str | None = None,
    reference_docname: str | None = None,
    phone: str | None = None,
) -> dict:
    """Place a call to a party, with the transport the user's own device mode requires.

    Returns ``{"ok": True, "mode": "webrtc", "destination": ...}`` when the browser owns
    the call, so the caller can hand it to the single browser phone; otherwise the
    Click-to-Dial answer is returned with ``mode: "ip_phone"``. A party with several
    numbers and no choice made yet returns ``needs_selection`` with the list.
    """
    _require_dial_user()
    doctype = (reference_doctype or "").strip()
    docname = (reference_docname or "").strip()

    if not doctype and not docname:
        # A number typed into the dialer, with no record behind it. The number itself is
        # the destination, shaped and checked here, so the dialer needs no transport of
        # its own: it reaches exactly the same two branches a record call reaches.
        return _dispatch_call(_typed_destination(phone), None, None)

    doctype, docname = _callable_reference(doctype, docname)
    _require_record_dial_enabled()

    if doctype == "CRM Call Log":
        destination = _call_log_callback(docname)
        if not destination:
            frappe.throw(
                _("برای این تماس شماره‌ای برای تماس مجدد وجود ندارد."), frappe.ValidationError
            )
        return _dispatch_call(destination, doctype, docname)

    numbers = phonebook.party_numbers(doctype, docname, user=frappe.session.user)
    chosen = _chosen_number(numbers, phone)
    if not chosen:
        if not numbers:
            frappe.throw(_("شماره‌ای برای تماس پیدا نشد"), frappe.ValidationError)
        return {
            "ok": False,
            "needs_selection": True,
            "numbers": numbers,
            "message": _("این طرف تماس چند شماره دارد؛ شمارهٔ مورد نظر را انتخاب کنید."),
        }
    return _dispatch_call(chosen, doctype, docname)


def _typed_destination(value: str | None) -> str:
    """A destination the operator typed, accepted only when it can be a real number.

    This is the one place a client-supplied destination enters the call engine without a
    record to check it against, so it is checked here: it must contain a plausible number
    of digits, must not be a URL, and must not be *this user's own* extension — ringing
    your own desk phone to talk to yourself is never what the operator meant.

    A colleague's extension is allowed: calling a colleague is an internal call, and the
    transport already knows how to place one. The value is returned as typed, because the
    shared formatting that turns it into the shape Navatel wants happens once, further
    down, in ``crm_call`` — the same code path a record call takes.
    """
    raw = (value or "").strip()
    if not raw or "://" in raw or len(digits_only(raw)) < MIN_TYPED_DESTINATION_DIGITS:
        frappe.throw(_("شمارهٔ مقصد معتبر نیست"), frappe.ValidationError)
    if phonebook.user_of_identity(raw) == frappe.session.user:
        frappe.throw(
            _("این شماره داخلی خودتان است؛ برای تماس با دیگران شمارهٔ طرف مقابل را وارد کنید."),
            frappe.ValidationError,
        )
    return raw


def _dispatch_call(destination: str, reference_doctype: str | None, reference_docname: str | None) -> dict:
    """The one place the device mode decides the transport."""
    if device_mode_for_user(frappe.session.user) == DEVICE_BROWSER:
        # The browser holds the SIP registration for this user, so it dials. Nothing is
        # posted to Navatel here: a second call over the REST API would ring the
        # extension that the browser is already registered as.
        return {
            "ok": True,
            "mode": MODE_WEBRTC,
            "destination": destination,
            "browser_ready": _browser_ready(),
            "message": _("تماس از تلفن مرورگری آغاز می‌شود."),
        }
    answer = crm_call(reference_doctype, reference_docname, phone=destination)
    answer["mode"] = MODE_IP_PHONE
    return answer


def _browser_ready() -> bool:
    """May this user's browser really register right now? Reported, never assumed."""
    try:
        from smartprocess_navatel.integrations.navatel.webrtc_softphone import access_state

        return bool(access_state(frappe.session.user).get("allowed"))
    except Exception:
        return False


def _callable_reference(reference_doctype: str | None, reference_docname: str | None) -> tuple[str, str]:
    """Validate a reference the way every call path has to, in one place."""
    doctype = (reference_doctype or "").strip()
    docname = (reference_docname or "").strip()
    if not doctype or not docname:
        frappe.throw(_("رکورد مورد نظر پیدا نشد"), frappe.ValidationError)
    if doctype not in CALLABLE_DOCTYPES:
        frappe.throw(_("این نوع رکورد برای تماس پشتیبانی نمی‌شود"), frappe.ValidationError)
    if not frappe.db.exists(doctype, docname):
        frappe.throw(_("رکورد مورد نظر پیدا نشد"), frappe.DoesNotExistError)
    if not frappe.has_permission(doctype, "read", docname):
        frappe.throw(_("دسترسی به این رکورد مجاز نیست"), frappe.PermissionError)
    return doctype, docname


def _chosen_number(numbers: list[dict], phone: str | None) -> str:
    """The client's choice, accepted only when it is one of the party's own numbers.

    A destination typed into a request body is not trusted: it has to match a number the
    server itself resolved, in any shape the same number can arrive in (``+98…``,
    ``0098…``, ``98…``, ``09…``). Anything else falls back to the first resolved number.
    """
    if not numbers:
        return ""
    wanted = _number_identity(phone)
    if wanted:
        for row in numbers:
            if _number_identity(row.get("number")) == wanted:
                return (row.get("number") or "").strip()
    return (numbers[0].get("number") or "").strip()


def _number_identity(value: str | None) -> str:
    """One canonical identity for any shape of the same number."""
    config = load_config()
    return normalize_phone(value, config.default_country_code) or digits_only(value or "")


def _call_log_callback(call_log: str) -> str:
    """The outside party of one Call Log row, never our own extension.

    ``navatel_callback_number`` is written by ``crm_sink`` and already refuses an
    internal identity. For a row created before that field existed, the external side is
    derived from the direction with the same single rule ``crm_sink`` uses — and an
    internal value there is discarded rather than dialled.

    «تماس مجدد» can be switched off in Navatel Settings; the refusal is here, on the
    server, so no surface can offer an action the site has disabled and every surface
    reports the same reason.
    """
    if not _call_back_enabled():
        frappe.throw(
            _("«تماس مجدد» از CRM Call Log در تنظیمات نواتل غیرفعال است."),
            frappe.ValidationError,
        )
    fields = ["type", "from", "to"]
    if frappe.db.has_column("CRM Call Log", "navatel_callback_number"):
        fields.append("navatel_callback_number")
    row = frappe.db.get_value("CRM Call Log", call_log, fields, as_dict=True)
    if not row:
        return ""
    stored = (row.get("navatel_callback_number") or "").strip()
    if stored:
        return stored
    external = customer_side(row.get("type"), row.get("from") or "", row.get("to") or "")
    return phonebook.callable_number(external)


def _call_back_enabled() -> bool:
    """The setting is on unless it was explicitly turned off."""
    value = frappe.db.get_singles_dict("Navatel Settings").get("call_log_callback_enabled")
    return value not in (0, "0", False)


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


def _public_dial_payload(payload: dict) -> dict:
    """The Click-to-Dial body without the shared operator number.

    Navatel still receives ``admin`` on the wire. The browser and the API Log
    caller only need ``from`` and ``to``.
    """
    return {key: value for key, value in payload.items() if key != "admin"}


def _require_dial_user():
    """Any signed-in CRM user may dial, but only from their own extension.

    A user without a usable mapping is refused later with a clear message that
    explains how to register an extension, instead of a bare permission error.
    """
    if not frappe.session.user or frappe.session.user == "Guest":
        frappe.throw(_("دسترسی مجاز نیست"), frappe.PermissionError)


def _require_record_dial_enabled():
    """The «دکمهٔ تماس روی رکوردها» switch, enforced where a record call is decided.

    Hiding a button in the browser is presentation; the decision that must not be
    bypassable is this one, so a site that turned the switch off refuses the call here as
    well — that is what makes the setting true for every surface at once. A number typed
    into the floating dialer is deliberately not gated by it: the dialer is a different
    surface with its own setting.
    """
    if not _record_dial_enabled():
        frappe.throw(
            _("دکمهٔ «تماس» روی رکوردها در تنظیمات نواتل غیرفعال است."),
            frappe.ValidationError,
        )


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
