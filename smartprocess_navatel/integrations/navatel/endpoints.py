"""Endpoint templates come from Navatel Settings. Code only fills placeholders."""

import string
import urllib.parse

ENDPOINT_PLACEHOLDERS = {
    "cdr_logs_endpoint": {"tenant", "offset"},
    "cdr_full_logs_endpoint": {"tenant", "offset"},
    "missed_calls_endpoint": {"offset"},
    "click_to_dial_endpoint": set(),
    "recording_download_endpoint": {"path"},
}


class EndpointError(ValueError):
    pass


def placeholders(template: str) -> set[str]:
    try:
        return {name for _, name, _, _ in string.Formatter().parse(template) if name is not None}
    except ValueError as exc:
        raise EndpointError(str(exc))


def endpoint_problem(template: str | None, allowed: set[str]) -> str | None:
    """Return a Persian reason when the template is not a safe relative path."""
    text = (template or "").strip()
    if not text:
        return "خالی است"
    if not text.startswith("/") or text.startswith("//") or "://" in text:
        return "باید یک مسیر نسبی باشد که با / شروع می‌شود (آدرس کامل مجاز نیست)"
    if any(char.isspace() for char in text) or "\\" in text or ".." in text.split("/"):
        return "فاصله، \\ یا .. مجاز نیست"
    try:
        names = placeholders(text)
    except EndpointError:
        return "آکولادها { } درست بسته نشده‌اند"
    unknown = names - allowed
    if unknown:
        allowed_text = "، ".join("{" + name + "}" for name in sorted(allowed)) or "هیچ"
        return f"متغیر نامعتبر: {', '.join(sorted(unknown))} — متغیرهای مجاز: {allowed_text}"
    return None


def render_endpoint(template: str, allowed: set[str], **values) -> str:
    problem = endpoint_problem(template, allowed)
    if problem:
        raise EndpointError(problem)
    text = template.strip()
    used = placeholders(text)
    safe_values = {}
    for name in used:
        value = values.get(name)
        if value is None or str(value).strip() == "":
            raise EndpointError(f"مقدار {{{name}}} خالی است")
        safe_values[name] = _quote(name, value)
    return text.format(**safe_values)


def _quote(name: str, value) -> str:
    if name == "offset":
        number = int(value)
        if number < 0:
            raise EndpointError("Offset نمی‌تواند منفی باشد")
        return str(number)
    if name == "path":
        return urllib.parse.quote(str(value).lstrip("/"), safe="/")
    return urllib.parse.quote(str(value).strip(), safe="")
