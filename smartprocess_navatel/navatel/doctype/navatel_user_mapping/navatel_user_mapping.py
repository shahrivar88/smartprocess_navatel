import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import validate_phone_number

from smartprocess_navatel.integrations.navatel.mapping import DEVICE_DEFAULT, DEVICE_MODES

# Optional per-user overrides of the shared SIP service values. An empty override
# always means «use the shared value from Navatel Settings».
OVERRIDE_HOST_FIELDS = (
    "sip_domain_override",
    "sip_server_host_override",
    "outbound_proxy_host_override",
)
OVERRIDE_PORT_FIELDS = (
    "sip_port_override",
    "outbound_proxy_port_override",
)
MAX_PORT = 65535


class NavatelUserMapping(Document):
    def validate(self):
        self.extension = (self.extension or "").strip()
        self.sip_username = (self.sip_username or "").strip() or None
        self.device_mode = (self.device_mode or "").strip() or DEVICE_DEFAULT
        self._validate_extension_format()
        self._validate_agent()
        self._validate_duplicate()
        self._validate_shared()
        self._validate_extension_owner()
        self._validate_sip_username_owner()
        self._validate_single_default()
        self._validate_sip()
        self._validate_device_mode()
        self._validate_overrides()

    def _validate_extension_format(self):
        """The extension is sent to Navatel and stored in CRM Call Log from/to.

        Both places require a phone-shaped value, so letters and long values are refused
        here instead of losing a call later.
        """
        if not self.extension:
            frappe.throw(_("داخلی نواتل الزامی است"))
        if not validate_phone_number(self.extension):
            frappe.throw(
                _(
                    "داخلی «{0}» معتبر نیست. فقط رقم و کاراکترهای مجاز شماره تلفن (+ - _ , . * # ( ) و فاصله) و حداکثر ۲۰ کاراکتر استفاده کنید."
                ).format(self.extension)
            )

    def _validate_agent(self):
        if not self.crm_telephony_agent:
            return
        agent_user = frappe.db.get_value("CRM Telephony Agent", self.crm_telephony_agent, "user")
        if agent_user != self.user:
            frappe.throw(_("نمایندهٔ تلفنی CRM انتخاب‌شده متعلق به کاربر دیگری است"))

    def _validate_duplicate(self):
        if frappe.db.exists(
            "Navatel User Mapping",
            {"user": self.user, "extension": self.extension, "name": ("!=", self.name)},
        ):
            frappe.throw(_("این داخلی قبلاً برای همین کاربر ثبت شده است"))

    def _validate_shared(self):
        if self.shared_extension and self.default_outgoing:
            frappe.throw(_("یک داخلی مشترک/صف نمی‌تواند پیش‌فرض تماس خروجی باشد"))

    def _validate_extension_owner(self):
        """One active direct extension must belong to exactly one employee."""
        if not self.enabled or not self.extension:
            return
        others = frappe.get_all(
            "Navatel User Mapping",
            filters={
                "extension": self.extension,
                "enabled": 1,
                "name": ("!=", self.name),
            },
            fields=["user", "shared_extension"],
            limit=2,
        )
        if not others:
            return
        if self.shared_extension and all(row.shared_extension for row in others):
            return
        same_owner = all(row.user == self.user for row in others)
        if same_owner:
            return
        frappe.throw(
            _(
                "این داخلی فعال قبلاً به کاربر دیگری اختصاص یافته است. اگر داخلی مشترک/صف است، گزینهٔ «داخلی مشترک / صف» را روشن کنید."
            )
        )

    def _validate_sip_username_owner(self):
        """One active SIP register name belongs to exactly one employee."""
        if not self.enabled or not self.sip_username:
            return
        others = frappe.get_all(
            "Navatel User Mapping",
            filters={
                "sip_username": self.sip_username,
                "enabled": 1,
                "name": ("!=", self.name),
            },
            fields=["user"],
            limit=1,
        )
        if others and others[0].user != self.user:
            frappe.throw(_("این نام کاربری SIP قبلاً به کاربر دیگری اختصاص یافته است."))

    def _validate_single_default(self):
        if not (self.enabled and self.default_outgoing):
            return
        if frappe.db.exists(
            "Navatel User Mapping",
            {"user": self.user, "enabled": 1, "default_outgoing": 1, "name": ("!=", self.name)},
        ):
            frappe.throw(_("این کاربر از قبل یک داخلی پیش‌فرض تماس خروجی دارد"))

    def _validate_sip(self):
        """An enabled SIP account needs its own register name.

        The password is deliberately not required here: REST Click-to-Call works
        without it, so a missing password must never break placing a call.
        """
        if not self.sip_enabled:
            return
        if not self.sip_username:
            frappe.throw(_("برای فعال‌سازی SIP این کاربر، «نام کاربری SIP» الزامی است"))

    def _validate_device_mode(self):
        """One device mode at a time. «هر دو» is not a supported value yet.

        Navatel has not confirmed whether a single SIP username may be registered by the
        desk phone and a browser at the same time, nor how an incoming call is forked, so
        a simultaneous value must not be selectable and must not be accepted from an API
        caller either.
        """
        if self.device_mode not in DEVICE_MODES:
            frappe.throw(
                _("«{0}» فقط می‌تواند یکی از این مقادیر باشد: {1}").format(
                    self.meta.get_label("device_mode"), "، ".join(DEVICE_MODES)
                )
            )

    def _validate_overrides(self):
        """Per-user overrides are optional, but must be well-formed when filled."""
        for fieldname in OVERRIDE_HOST_FIELDS:
            value = (self.get(fieldname) or "").strip()
            self.set(fieldname, value or None)
            if value and ("://" in value or "/" in value):
                frappe.throw(
                    _("«{0}» باید میزبان یا دامنه باشد، نه آدرس کامل.").format(
                        self.meta.get_label(fieldname)
                    )
                )
        for fieldname in OVERRIDE_PORT_FIELDS:
            port = int(self.get(fieldname) or 0)
            if port and not 1 <= port <= MAX_PORT:
                frappe.throw(
                    _("«{0}» باید بین ۱ و ۶۵۵۳۵ باشد.").format(self.meta.get_label(fieldname))
                )
        if int(self.sip_register_expires_override or 0) < 0:
            frappe.throw(
                _("«{0}» نمی‌تواند منفی باشد.").format(
                    self.meta.get_label("sip_register_expires_override")
                )
            )
