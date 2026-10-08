"""The browser softphone: who may register, and what they are allowed to know.

A browser SIP client has to hold the SIP password in its own memory to answer the SIP
digest challenge of REGISTER / INVITE. That is a property of SIP over WebSocket, not a
design choice, so this module states it plainly and then limits it as far as the
technology allows:

* The only identity ever resolved is the signed-in user's own mapping, through
  ``sip.effective_sip_config``. There is no Administrator fallback and no shared
  ``sip_username`` fallback, so one employee can never register another's account.
* The password leaves the server once, over POST with the session and CSRF check, in the
  response of ``get_my_softphone_credentials``, and only when every gate below is open.
* The password is never logged, never audited, never written to an error, and never part
  of a generic response. Every other answer reports it as a boolean.
* Nothing is stored in the browser: the page keeps the value in a closure for the
  lifetime of the SIP session only.

Security fact, not a bug: while a browser softphone is registered, that plaintext SIP
password exists in the memory of that browser tab. The only way to avoid it is to not
run a browser softphone.
"""

import hashlib

import frappe
from frappe import _

from smartprocess_navatel.integrations.navatel.config import load_config, secret
from smartprocess_navatel.integrations.navatel.mapping import DEVICE_BROWSER, DEVICE_DEFAULT, DEVICE_MODES
from smartprocess_navatel.integrations.navatel.normalization import format_for_dial
from smartprocess_navatel.integrations.navatel.notify import resolve_caller
from smartprocess_navatel.integrations.navatel.sip import effective_sip_config, missing_identity_fields
from smartprocess_navatel.integrations.navatel.states import (
    WEBRTC_SESSION_CODES,
    lifecycle_for_state_code,
    webrtc_lifecycle_vocabulary,
    webrtc_session_vocabulary,
)
from smartprocess_navatel.integrations.navatel.webrtc import effective_websocket_url

SETTINGS = "Navatel Settings"

# Where an operator finds the full phone surface. Advertised to the browser so the call
# popup can offer one link instead of hardcoding a route.
STANDALONE_ROUTE = "/navatel_softphone"

# A caller number arrives over SIP, so it is treated as untrusted text. Far longer than
# any real number, and short enough to keep a lookup cheap.
MAX_CALLER_LENGTH = 64

DEFAULT_DTMF_MODE = "SIP INFO"
DEFAULT_PREFERRED_CODEC = "g711 ulaw"
FALLBACK_REGISTER_EXPIRES = 600

# How often an open browser tab re-reads its own decision when no push arrives. A mode
# change must invalidate a live SIP registration in seconds, not at the end of
# ``sip_register_expires`` (3600 s), so the fallback is short and cheap: the answer
# carries no secret and no business data.
STATE_CHECK_SECONDS = 30

# The push that says «your own decision may have changed». The payload is empty: it is a
# wake-up call, and every tab asks for its own state with its own permissions.
REALTIME_STATE_EVENT = "navatel_softphone_state"

# Access decisions, in the order they are evaluated.
REASON_OK = "ok"
REASON_SETTINGS_DISABLED = "settings_disabled"
REASON_WEBRTC_DISABLED = "webrtc_disabled"
REASON_CONFIG_INCOMPLETE = "config_incomplete"
REASON_NO_MAPPING = "no_mapping"
REASON_SIP_DISABLED = "sip_disabled"
REASON_DEVICE_IP_PHONE = "device_ip_phone"
REASON_USERNAME_MISSING = "sip_username_missing"
REASON_PASSWORD_MISSING = "sip_password_missing"

REASON_LABELS = {
    REASON_OK: "این کاربر می‌تواند با مرورگر ثبت (Register) شود.",
    REASON_SETTINGS_DISABLED: "اتصال نواتل غیرفعال است.",
    REASON_WEBRTC_DISABLED: "WebRTC در تنظیمات نواتل غیرفعال است.",
    REASON_CONFIG_INCOMPLETE: "تنظیمات زیرساخت WebRTC کامل نیست.",
    REASON_NO_MAPPING: "برای شما «نگاشت کاربران/داخلی‌ها» ثبت نشده است.",
    REASON_SIP_DISABLED: "حساب SIP برای شما فعال نشده است.",
    REASON_DEVICE_IP_PHONE: (
        "روش استفاده از تلفن شما «تلفن IP» است، پس مرورگر ثبت نمی‌شود. برای استفاده از "
        "تلفن مرورگری، «روش استفاده از تلفن» را به «کامپیوتر / WebRTC» تغییر دهید."
    ),
    REASON_USERNAME_MISSING: "نام کاربری SIP شما ثبت نشده است.",
    REASON_PASSWORD_MISSING: "رمز SIP شما ثبت نشده است.",
}

