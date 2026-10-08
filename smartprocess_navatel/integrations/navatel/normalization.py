"""Deterministic phone normalization. The original raw value is never rewritten.

Two public layers live here and they are deliberately separate:

* ``normalize_phone`` / ``format_for_dial`` / ``format_for_display`` / ``match_candidates``
  are the dialling and presentation helpers. ``normalize_phone`` accepts a supported
  Iranian **mobile** only, so a landline, a foreign number or an extension is never
  turned into a guessed international number on the way to the PBX.
* ``identity`` / ``lookup_keys`` are the single identity layer the Navatel phonebook uses.
  They classify a value (mobile, landline, extension, foreign, malformed), produce one
  canonical form for matching, and produce every shape a stored value could have been
  saved in — so ``+989121234567`` finds a Contact saved as ``09121234567`` and a Customer
  saved as ``+98-09121234567`` (the shape Frappe's own ``Phone`` field stores), and the
  other way round.

Every shape decision is made in exactly one place, ``national_of``: a new storage shape
to recognize is a change to ``lookup_keys`` only, never a second implementation in the
phonebook, the popup, the Call Log or the callback. Nothing here writes to a document.
"""

import re
from dataclasses import dataclass

# An internal PBX extension is short. A recognised national number never is.
EXTENSION_MAX_DIGITS = 6

KIND_MOBILE = "mobile"
KIND_LANDLINE = "landline"
KIND_EXTENSION = "extension"
KIND_FOREIGN = "foreign"
KIND_UNKNOWN = "unknown"

# Persian (۰..۹) and Arabic-Indic (٠..٩) digits. A number typed on a Persian keyboard
# names the same phone as one typed on a Latin keyboard, so the digits are folded before
# anything else looks at the value.
_DIGIT_FOLD = {ord(character): str(index) for index, character in enumerate("۰۱۲۳۴۵۶۷۸۹")}
_DIGIT_FOLD.update({ord(character): str(index) for index, character in enumerate("٠١٢٣٤٥٦٧٨٩")})

# The separators a number is written with. The international prefix is not one of them.
_SEPARATORS = re.compile(r"[\u00a0\u200c\s().-]")

# Fewer digits than this is not a number search: «09» would match nearly every record and
# answer nothing. One constant, because a partial search and the dialer's own validation
# must refuse the same inputs.
MIN_NUMBER_QUERY_DIGITS = 3


def fold_digits(value: str | None) -> str:
    """The value with Persian and Arabic-Indic digits replaced by ASCII digits."""
    return str(value if value is not None else "").translate(_DIGIT_FOLD)


def digits_only(value: str | None) -> str:
    return re.sub(r"\D", "", fold_digits(value))


def compact_number(value: str | None) -> str:
    """The value with separators removed and one explicit international prefix kept.

    ``+98 911 511 9557``, ``+98-911-511-9557``, ``(+98) 911 511 9557`` and
    ``00989115119557`` all reduce to ``+989115119557``.
    """
    text = fold_digits(value).strip()
    if not text:
        return ""
    cleaned = _SEPARATORS.sub("", text)
    if cleaned.startswith("+"):
        return "+" + digits_only(cleaned)
    if cleaned.startswith("00"):
        return "+" + digits_only(cleaned[2:])
    return digits_only(cleaned)


def national_of(compact: str, country: str = "98") -> str | None:
    """The ten-digit national part of a number of ``country``, or None.

    The same national number is written with the country code, without it, with the
    national trunk ``0``, and — in Frappe's own ``Phone`` field — with *both*, joined by a
    dash. All of those are recognized here, and the trunk ``0`` that follows an explicit
    country code is dropped, so ``+98`` + ``09115119557`` becomes ``+989115119557`` and
    never ``+9809115119557``.

    Only the configured country's own format is recognized: a foreign number, an
    extension and a malformed value fall through and are never rewritten, so this can
    never corrupt a number it does not understand.
    """
    country = digits_only(country) or "98"
    if not compact:
        return None

    international = f"+{country}"
    if compact.startswith(international):
        national = compact[len(international) :]
    elif compact.startswith(country) and len(compact) >= len(country) + 9:
        national = compact[len(country) :]
    elif compact.startswith("0"):
        return _ten_digits(compact[1:])
    else:
        return None

    if len(national) == 11 and national.startswith("0"):
        national = national[1:]
    return _ten_digits(national)


def _ten_digits(national: str) -> str | None:
    """The national number when it really is ten digits with no remaining trunk."""
    if len(national) == 10 and not national.startswith("0"):
        return national
    return None


def _kind_of(national: str) -> str:
    """Iranian mobiles start with ``9``; every other ten-digit national is a landline."""
    return KIND_MOBILE if national.startswith("9") else KIND_LANDLINE


