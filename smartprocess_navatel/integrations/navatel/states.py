"""Status vocabulary shown in Navatel Settings and on the status page."""

NOT_CONFIGURED = "تنظیم نشده"
READY = "آماده تست"
CONNECTED = "متصل"
ERROR = "خطا"
DISABLED = "غیرفعال"

ALL_STATES = (NOT_CONFIGURED, READY, CONNECTED, ERROR, DISABLED)

# Only a real response or an accepted webhook may set these.
TESTED_STATES = (CONNECTED, ERROR)

# Registration vocabulary for the browser softphone. A SIP registration happens in one
# browser session, so the server never stores these on its own: it publishes the
# vocabulary and lets the client report what it actually observed.
REGISTERING = "در حال ثبت"
REGISTERED = "ثبت شده"
REGISTRATION_ERROR = "خطای ثبت"
MEDIA_ERROR = "خطای رسانه"

WEBRTC_SESSION_STATES = (
    DISABLED,
    NOT_CONFIGURED,
    READY,
    REGISTERING,
    REGISTERED,
    REGISTRATION_ERROR,
    MEDIA_ERROR,
)

# Stable codes for the softphone page. The wording above stays on the server so the UI
# never invents its own vocabulary.
WEBRTC_SESSION_CODES = {
    "disabled": DISABLED,
    "not_configured": NOT_CONFIGURED,
    "ready": READY,
    "registering": REGISTERING,
    "registered": REGISTERED,
    "registration_error": REGISTRATION_ERROR,
    "media_error": MEDIA_ERROR,
}

# Lifecycle of the single browser phone. Four plain words describe what the operator
# cares about while working, in the order they happen; the registration vocabulary above
# stays available for diagnostics. Like the registration states, only the browser can
# report «آماده تماس»: it is the side that holds the SIP session.
CONNECTING = "در حال اتصال"
AVAILABLE = "آماده تماس"
DISCONNECTED = "قطع ارتباط"
FAILED = "خطا"

WEBRTC_LIFECYCLE_CODES = {
    "connecting": CONNECTING,
    "available": AVAILABLE,
    "disconnected": DISCONNECTED,
    "error": FAILED,
}

# Which lifecycle word belongs to a server-side gate decision. The two refusals that are
# permanent until an operator changes a setting are «خطا»; a usable configuration is
# «در حال اتصال» until the browser reports otherwise.
LIFECYCLE_BY_STATE_CODE = {
    "disabled": FAILED,
    "not_configured": FAILED,
    "ready": CONNECTING,
}

INDICATORS = {
    CONNECTED: "green",
    REGISTERED: "green",
    AVAILABLE: "green",
    READY: "blue",
    REGISTERING: "blue",
    CONNECTING: "blue",
    ERROR: "red",
    REGISTRATION_ERROR: "red",
    MEDIA_ERROR: "red",
    FAILED: "red",
    NOT_CONFIGURED: "orange",
    DISABLED: "gray",
    DISCONNECTED: "orange",
}


def indicator(state: str) -> str:
    return INDICATORS.get(state, "gray")


def webrtc_session_vocabulary() -> list[dict]:
    """The status wording the softphone page must reuse, in reporting order."""
    return [
        {"code": code, "state": label, "indicator": indicator(label)}
        for code, label in WEBRTC_SESSION_CODES.items()
    ]


def webrtc_lifecycle_vocabulary() -> list[dict]:
    """The four words the browser phone shows an operator, in reporting order."""
    return [
        {"code": code, "state": label, "indicator": indicator(label)}
        for code, label in WEBRTC_LIFECYCLE_CODES.items()
    ]


def lifecycle_for_state_code(state_code: str) -> str:
    """The lifecycle word implied by a server-side gate decision.

    Only a refusal is decided here. Everything after «در حال اتصال» is reported by the
    browser, because only the browser can observe a SIP registration.
    """
    return LIFECYCLE_BY_STATE_CODE.get(state_code, FAILED)
