import urllib.parse

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils.data import get_url

from smartprocess_navatel.integrations.navatel import status
from smartprocess_navatel.integrations.navatel.client import MAX_TIMEOUT_SECONDS, MIN_TIMEOUT_SECONDS
from smartprocess_navatel.integrations.navatel.endpoints import ENDPOINT_PLACEHOLDERS, endpoint_problem
from smartprocess_navatel.integrations.navatel.mapping import (
    DEFAULT_SURFACE_SCOPE,
    LEGACY_SURFACE_SCOPES,
    SURFACE_LABELS,
    SURFACE_SCOPES,
)
from smartprocess_navatel.integrations.navatel.normalization import digits_only
from smartprocess_navatel.integrations.navatel.phonebook import (
    DEFAULT_DISPLAY_MODE,
    DEFAULT_INTERNAL_DISPLAY_MODE,
    DEFAULT_MAX_MATCHES,
    DISPLAY_MODES,
    INTERNAL_DISPLAY_MODES,
    validate_allowlist_row,
)
from smartprocess_navatel.integrations.navatel.readiness import password_present, refresh_statuses
from smartprocess_navatel.integrations.navatel.webrtc import validate_websocket_url

WEBHOOK_PATH = "/api/navatel/Voip/Call/"

# The realtime wake-up published when this document is saved. A browser reads «نمایش و
# اعلان تماس» once and caches it, because a call event must never wait for a network round
# trip; this empty message is what tells every open page that the cached answer may no
# longer be true. It carries no data at all — the page re-reads only what it is already
# allowed to read. It is separate from the softphone's own state wake-up so that a change
# of meaning on either side can never silently stop invalidating the other.
DISPLAY_SETTINGS_EVENT = "navatel_settings_changed"


def _notify_display_settings_changed():
    """One site-wide, empty wake-up. A save must never fail because a socket was down."""
    try:
        # The message is empty and site-wide on purpose: every open page re-reads only
        # the display settings it is already allowed to read.
        frappe.publish_realtime(  # nosemgrep: frappe-realtime-pick-room
            DISPLAY_SETTINGS_EVENT, message={}, after_commit=True
        )
    except Exception:
        pass