# Which registration status a refusal corresponds to. Only «غیرفعال» and «تنظیم نشده» can
# be decided server-side: the rest describe a browser session and are reported by it.
REASON_STATE_CODES = {
    REASON_SETTINGS_DISABLED: "disabled",
    REASON_WEBRTC_DISABLED: "disabled",
    REASON_CONFIG_INCOMPLETE: "not_configured",
    REASON_NO_MAPPING: "not_configured",
    REASON_SIP_DISABLED: "not_configured",
    REASON_DEVICE_IP_PHONE: "not_configured",
    REASON_USERNAME_MISSING: "not_configured",
    REASON_PASSWORD_MISSING: "not_configured",
    REASON_OK: "ready",
}


@frappe.whitelist()
def get_my_softphone_state() -> dict:
    """Is this user allowed to register, and what may the page know? No secret here."""
    return access_state(_current_user())


@frappe.whitelist(methods=["POST"])
def get_my_softphone_credentials() -> dict:
    """The credential of the signed-in user's own SIP account, for one browser session.

    POST only, so the session and the CSRF token are both required. It refuses rather
    than degrades: a user who is not allowed to register gets a message, never a
    borrowed identity.
    """
    user = _current_user()
    state = access_state(user)
    if not state["allowed"]:
        frappe.throw(_("ثبت تلفن مرورگری مجاز نیست: {0}").format(state["reason_label"]))
    return credentials(user)


@frappe.whitelist()
def describe_incoming_caller(number: str | None = None) -> dict:
    """Who is calling, in the words the call popup shows. No secret, no document leak.

    The number comes from the SIP INVITE, so it is untrusted: it is length-limited here
    and matched through the shared normalisation helpers. An ambiguous match is reported
    as «ناشناس» rather than guessed, and a record the caller may not read is withheld.
    """
    state = access_state(_current_user())
    if not state["allowed"]:
        frappe.throw(_("نمایش تماس ورودی مجاز نیست: {0}").format(state["reason_label"]))
    return resolve_caller(_limited(number))


@frappe.whitelist()
def get_dial_target(number: str | None = None) -> dict:
    """Shape a destination for Navatel with the shared dial format, not a local rule.

    The signed-in user types whatever they are used to; the value the browser puts in
    the SIP Request-URI is the one Navatel is already configured to receive. The
    conversion itself lives in ``normalization.format_for_dial``, driven by the
    ``dial_number_format`` setting — the same helper Click-to-Dial uses.
    """
    state = access_state(_current_user())
    if not state["allowed"]:
        frappe.throw(_("تماس خروجی از مرورگر مجاز نیست: {0}").format(state["reason_label"]))
    return dial_target(_limited(number))


def access_state(user: str) -> dict:
    """The full decision for one user, with every field safe to hand to a browser."""
    config = load_config()
    settings = frappe.get_single(SETTINGS)
    sip = effective_sip_config(user)
    row = _mapping_row(sip.mapping)
    reason = _reason(config, settings, sip, row)
    state_code = REASON_STATE_CODES[reason]
    return {
        "user": user,
        "allowed": reason == REASON_OK,
        "reason": reason,
        "reason_label": REASON_LABELS[reason],
        "state_code": state_code,
        "state": WEBRTC_SESSION_CODES[state_code],
        "lifecycle": lifecycle_for_state_code(state_code),
        "lifecycle_states": webrtc_lifecycle_vocabulary(),
        "device_mode": _device_mode(row),
        "device_modes": list(DEVICE_MODES),
        "sip_username": sip.sip_username if reason == REASON_OK else None,
        "sip_password_set": sip.has_password,
        "missing_labels": missing_identity_fields(sip),
        "config": client_config(settings),
        "standalone_route": STANDALONE_ROUTE,
        # A fingerprint of the decision, so an open tab can notice a change it cannot
        # see: device mode, SIP identity, password rotation or a relevant setting.
        "state_token": state_token(user, reason, row, settings),
        "state_check_seconds": STATE_CHECK_SECONDS,
        # A desktop notification is a second alert for a hidden tab, never the SIP
        # channel itself, so it is only offered when the notification path is on.
        "browser_notifications": bool(config.notify_incoming_calls),
        # Connection internals belong to the person who has to debug them.
        "can_diagnose": "System Manager" in frappe.get_roles(user),
        "session_states": webrtc_session_vocabulary(),
    }