def normalize_phone(raw: str | None, default_country_code: str = "98") -> str | None:
    """Return E.164 for a supported Iranian **mobile**, otherwise None.

    Supported inputs: 09xxxxxxxxx, 989xxxxxxxxx, +989xxxxxxxxx, 00989xxxxxxxxx, and the
    ``+98-09xxxxxxxxx`` shape Frappe's ``Phone`` field stores. A landline, an extension
    and a foreign number are refused rather than guessed: the caller (``format_for_dial``)
    then sends the value exactly as it was entered.
    """
    value = identity(raw, default_country_code)
    if value.kind == KIND_MOBILE and value.canonical:
        return value.canonical
    return None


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

    Iran is dialled nationally, so ``+989121234567``, ``989121234567`` and the
    ``+98-09121234567`` shape Frappe's ``Phone`` field stores are all shown as
    ``09121234567``. Only a recognized national number of the configured country is
    rewritten: an extension (``210``), a foreign number (``+14155552671``) and a
    malformed value are returned exactly as they came in, so no value is ever corrupted.
    Stored and matching values stay canonical; this is a presentation helper only.
    """
    value = identity(raw, default_country_code)
    if value.kind in (KIND_MOBILE, KIND_LANDLINE):
        return value.display
    return "" if raw is None else str(raw).strip()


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


# --------------------------------------------------------------- identities


@dataclass(frozen=True)
class PhoneIdentity:
    """One phone value, classified once. ``raw`` is never altered."""

    raw: str
    canonical: str | None
    display: str
    kind: str
    national: str | None = None

    @property
    def is_internal_shape(self) -> bool:
        return self.kind == KIND_EXTENSION

    @property
    def is_usable(self) -> bool:
        return bool(self.canonical or self.kind in (KIND_EXTENSION, KIND_FOREIGN))


def identity(raw: str | None, default_country_code: str = "98") -> PhoneIdentity:
    """Classify ``raw`` without changing it.

    Only the configured country's national shapes are rewritten. A foreign number, an
    extension and a malformed value keep their displayed text and are only given a
    canonical key when that key can be derived honestly.
    """
    text = "" if raw is None else str(raw).strip()
    if not text:
        return PhoneIdentity(raw="", canonical=None, display="", kind=KIND_UNKNOWN)

    country = digits_only(default_country_code) or "98"
    compact = compact_number(text)
    digits = digits_only(text)

    if compact.startswith("+"):
        # An explicit international value states its own country. The configured country
        # is the one case whose national display shape is known; anything else is kept
        # exactly as it was written.
        national = national_of(compact, country)
        if national:
            return PhoneIdentity(
                raw=text,
                canonical=f"+{country}{national}",
                display="0" + national,
                kind=_kind_of(national),
                national=national,
            )
        # ``compact`` already turned a ``00`` prefix into ``+``, so the foreign key is the
        # explicit country plus its digits — never the ``00`` text as if it were a code.
        international = digits_only(compact)
        return PhoneIdentity(
            raw=text,
            canonical=f"+{international}" if international else None,
            display=text,
            kind=KIND_FOREIGN,
        )


    national = national_of(compact, country)
    if national:
        return PhoneIdentity(
            raw=text,
            canonical=f"+{country}{national}",
            display="0" + national,
            kind=_kind_of(national),
            national=national,
        )

    if digits and len(digits) <= EXTENSION_MAX_DIGITS:
        return PhoneIdentity(raw=text, canonical=None, display=text, kind=KIND_EXTENSION)

    return PhoneIdentity(raw=text, canonical=None, display=text, kind=KIND_UNKNOWN)


def lookup_keys(raw: str | None, default_country_code: str = "98") -> list[str]:
    """Every shape a correct match could be stored as, most canonical first.

    A miss is never a guess: these are the same number written differently, so trying all
    of them only widens the match, it never invents an identity. An extension yields its
    own text only — it is never expanded into a phone number.

    The storage shapes include the one Frappe's own ``Phone`` field writes, an ISD and the
    typed text joined by a dash (``+98-09121234567``, and ``+98-9121234567`` when the
    trunk was not typed). A number saved that way is the same identity as the one the PBX
    reports, so a lookup has to try it; the stored value itself is never rewritten.
    """
    value = identity(raw, default_country_code)
    country = digits_only(default_country_code) or "98"
    keys: list[str] = []

    if value.canonical:
        keys.append(value.canonical)

    if value.national:
        national = value.national
        keys.extend(
            (
                f"0{national}",
                f"{country}{national}",
                national,
                f"+{country}-0{national}",
                f"+{country}-{national}",
            )
        )

    if value.kind == KIND_EXTENSION:
        keys.append(value.raw)

    digits = digits_only(value.raw)
    if digits:
        keys.append(digits)
    if value.raw:
        keys.append(value.raw)

    return _dedupe(keys)


def partial_lookup_keys(fragment: str | None, default_country_code: str = "98") -> list[str]:
    """Every shape a *fragment* of a number could be stored in, so an old phonebook finds it.

    A whole number has one identity and ``lookup_keys`` lists its spellings. A fragment
    has none: an operator typing ``0912`` is looking for a mobile that may be saved as
    ``+989121234567``, and a plain „does it contain 0912?" test would never see it. So the
    fragment is widened the same way the number itself is — the trunk ``0`` dropped or
    replaced by the country code — and the search then asks whether *any* of those shapes
    appears inside the stored value.

    Only the fragment is reshaped; nothing is invented about the number being searched for,
    and a fragment shorter than ``MIN_NUMBER_QUERY_DIGITS`` yields nothing at all, because
    it would match nearly every row.
    """
    digits = digits_only(fragment)
    if len(digits) < MIN_NUMBER_QUERY_DIGITS:
        return []
    country = digits_only(default_country_code) or "98"
    keys = [digits]

    if digits.startswith("0"):
        national = digits[1:]
        keys.extend((national, f"{country}{national}"))
    elif digits.startswith(country) and len(digits) > len(country):
        national = digits[len(country) :]
        keys.extend((national, f"0{national}"))
    else:
        # A national fragment typed without its trunk or its country: the stored value may
        # carry either, so both prefixed shapes are offered as well.
        keys.extend((f"0{digits}", f"{country}{digits}"))

    return _dedupe([key for key in keys if len(digits_only(key)) >= MIN_NUMBER_QUERY_DIGITS])


def _dedupe(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result
