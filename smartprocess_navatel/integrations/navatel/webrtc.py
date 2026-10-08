"""WebRTC readiness and WSS address rules. A saved URL is not a connection."""

from smartprocess_navatel.integrations.navatel.readiness import config_state
from smartprocess_navatel.integrations.navatel.states import DISABLED, READY

WSS_SCHEMES = ("wss://", "ws://")
SETTINGS = "Navatel Settings"

DETAILS = {
    DISABLED: "WebRTC غیرفعال است.",
    READY: (
        "تنظیمات زیرساخت کامل است. وضعیت «آماده تست» است، نه «ثبت شده»: ثبت (Register) "
        "فقط در مرورگر هر کارمند و با هویت SIP خودش انجام می‌شود."
    ),
}


def webrtc_state(settings) -> tuple[str, str]:
    state, missing = config_state(settings, "webrtc_configuration_status")
    if missing:
        return state, "فیلدهای لازم خالی است: " + _labels(missing)
    return state, DETAILS.get(state, "")


def validate_websocket_url(value: str | None) -> str:
    """Return the trimmed WSS address, or raise when it cannot be a WebSocket address.

    Only ``ws://`` and ``wss://`` are accepted. A plain host or an ``https://`` URL is
    refused here, because JsSIP would reject it later and the failure would look like a
    network problem instead of a configuration mistake.
    """
    import frappe
    from frappe import _

    url = (value or "").strip()
    if not url:
        return ""
    if not url.startswith(WSS_SCHEMES):
        frappe.throw(_("آدرس WebSocket باید با ws:// یا wss:// شروع شود"))
    if " " in url:
        frappe.throw(_("آدرس WebSocket نمی‌تواند فاصله داشته باشد"))
    return url


def effective_websocket_url(settings) -> str:
    """The WSS address in effect: the stored value, else the field's documented default.

    A single DocType keeps whatever value it already has, so a newly added default does
    not reach an existing row. Reading the meta default here gives the value the field
    advertises, without writing to the database.
    """
    stored = (settings.get("websocket_url") or "").strip()
    if stored:
        return stored
    return (settings.meta.get_field("websocket_url").default or "").strip()


def phone_state(settings) -> dict:
    state, detail = webrtc_state(settings)
    return {
        "registered": False,
        "in_call": False,
        "state": state,
        "detail": detail,
    }


def _labels(fieldnames: list[str]) -> str:
    try:
        from smartprocess_navatel.integrations.navatel.api import field_labels

        return field_labels(fieldnames)
    except Exception:
        return "، ".join(fieldnames)
