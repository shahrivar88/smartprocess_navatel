import urllib.parse

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils.data import get_url

from smartprocess_navatel.integrations.navatel import status
from smartprocess_navatel.integrations.navatel.client import MAX_TIMEOUT_SECONDS, MIN_TIMEOUT_SECONDS
from smartprocess_navatel.integrations.navatel.endpoints import ENDPOINT_PLACEHOLDERS, endpoint_problem
from smartprocess_navatel.integrations.navatel.readiness import password_present, refresh_statuses

WEBHOOK_PATH = "/api/navatel/Voip/Call/"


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
        self.webhook_public_url = self._public_webhook_url()
        refresh_statuses(self, self.get_doc_before_save())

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
        url = (self.websocket_url or "").strip()
        if url and not url.startswith(("ws://", "wss://")):
            frappe.throw(_("آدرس WebSocket باید با ws:// یا wss:// شروع شود"))
        if self.webrtc_enabled and not url:
            frappe.throw(_("تا آدرس WebSocket / WSS وارد نشود، WebRTC قابل فعال‌سازی نیست"))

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


@frappe.whitelist()
def test_api_connectivity_action():
    return status.test_api_connectivity()


@frappe.whitelist()
def test_authentication_action():
    return status.test_authentication()


@frappe.whitelist()
def test_cdr_read_action():
    return status.test_cdr_read()


@frappe.whitelist()
def test_missed_calls_action():
    return status.test_missed_calls()


@frappe.whitelist()
def test_sip_configuration_action():
    return status.test_sip_configuration()


@frappe.whitelist()
def test_webrtc_configuration_action():
    return status.test_webrtc_configuration()


@frappe.whitelist()
def test_webhook_configuration_action():
    return status.test_webhook_configuration()


@frappe.whitelist()
def test_recording_configuration_action():
    return status.test_recording_configuration()


@frappe.whitelist()
def run_service_test(service: str):
    """Run one service check for the inline «تست» button next to its status field."""
    return status.run_service_test(service)


@frappe.whitelist()
def restore_default_endpoints():
    """Copy endpoint defaults from the DocType definition. No other field changes."""
    frappe.only_for("System Manager")
    settings = frappe.get_single("Navatel Settings")
    for fieldname in ENDPOINT_PLACEHOLDERS:
        settings.set(fieldname, settings.meta.get_field(fieldname).default or "")
    settings.save()
    return {fieldname: settings.get(fieldname) for fieldname in ENDPOINT_PLACEHOLDERS}