class NavatelSettings(Document):
    def validate(self):
        self._validate_api()
        self._validate_endpoints()
        self._validate_sip()
        self._validate_webrtc()
        self._validate_crm()
        self._validate_webhook()
        self._validate_reconciliation()
        self._validate_recording()
        self._validate_phonebook()
        self._normalize_surfaces()
        self.webhook_public_url = self._public_webhook_url()
        refresh_statuses(self, self.get_doc_before_save())

    def on_update(self):
        """Tell every open browser that the display settings may have changed.

        The browser caches «نمایش و اعلان تماس» for the life of the page and re-reads it on
        this one signal, so a scope changed while tabs are open takes effect on their next
        call rather than on their next reload — which is the whole difference between the
        setting and the behaviour agreeing, and two shells disagreeing.
        """
        _notify_display_settings_changed()

    def _validate_api(self):
        _require_https(self, "api_base_url")
        if not self.request_timeout:
            self.request_timeout = int(self.meta.get_field("request_timeout").default)
        if not MIN_TIMEOUT_SECONDS <= int(self.request_timeout) <= MAX_TIMEOUT_SECONDS:
            frappe.throw(
                _("«{0}» باید بین {1} و {2} ثانیه باشد").format(
                    self.meta.get_label("request_timeout"), MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS
                )
            )
        if int(self.default_offset or 0) < 0:
            frappe.throw(_("«{0}» نمی‌تواند منفی باشد").format(self.meta.get_label("default_offset")))

    def _validate_endpoints(self):
        for fieldname, allowed in ENDPOINT_PLACEHOLDERS.items():
            if not (self.get(fieldname) or "").strip():
                continue
            self.set(fieldname, self.get(fieldname).strip())
            problem = endpoint_problem(self.get(fieldname), allowed)
            if problem:
                frappe.throw(_("«{0}»: {1}").format(self.meta.get_label(fieldname), problem))

    def _validate_sip(self):
        if self.sip_enabled and not (self.sip_server_host and self.sip_domain and self.sip_port):
            frappe.throw(_("برای فعال‌سازی SIP، دامنه، میزبان سرور و پورت SIP لازم است"))
        if self.outbound_proxy_enabled and not (self.outbound_proxy_host and self.outbound_proxy_port):
            frappe.throw(_("برای فعال‌سازی پراکسی خروجی، میزبان و پورت آن لازم است"))

    def _validate_webrtc(self):
        self.websocket_url = validate_websocket_url(self.websocket_url)
        if self.webrtc_enabled and not self.websocket_url:
            frappe.throw(_("تا «آدرس WSS نواتل» وارد نشود، WebRTC قابل فعال‌سازی نیست"))
        if self.webrtc_enabled and not (self.sip_domain or "").strip():
            frappe.throw(_("برای WebRTC، «دامنهٔ SIP» در برگهٔ SIP / PBX لازم است"))
        if (self.turn_server or "").strip() and not (self.turn_username or "").strip():
            frappe.throw(_("برای سرور TURN، نام کاربری و رمز TURN لازم است"))

    def _validate_webhook(self):
        if self.webhook_enabled and not password_present(self, "webhook_api_key"):
            frappe.throw(_("تا کلید Webhook وارد نشود، Webhook قابل فعال‌سازی نیست"))

    def _validate_crm(self):
        _require_https(self, "crm_base_url")

    def _validate_reconciliation(self):
        if not self.cdr_reconciliation_lookback_hours:
            self.cdr_reconciliation_lookback_hours = 24
        hours = int(self.cdr_reconciliation_lookback_hours)
        if not 1 <= hours <= 168:
            frappe.throw(_("«{0}» باید بین ۱ و ۱۶۸ ساعت باشد").format(self.meta.get_label("cdr_reconciliation_lookback_hours")))

    def _public_webhook_url(self) -> str:
        base = (self.crm_base_url or "").strip().rstrip("/") or (get_url() or "").rstrip("/")
        return f"{base}{WEBHOOK_PATH}"

    def _validate_recording(self):
        _require_https(self, "recording_base_url")
        if int(self.recording_retention_days or 0) < 0:
            frappe.throw(_("«{0}» نمی‌تواند منفی باشد").format(self.meta.get_label("recording_retention_days")))

    def _validate_phonebook(self):
        """The phonebook settings, checked where a mistake is cheap to fix.

        The allowlist is the only place a System Manager may point the resolver at a field
        of their own, so every row is validated against the installed schema before it can
        be saved: a typo here would silently disable a number. Duplicates are refused
        because two identical rows would resolve the same number twice and make an
        unambiguous party look ambiguous.
        """
        for row in self.phone_field_allowlist or []:
            validate_allowlist_row(row)

        seen = set()
        for row in self.phone_field_allowlist or []:
            key = (
                (row.reference_doctype or "").strip(),
                (row.fieldname or "").strip(),
                (row.table_fieldname or "").strip(),
                (row.table_phone_field or "").strip(),
            )
            if key in seen:
                frappe.throw(
                    _("فیلد «{0}» در {1} دو بار در فهرست تلفن‌های اضافی آمده است").format(
                        key[1], key[0]
                    )
                )
            seen.add(key)

        country = digits_only(self.default_country_code or "")
        if not country:
            frappe.throw(_("«{0}» باید کد کشور باشد").format(self.meta.get_label("default_country_code")))
        # A field that an upgrade added has no value in an existing row. A missing value is
        # replaced by its documented default so that an unrelated save cannot fail, and an
        # untouched Check cannot be written back as «off» just because it rendered empty.
        # A real choice — including an explicit «غیرفعال» — is never overwritten.
        self._fill_phonebook_defaults()
        if self.external_party_display not in DISPLAY_MODES:
            frappe.throw(
                _("«{0}» باید یکی از این مقادیر باشد: {1}").format(
                    self.meta.get_label("external_party_display"), "، ".join(DISPLAY_MODES)
                )
            )
        if self.internal_party_display not in INTERNAL_DISPLAY_MODES:
            frappe.throw(
                _("«{0}» باید یکی از این مقادیر باشد: {1}").format(
                    self.meta.get_label("internal_party_display"), "، ".join(INTERNAL_DISPLAY_MODES)
                )
            )

    def _fill_phonebook_defaults(self):
        """Fill only what an upgrade left empty. Never overrides an operator's choice."""
        for fieldname, default in (
            ("party_resolver_enabled", 1),
            ("call_log_callback_enabled", 1),
        ):
            if self.meta.has_field(fieldname) and self.get(fieldname) is None:
                self.set(fieldname, default)
        if not (self.default_country_code or "").strip():
            self.default_country_code = self.meta.get_field("default_country_code").default or "98"
        if not self.external_party_display:
            self.external_party_display = DEFAULT_DISPLAY_MODE
        if not self.internal_party_display:
            self.internal_party_display = DEFAULT_INTERNAL_DISPLAY_MODE
        if not self.phone_match_limit:
            self.phone_match_limit = int(self.meta.get_field("phone_match_limit").default or DEFAULT_MAX_MATCHES)

    def _normalize_surfaces(self):
        """The «نمایش و اعلان تماس» settings, written in the one place that owns them.

        A stored value is normalised rather than trusted: the stable code passes through, an
        earlier version's Persian option text is translated to the code that text meant, and
        an empty value becomes the field's own default. A value the DocType does not offer at
        all is refused, because the browser reads an unknown scope as «allowed nowhere» and
        the surface would go quiet without anyone being told why.

        A site whose schema is still behind — one that has not run the migration which adds
        the stable codes — offers the older option text, and may not have the newer field at
        all. Such a field is left exactly as it was: nothing is invented for a field the
        DocType does not define, and nothing is written in a spelling the schema would
        refuse. That is what makes this change safe to deploy before the migration.
        """
        for fieldname in ("call_popup_scope", "dialer_scope"):
            field = self.meta.get_field(fieldname)
            if not field:
                continue
            offered = [line.strip() for line in (field.options or "").splitlines() if line.strip()]
            stored = "" if self.get(fieldname) is None else str(self.get(fieldname)).strip()
            if stored and stored not in offered and stored not in LEGACY_SURFACE_SCOPES:
                frappe.throw(
                    _("«{0}» باید یکی از این مقادیر باشد: {1}").format(
                        self.meta.get_label(fieldname),
                        "، ".join(SURFACE_LABELS.get(value, value) for value in offered),
                    )
                )
            if not any(value in SURFACE_SCOPES for value in offered):
                # This site's option list is still the older one. Leave the value alone;
                # the stable codes arrive with the migration.
                continue
            if stored in LEGACY_SURFACE_SCOPES:
                self.set(fieldname, LEGACY_SURFACE_SCOPES[stored])
            elif not stored:
                self.set(fieldname, field.default or DEFAULT_SURFACE_SCOPE)

        # A Check that an upgrade added has no value in an existing row. A missing value is
        # replaced by its documented default so that an unrelated save cannot fail, and an
        # untouched Check is never written back as «off» just because it rendered empty.
        if self.meta.has_field("dial_actions_enabled") and self.get("dial_actions_enabled") is None:
            self.set("dial_actions_enabled", 1)


