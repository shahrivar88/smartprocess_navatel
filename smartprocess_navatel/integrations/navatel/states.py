"""Status vocabulary shown in Navatel Settings and on the status page."""

NOT_CONFIGURED = "تنظیم نشده"
READY = "آماده تست"
CONNECTED = "متصل"
ERROR = "خطا"
DISABLED = "غیرفعال"

ALL_STATES = (NOT_CONFIGURED, READY, CONNECTED, ERROR, DISABLED)

# Only a real response or an accepted webhook may set these.
TESTED_STATES = (CONNECTED, ERROR)

INDICATORS = {
    CONNECTED: "green",
    READY: "blue",
    ERROR: "red",
    NOT_CONFIGURED: "orange",
    DISABLED: "gray",
}


def indicator(state: str) -> str:
    return INDICATORS.get(state, "gray")