def dial_target(number: str | None) -> dict:
    """The destination to dial, with the format that produced it reported back."""
    config = load_config()
    settings = frappe.get_single(SETTINGS)
    raw = (number or "").strip()
    shaped = format_for_dial(raw, config.dial_number_format, config.default_country_code) if raw else ""
    domain = (settings.get("sip_domain") or "").strip()
    return {
        "input": raw,
        "dial_target": shaped,
        "sip_uri": f"sip:{shaped}@{domain}" if shaped and domain else "",
        "format": config.dial_number_format,
        "changed": bool(shaped and shaped != raw),
    }


def _limited(number: str | None) -> str:
    """Bound an untrusted SIP value before it is used for a lookup."""
    return "" if number is None else str(number).strip()[:MAX_CALLER_LENGTH]


def client_config(settings=None) -> dict:
    """Shared, non-secret WebRTC settings. Safe to render into any page."""
    settings = settings or frappe.get_single(SETTINGS)
    stun = (settings.get("ice_stun_server") or "").strip()
    turn = (settings.get("turn_server") or "").strip()
    return {
        "wss_url": effective_websocket_url(settings),
        "sip_domain": (settings.get("sip_domain") or "").strip(),
        "transport": "WSS",
        "register_expires": _register_expires(settings),
        "preferred_codec": _preferred_codec(settings),
        "dtmf_mode": _dtmf_mode(settings),
        "use_srtp": bool(settings.get("use_srtp")),
        # Reported so the page can say out loud that no relay is configured. Navatel has
        # not supplied a STUN or TURN server, and none is invented here.
        "stun_configured": bool(stun),
        "turn_configured": bool(turn),
        "ice_server_count": len(_ice_servers(settings, with_credentials=False)),
    }


def credentials(user: str) -> dict:
    """Build the one response that carries the SIP password. Never logged, never reused."""
    settings = frappe.get_single(SETTINGS)
    sip = effective_sip_config(user)
    return {
        "sip_username": sip.sip_username,
        "sip_password": sip.sip_password,
        "sip_domain": (settings.get("sip_domain") or "").strip(),
        "wss_url": effective_websocket_url(settings),
        "display_name": _display_name(user),
        "register_expires": _register_expires(settings),
        "preferred_codec": _preferred_codec(settings),
        "dtmf_mode": _dtmf_mode(settings),
        "use_srtp": bool(settings.get("use_srtp")),
        "pc_config": {"iceServers": _ice_servers(settings, with_credentials=True)},
    }


def _reason(config, settings, sip, row: dict | None) -> str:
    if not config.enabled:
        return REASON_SETTINGS_DISABLED
    if not settings.get("webrtc_enabled"):
        return REASON_WEBRTC_DISABLED
    if not (effective_websocket_url(settings) and (settings.get("sip_domain") or "").strip()):
        return REASON_CONFIG_INCOMPLETE
    if row is None:
        return REASON_NO_MAPPING
    if not sip.sip_enabled:
        return REASON_SIP_DISABLED
    if _device_mode(row) != DEVICE_BROWSER:
        return REASON_DEVICE_IP_PHONE
    if not sip.sip_username:
        return REASON_USERNAME_MISSING
    if not sip.has_password:
        return REASON_PASSWORD_MISSING
    return REASON_OK


def state_token(user: str, reason: str, row: dict | None, settings) -> str:
    """A fingerprint of the decision. Not a secret and not a credential.

    The browser stores the fingerprint it registered with and compares it on every
    check. It moves exactly when something the browser depends on moves: the mapping
    (device mode, SIP register name, SIP password — any save touches ``modified``) or one
    of the settings that feed the SIP session. An unrelated settings save does not move
    it, so it never replaces a registration for nothing.

    Nothing here is reversible into a value: the inputs are non-secret, the relay password
    enters only as a truncated hash, and only the first 32 hex characters are returned.
    """
    fields = (
        "enabled",
        "sip_enabled",
        "sip_domain",
        "sip_server_host",
        "sip_port",
        "sip_transport",
        "sip_register_expires",
        "webrtc_enabled",
        "websocket_url",
        "websocket_port",
        "webrtc_sip_uri",
        "use_srtp",
        "ice_stun_server",
        "turn_server",
        "turn_username",
    )
    values = [str((row or {}).get("name") or ""), str((row or {}).get("modified") or "")]
    values.append(str((row or {}).get("device_mode") or ""))
    values += [str(settings.get(field) or "") for field in fields]
    if (settings.get("turn_server") or "").strip():
        values.append(relay_secret_fingerprint())
    return hashlib.sha256("|".join([user, reason] + values).encode("utf-8")).hexdigest()[:32]