def _require_https(doc, fieldname: str):
    value = (doc.get(fieldname) or "").strip()
    if not value:
        return
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment or "@" in parsed.netloc:
        frappe.throw(
            _("«{0}» باید یک آدرس https:// بدون پارامتر و بدون نام کاربری باشد").format(doc.meta.get_label(fieldname))
        )
    doc.set(fieldname, value.rstrip("/"))


@frappe.whitelist(methods=["POST"])
def test_api_connectivity_action():
    return status.test_api_connectivity()


@frappe.whitelist(methods=["POST"])
def test_authentication_action():
    return status.test_authentication()


@frappe.whitelist(methods=["POST"])
def test_cdr_read_action():
    return status.test_cdr_read()


@frappe.whitelist(methods=["POST"])
def test_missed_calls_action():
    return status.test_missed_calls()


@frappe.whitelist(methods=["POST"])
def test_sip_configuration_action():
    return status.test_sip_configuration()


@frappe.whitelist(methods=["POST"])
def test_webrtc_configuration_action():
    return status.test_webrtc_configuration()


@frappe.whitelist(methods=["POST"])
def test_webhook_configuration_action():
    return status.test_webhook_configuration()


@frappe.whitelist(methods=["POST"])
def test_recording_configuration_action():
    return status.test_recording_configuration()


@frappe.whitelist(methods=["POST"])
def run_service_test(service: str):
    """Run one service check for the inline «تست» button next to its status field."""
    return status.run_service_test(service)


@frappe.whitelist(methods=["POST"])
def restore_default_endpoints():
    """Copy endpoint defaults from the DocType definition. No other field changes."""
    frappe.only_for("System Manager")
    settings = frappe.get_single("Navatel Settings")
    for fieldname in ENDPOINT_PLACEHOLDERS:
        settings.set(fieldname, settings.meta.get_field(fieldname).default or "")
    settings.save()
    return {fieldname: settings.get(fieldname) for fieldname in ENDPOINT_PLACEHOLDERS}
