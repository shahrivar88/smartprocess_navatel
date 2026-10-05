"""Deterministic phone normalization. The original raw value is never rewritten."""

import re


def digits_only(value: str) -> str:
    return re.sub(r"\D", "", value or "")


def normalize_phone(raw: str | None, default_country_code: str = "98") -> str | None:
    """Return E.164 for supported Iranian shapes, otherwise None.

    Supported inputs: 09xxxxxxxxx, 989xxxxxxxxx, +989xxxxxxxxx, 00989xxxxxxxxx.
    """
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    country = digits_only(default_country_code) or "98"
    compact = text.replace(" ", "").replace("-", "")
    if compact.startswith("+"):
        compact = "+" + digits_only(compact)
    elif compact.startswith("00"):
        compact = "+" + digits_only(compact[2:])
    else:
        compact = digits_only(compact)

    national = _iran_national(compact, country)
    if not national:
        return None
    return f"+{country}{national}"


DIAL_FORMAT_INTERNATIONAL_DIGITS = "98XXXXXXXXXX (بدون +)"
DIAL_FORMAT_E164 = "+98XXXXXXXXXX (E.164)"
DIAL_FORMAT_NATIONAL = "09XXXXXXXXX (ملی)"
DIAL_FORMAT_AS_ENTERED = "بدون تغییر"


def format_for_dial(raw: str, mode: str, default_country_code: str = "98") -> str:
    """Shape a destination for Navatel. Unsupported numbers are sent as entered."""
    text = (raw or "").strip()
    if mode == DIAL_FORMAT_AS_ENTERED:
        return text
    e164 = normalize_phone(text, default_country_code)
    if not e164:
        return text
    if mode == DIAL_FORMAT_E164:
        return e164
    country = digits_only(default_country_code) or "98"
    if mode == DIAL_FORMAT_NATIONAL:
        return "0" + e164[len(country) + 1 :]
    return e164[1:]


def format_for_display(raw: str | None, default_country_code: str = "98") -> str:
    """User-facing shape of a phone number, for CRM UI and notifications.

    Iran is dialled nationally, so ``+989121234567`` and ``989121234567`` are both
    shown as ``09121234567``. Only a recognised Iranian number is rewritten: an
    extension (``210``), a foreign number (``+14155552671``) and a malformed value
    are returned exactly as they came in, so no value is ever corrupted. Stored and
    matching values stay canonical; this is a presentation helper only.
    """
    if raw is None:
        return ""
    text = str(raw).strip()
    if not text:
        return ""
    country = digits_only(default_country_code) or "98"
    national = _display_national(text, country)
    if not national:
        return text
    return "0" + national


def _display_national(text: str, country: str) -> str | None:
    """The ten-digit national part of a recognised Iranian number, else None."""
    compact = text.replace(" ", "").replace("-", "")
    if compact.startswith("+"):
        compact = "+" + digits_only(compact)
    elif compact.startswith("00"):
        compact = "+" + digits_only(compact[2:])
    else:
        compact = digits_only(compact)

    international = f"+{country}"
    if compact.startswith(international):
        national = compact[len(international) :]
    elif compact.startswith(country):
        national = compact[len(country) :]
    elif compact.startswith("0"):
        national = compact[1:]
    else:
        return None
    if len(national) == 10 and national[0] != "0":
        return national
    return None


def match_candidates(raw: str | None, enabled: bool = True, default_country_code: str = "98") -> list[str]:
    if raw is None:
        return []
    original = str(raw).strip()
    candidates = []
    if enabled:
        normalized = normalize_phone(original, default_country_code)
        if normalized:
            candidates.append(normalized)
    if original and original not in candidates:
        candidates.append(original)
    return candidates


def _iran_national(compact: str, country: str) -> str | None:
    international = f"+{country}"
    if compact.startswith(international):
        national = compact[len(international) :]
    elif compact.startswith(country):
        national = compact[len(country) :]
    elif compact.startswith("0"):
        national = compact[1:]
    else:
        return None
    if len(national) == 10 and national.startswith("9"):
        return national
    return None
