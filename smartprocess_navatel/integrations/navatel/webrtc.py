"""WebRTC readiness. A saved URL is not a connection."""

from smartprocess_navatel.integrations.navatel.readiness import config_state
from smartprocess_navatel.integrations.navatel.states import DISABLED, READY

DETAILS = {
    DISABLED: "WebRTC غیرفعال است.",
    READY: "تنظیمات کامل است. این صفحه سوکت باز نمی‌کند و ثبت (Register) انجام نمی‌دهد.",
}


def webrtc_state(settings) -> tuple[str, str]:
    state, missing = config_state(settings, "webrtc_configuration_status")
    if missing:
        return state, "فیلدهای لازم خالی است: " + _labels(missing)
    return state, DETAILS.get(state, "")


def _labels(fieldnames: list[str]) -> str:
    try:
        from smartprocess_navatel.integrations.navatel.api import field_labels

        return field_labels(fieldnames)
    except Exception:
        return "، ".join(fieldnames)


def phone_state(settings) -> dict:
    state, detail = webrtc_state(settings)
    return {
        "registered": False,
        "in_call": False,
        "state": state,
        "detail": detail,
    }