def relay_secret_fingerprint() -> str:
    """Enough of a hash to notice a rotated relay secret, and nothing more."""
    return hashlib.sha256(str(secret("turn_password") or "").encode("utf-8")).hexdigest()[:8]


def notify_mapping_changed(doc=None, method=None):
    """``doc_events`` on Navatel User Mapping: wake the one employee whose row changed.

    Only that user is told, and the message carries no data at all. A tab that receives
    it re-reads its own state and, if «روش استفاده از تلفن» is no longer
    «کامپیوتر / WebRTC», drops its SIP registration instead of holding the extension for
    the rest of the registration expiry.
    """
    user = ((doc and doc.get("user")) or "").strip()
    if user:
        _publish_state_changed(user)


def notify_settings_changed(doc=None, method=None):
    """``doc_events`` on Navatel Settings, which feeds every decision.

    Which employees this save affects is not known without walking every mapping, and the
    message is empty, so one site-wide wake-up call is the honest minimum.
    """
    _publish_state_changed()


def _publish_state_changed(user: str | None = None):
    try:
        frappe.publish_realtime(
            REALTIME_STATE_EVENT, message={}, user=user, after_commit=True
        )
    except Exception:
        # A missed wake-up call costs one check interval and nothing else, because the
        # browser re-reads its own state on a timer as well. A save must never fail here.
        pass


def _mapping_row(mapping_name: str) -> dict | None:
    rows = frappe.get_all(
        "Navatel User Mapping",
        filters={"name": mapping_name},
        fields=["name", "user", "enabled", "device_mode", "modified"],
        limit=1,
    )
    if not rows:
        return None
    # ``effective_sip_config`` already excluded a disabled row, so this is a sanity check.
    return rows[0] if rows[0].get("enabled") else None


def _device_mode(row: dict | None) -> str:
    """An empty device mode means «تلفن IP»: the value this field was introduced with."""
    value = (row or {}).get("device_mode") or ""
    return value if value in DEVICE_MODES else DEVICE_DEFAULT


def _ice_servers(settings, with_credentials: bool) -> list[dict]:
    """STUN and TURN as configured. An empty list is the honest default.

    ``with_credentials`` is only ever True for the single POST that hands the browser its
    session configuration, because a TURN password is a secret too.
    """
    servers: list[dict] = []
    stun = (settings.get("ice_stun_server") or "").strip()
    if stun:
        servers.append({"urls": [stun]})
    turn = (settings.get("turn_server") or "").strip()
    if turn:
        entry = {"urls": [turn]}
        if with_credentials:
            entry["username"] = (settings.get("turn_username") or "").strip()
            entry["credential"] = secret("turn_password")
        servers.append(entry)
    return servers


def _register_expires(settings) -> int:
    stored = int(settings.get("sip_register_expires") or 0)
    if stored > 0:
        return stored
    default = settings.meta.get_field("sip_register_expires").default
    try:
        return max(1, int(default or FALLBACK_REGISTER_EXPIRES))
    except (TypeError, ValueError):
        return FALLBACK_REGISTER_EXPIRES


def _preferred_codec(settings) -> str:
    """The codec this project prefers, as information.

    The browser sorts the codecs in its own SDP offer and neither JsSIP nor this app
    rewrites SDP, so this value is reported and applied where the library allows it — it
    is never presented as a guarantee.
    """
    return (settings.get("webrtc_preferred_codec") or "").strip() or DEFAULT_PREFERRED_CODEC


def _dtmf_mode(settings) -> str:
    """SIP INFO, the only DTMF transport JsSIP sends and the one Navatel documents."""
    return (settings.get("dtmf_mode") or "").strip() or DEFAULT_DTMF_MODE


def _display_name(user: str) -> str:
    return (frappe.db.get_value("User", user, "full_name") or user).strip()


def _current_user() -> str:
    if not frappe.session.user or frappe.session.user == "Guest":
        frappe.throw(_("دسترسی مجاز نیست"), frappe.PermissionError)
    return frappe.session.user
