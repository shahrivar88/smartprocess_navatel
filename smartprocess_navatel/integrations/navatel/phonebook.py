"""The Navatel phonebook: one deterministic resolver for every phone number.

Why it exists
-------------
A CRM operator should never have to read a SIP username. Before this module, a number
was looked up in exactly one place — CRM's own ``get_contact_lead_or_deal_from_number``
— so a number stored on a Customer's primary Contact, on an Address, on an ERPNext Lead
or in a custom field was simply "unknown". And an internal extension was never looked up
at all, which is why both sides of a Call Log could read like our own numbers.

What it does
------------
``resolve`` answers one question for one number: is this one of our own identities, or
which external party is it, and how should it be shown? It never guesses:

* internal identities come from ``Navatel User Mapping`` only (extension or SIP
  username), never from a numeric shape;
* external parties come from the DocTypes listed in ``SOURCE_FIELDS`` plus the fields a
  System Manager explicitly added in «فیلدهای تلفن اضافی»;
* a number that matches more than one *unrelated* record is reported as ambiguous
  («چند مخاطب») with no reference, instead of picking one;
* every candidate is filtered through ``frappe.has_permission`` before it is shown, so a
  popup or a Call Log can never disclose a document the operator may not read.

Cost
----
One number costs a bounded set of queries — one per configured source field. ``resolve``
remembers each answer for the rest of the request and hands out a copy, so a list page
that repeats the same caller, or asks about the two sides of twenty rows, pays for every
*distinct* number once. Nothing is remembered beyond the request, so a cached answer can
never be shown under permissions it was not checked with.
"""

from dataclasses import dataclass, field

import frappe

from smartprocess_navatel.integrations.navatel.mapping import MAPPING
from smartprocess_navatel.integrations.navatel.normalization import (
    MIN_NUMBER_QUERY_DIGITS,
    PhoneIdentity,
    digits_only,
    identity,
    lookup_keys,
    partial_lookup_keys,
)

UNKNOWN_NAME = "شماره ناشناس"
AMBIGUOUS_NAME = "چند مخاطب"

# How a matched party is picked when one number belongs to several records. A live
# business object beats the master record, and a person beats the company account, so a
# Contact and the Customer it is the primary contact of collapse into one party.
PARTY_PRIORITY = (
    "CRM Deal",
    "CRM Lead",
    "CRM Organization",
    "Contact",
    "Lead",
    "Customer",
    "Supplier",
    "Address",
)

DISPLAY_NAME_ONLY = "فقط نام"
DISPLAY_NUMBER_ONLY = "فقط شماره"
DISPLAY_NAME_AND_NUMBER = "نام + شماره"
DISPLAY_MODES = (DISPLAY_NAME_ONLY, DISPLAY_NUMBER_ONLY, DISPLAY_NAME_AND_NUMBER)

INTERNAL_DISPLAY_USER = "نام کاربر"
INTERNAL_DISPLAY_CUSTOM = "نام نمایشی تماس"
INTERNAL_DISPLAY_EXTENSION = "داخلی / SIP Username"
INTERNAL_DISPLAY_NAME_AND_EXTENSION = "نام + داخلی"
INTERNAL_DISPLAY_MODES = (
    INTERNAL_DISPLAY_USER,
    INTERNAL_DISPLAY_CUSTOM,
    INTERNAL_DISPLAY_EXTENSION,
    INTERNAL_DISPLAY_NAME_AND_EXTENSION,
)

DEFAULT_DISPLAY_MODE = DISPLAY_NAME_AND_NUMBER
DEFAULT_INTERNAL_DISPLAY_MODE = INTERNAL_DISPLAY_USER
DEFAULT_MAX_MATCHES = 25

# A dialer search is a bounded scan over a handful of small tables, not a full-text
# index. Both the result count and the per-source query size are capped, and a caller is
# told when its answer was truncated, so a partial list is never mistaken for a whole one.
DEFAULT_SEARCH_LIMIT = 8
MAX_SEARCH_LIMIT = 25

# Audited from the installed schema (``tabDocField``). Do not add a field here without
# checking that it really exists in the installed apps: a guessed fieldname is exactly
# the kind of silent miss this module exists to remove.
SOURCE_FIELDS = (
    ("Contact", "phone", "full_name", 10),
    ("Contact", "mobile_no", "full_name", 10),
    ("CRM Lead", "phone", "lead_name", 10),
    ("CRM Lead", "mobile_no", "lead_name", 10),
    ("CRM Deal", "phone", "organization", 10),
    ("CRM Deal", "mobile_no", "organization", 10),
    ("Lead", "phone", "lead_name", 20),
    ("Lead", "mobile_no", "lead_name", 20),
    ("Lead", "whatsapp_no", "lead_name", 30),
    ("Customer", "mobile_no", "customer_name", 40),
    ("Supplier", "mobile_no", "supplier_name", 40),
    ("Address", "phone", "address_title", 70),
)

# Child tables that hold numbers. ``(child doctype, phone field, parent doctype, priority)``.
CHILD_SOURCES = (
    ("Contact Phone", "phone", "Contact", 5),
    ("CRM Contacts", "mobile_no", "CRM Deal", 5),
    ("CRM Contacts", "phone", "CRM Deal", 5),
)

# The Contact whose numbers are really this party's numbers.
PRIMARY_CONTACT_FIELDS = (
    ("Customer", "customer_primary_contact"),
    ("Supplier", "supplier_primary_contact"),
)

# The Address this party keeps its phone number on.
PRIMARY_ADDRESS_FIELDS = (
    ("Customer", "customer_primary_address"),
    ("Supplier", "supplier_primary_address"),
    ("CRM Organization", "address"),
    ("Contact", "address"),
)

# A party's own display field, used when no explicit label was found.
TITLE_FIELDS = ("full_name", "lead_name", "organization", "customer_name", "supplier_name", "address_title")

REQUEST_CACHE_KEY = "navatel_phonebook_cache"


@dataclass
class Candidate:
    """One record a number belongs to, before the ambiguity decision."""

    doctype: str
    docname: str
    name: str = ""
    source: str = ""
    priority: int = 50
    numbers: list = field(default_factory=list)
    related: list = field(default_factory=list)


# --------------------------------------------------------------- public API


def settings() -> dict:
    """The phonebook settings, read once per request."""
    cache = _request_cache()
    if "settings" not in cache:
        row = frappe.db.get_singles_dict("Navatel Settings")
        cache["settings"] = {
            "enabled": _flag(row.get("party_resolver_enabled"), True),
            "country": (row.get("default_country_code") or "98").strip() or "98",
            "external_display": row.get("external_party_display") or DEFAULT_DISPLAY_MODE,
            "internal_display": row.get("internal_party_display") or DEFAULT_INTERNAL_DISPLAY_MODE,
            "max_matches": _positive_int(row.get("phone_match_limit"), DEFAULT_MAX_MATCHES),
        }
    return cache["settings"]


def invalidate():
    """Drop this request's cache. Callers never need to: it dies with the request."""
    try:
        delattr(frappe.local, REQUEST_CACHE_KEY)
    except AttributeError:
        pass


def resolve(number: str | None, user: str | None = None) -> dict:
    """Resolve one number. Always returns a dict, never raises, never guesses.

    The answer is remembered for the rest of the request, so a list page that shows the
    same caller twenty times resolves that number once instead of twenty times. A copy is
    handed out, because a caller that decorates its own row must not be able to colour the
    answer the next caller receives. The cache dies with the request, so it can never
    outlive the permission context it was built under.
    """
    text = "" if number is None else str(number).strip()
    cache = _request_cache().setdefault("resolved", {})
    key = (text, user or "")
    if key not in cache:
        cache[key] = _resolve(text, user=user)
    return _copy_party(cache[key])


def resolve_many(numbers, user: str | None = None) -> dict:
    """Resolve a whole page of numbers.

    Returns ``{raw_number: party}``. Each distinct number is looked up once and answered
    from the same request-wide memory as every other call to ``resolve``, so a repeated
    caller is never looked up twice on one page.
    """
    result = {}
    for raw in _dedupe([str(value or "").strip() for value in numbers]):
        result[raw] = resolve(raw, user=user)
    return result


def display_party(party: dict, mode: str | None = None) -> str:
    """«نام», «شماره» or «نام + شماره» for a party, following the configured mode."""
    mode = mode or settings()["external_display"]
    name = (party.get("name") or "").strip()
    number = (party.get("number_display") or party.get("number_raw") or "").strip()
    if mode == DISPLAY_NUMBER_ONLY:
        return number
    if mode == DISPLAY_NAME_ONLY:
        return name or number
    if name and number:
        return f"{name} — {number}"
    return name or number


def party_label(party: dict) -> str:
    """One label for a party, in the wording the settings choose for its kind.

    A colleague and an outside caller are shown by different rules — «نام کاربر» and
    «نام + شماره» — because a name is what identifies a colleague and a number is what
    identifies a customer. This picks the configured wording and nothing else: it changes
    no fact about the call, and it falls back to whatever the party does have.
    """
    if party.get("internal"):
        return (
            internal_label(party.get("user"))
            or (party.get("name") or "").strip()
            or display_party(party)
        )
    return display_party(party)


def internal_label(user: str | None, mode: str | None = None) -> str:
    """A human label for our own side of a call.

    Fallback is deterministic and never invents an identity:
    custom display name -> Frappe User full name -> extension -> SIP username.
    """
    if not user:
        return ""
    mode = mode or settings()["internal_display"]
    row = _internal_row_for_user(user)
    if not row:
        return frappe.db.get_value("User", user, "full_name") or user

    extension = (row.get("extension") or "").strip()
    sip_username = (row.get("sip_username") or "").strip()
    custom = (row.get("display_name") or "").strip()
    full_name = (row.get("full_name") or "").strip()

    if mode == INTERNAL_DISPLAY_CUSTOM:
        return custom or full_name or extension or sip_username or user
    if mode == INTERNAL_DISPLAY_EXTENSION:
        return extension or sip_username or full_name or user
    if mode == INTERNAL_DISPLAY_NAME_AND_EXTENSION:
        name = full_name or custom or user
        tail = extension or sip_username
        return f"{name} — داخلی {tail}" if tail else name
    return full_name or custom or extension or sip_username or user


def internal_identity(number: str | None) -> dict | None:
    """This number as one of our own identities, or None.

    Matching is against ``Navatel User Mapping`` data only. A numeric shape (short
    digits, a ``98…`` username) is never treated as proof of being internal.
    """
    value = (number or "").strip()
    if not value:
        return None
    cache = _request_cache()
    index = cache.get("internal_index")
    if index is None:
        index = _build_internal_index()
        cache["internal_index"] = index
    return index.get(value)


def is_internal_identity(number: str | None) -> bool:
    """True only when the number is literally one of our extensions or SIP usernames."""
    return _internal_lookup(number) is not None


def user_of_identity(number: str | None) -> str | None:
    row = _internal_lookup(number)
    return row.get("user") if row else None


def identity_aliases(value: str | None, default_country_code: str | None = None) -> list[str]:
    """Every shape one identity could be stored or reported in.

    A stored extension and a reported call leg are the same number even when they are
    written differently (``+989121234567``, ``989121234567``, ``09121234567``,
    ``00989121234567``). Comparing canonical shapes on one side alone is not enough: a
    mapping row saved as ``0098912…`` or with spaces has to be found by a call that
    reports the bare country-code shape, and the other way round. Both sides are
    therefore widened to this set.

    The canonical form comes first, and the literal text is always included, so an exact
    stored match keeps working even for a shape the normaliser deliberately does not
    rewrite — an extension, a foreign number, a malformed value. Only the aliases of
    *one* number are produced, so the match widens to the same identity and never to a
    different one.
    """
    text = (value or "").strip()
    if not text:
        return []
    keys = lookup_keys(text, default_country_code or settings()["country"])
    if text not in keys:
        keys.insert(0, text)
    return keys


def is_same_identity(first: str | None, second: str | None) -> bool:
    """Do both values name one and the same identity, however each of them is written?

    The answer is an intersection of the two alias sets: ``+989121234567``,
    ``989121234567``, ``09121234567`` and ``00989121234567`` are four shapes of one
    identity, and a mapping saved with spaces still meets a call that spells it another
    way. Two different numbers never share an alias, so this can never merge two
    identities — it only answers whether there are one or two.
    """
    first_aliases = set(identity_aliases(first))
    if not first_aliases:
        return False
    return bool(first_aliases & set(identity_aliases(second)))


def internal_users_index() -> dict:
    """Excel-like index of every internal identity, for reuse by callers that batch."""
    cache = _request_cache()
    if cache.get("internal_index") is None:
        cache["internal_index"] = _build_internal_index()
    return cache["internal_index"]


def internal_owner_rows() -> list[dict]:
    """Enabled, non-shared mapping rows, read once per request.

    The mapping table is small and bounded, so reading it once is what lets a caller
    compare identities through ``identity_aliases`` without a query per candidate shape.
    It shares the phonebook's request cache, so ``invalidate()`` clears it together with
    the rest: nothing here can outlive the request that built it.
    """
    cache = _request_cache()
    if "internal_owner_rows" not in cache:
        cache["internal_owner_rows"] = frappe.get_all(
            MAPPING,
            filters={"enabled": 1, "shared_extension": 0},
            fields=["user", "extension", "sip_username", "sip_enabled"],
            limit=500,
        )
    return cache["internal_owner_rows"]


def party_numbers(doctype: str, docname: str, user: str | None = None) -> list[dict]:
    """Every readable number of one party, deduplicated, for the call selector."""
    if not doctype or not docname:
        return []
    if not frappe.db.exists(doctype, docname):
        return []
    if not _readable(doctype, docname, user):
        return []

    found = []

    def add(value, label):
        text = str(value or "").strip()
        if not text:
            return
        key = _number_key(text)
        if any(item["_key"] == key for item in found):
            return
        value_identity = identity(text, settings()["country"])
        found.append(
            {
                "_key": key,
                "number": text,
                "display": value_identity.display,
                "kind": value_identity.kind,
                "label": label or "",
            }
        )

    for row in _field_values(doctype, docname):
        add(row["number"], row["label"])

    for contact in _related_contacts(doctype, docname):
        for row in _field_values("Contact", contact):
            add(row["number"], row["label"])

    for address in _related_addresses(doctype, docname):
        for row in _field_values("Address", address):
            add(row["number"], row["label"])

    for row in found:
        row.pop("_key", None)
    return found


def callable_number(number: str | None) -> str:
    """Never dial our own extension back. Returns "" when the number is internal."""
    if is_internal_identity(number):
        return ""
    return (number or "").strip()


# --------------------------------------------------------------------- dialer search
#
# The dialer needs two things ``resolve`` cannot give it: a search over *names*, and a
# search over a *partial* number. Both are answered here, from the same configured
# sources and through the same permission filter, so the dialer can never offer a number
# or a name that a Call Log or a popup would have hidden.
#
# Cost is bounded on purpose: one query per source, each capped, and the answer is
# capped again. A search is a convenience, so a source the operator may not read is
# skipped rather than turned into an error.


def search(query: str | None, limit: int | None = None, user: str | None = None) -> dict:
    """Find our own extensions and the outside parties matching ``query``.

    ``query`` may be a piece of a name («عزیزی»), a piece of a number («0912») or an
    extension. Returns ``{"results": [...], "truncated": bool}``. A party appears once per
    distinct number, so a business with three numbers is three dialable rows and not one
    row that hides two of them.
    """
    text = (query or "").strip()
    if not text:
        return {"results": [], "truncated": False}

    wanted = _search_limit(limit)
    # Every source is asked for one row more than the caller wanted. That extra row is
    # what makes «there is more» an observed fact rather than a guess: a source capped at
    # exactly ``wanted`` cannot tell a complete answer from a cut-off one, so the dialer
    # would never be told that its list is partial.
    probe = wanted + 1
    digits = _number_query(text)
    results = _search_internal(text, digits, probe)
    results.extend(_search_parties(text, digits, probe, user=user))
    ranked = _rank_results(results)
    return {"results": ranked[:wanted], "truncated": len(ranked) > wanted}


def _search_limit(limit) -> int:
    try:
        wanted = int(limit)
    except (TypeError, ValueError):
        return DEFAULT_SEARCH_LIMIT
    return max(1, min(wanted, MAX_SEARCH_LIMIT))


def _number_query(text: str) -> str:
    """The digits of a query, when it is a number query at all. Persian digits fold first."""
    digits = digits_only(text)
    return digits if len(digits) >= MIN_NUMBER_QUERY_DIGITS else ""


def _search_internal(text: str, digits: str, limit: int) -> list[dict]:
    """Our own extensions. Only ``Navatel User Mapping`` is read, plus the display name
    the popup already shows for a colleague — no ``User`` query is added for a search."""
    or_filters = [["display_name", "like", f"%{text}%"], ["user", "like", f"%{text}%"]]
    shapes = (partial_lookup_keys(digits, settings()["country"]) or [digits]) if digits else [text]
    for fieldname in ("extension", "sip_username"):
        or_filters.extend([fieldname, "like", f"%{shape}%"] for shape in shapes)

    rows = frappe.get_all(
        MAPPING,
        filters={"enabled": 1},
        or_filters=or_filters,
        fields=["user", "extension", "sip_username", "display_name", "shared_extension"],
        limit=limit,
    )
    found = []
    for row in rows:
        number = (row.get("extension") or row.get("sip_username") or "").strip()
        if not number:
            continue
        label = (row.get("display_name") or "").strip() or internal_label(row.get("user"))
        found.append(
            {
                "internal": True,
                "doctype": MAPPING,
                "docname": row.get("user"),
                "label": label,
                "number": number,
                "number_display": number,
                "source": MAPPING,
                "priority": 0,
                "shared": bool(row.get("shared_extension")),
            }
        )
    return found


def _search_parties(text: str, digits: str, limit: int, user: str | None) -> list[dict]:
    """Outside parties, from every configured source, filtered by ``frappe.has_permission``.

    ``frappe.get_list`` is used rather than ``frappe.db.get_all`` for exactly that reason:
    it applies the role permissions and the ``permission_query_conditions`` of the DocType
    being searched. A source this user may not read is skipped, never widened.
    """
    found = []

    for doctype, label_field, number_fields, priority in _search_sources():
        for row in _search_rows(doctype, label_field, number_fields, text, digits, limit):
            for number in _numbers_of(row, number_fields, digits):
                found.append(
                    {
                        "internal": False,
                        "doctype": doctype,
                        "docname": row.get("name"),
                        "label": _title(doctype, row.get("name"), row.get(label_field)),
                        "number": number,
                        "number_display": identity(number, settings()["country"]).display,
                        "source": f"{doctype}.{label_field or ''}".rstrip("."),
                        "priority": priority,
                    }
                )

    for child_doctype, fieldname, parent_doctype, priority in CHILD_SOURCES:
        or_filters = _number_or_filters(child_doctype, (fieldname,), digits)
        if not or_filters:
            continue
        for row in _search_child_rows(child_doctype, parent_doctype, fieldname, or_filters, limit):
            # The parent is the record; its permission is the one that decides.
            if not _readable(parent_doctype, row.get("parent"), user):
                continue
            found.append(
                {
                    "internal": False,
                    "doctype": parent_doctype,
                    "docname": row.get("parent"),
                    "label": _title(parent_doctype, row.get("parent"), None),
                    "number": row.get(fieldname),
                    "number_display": identity(row.get(fieldname), settings()["country"]).display,
                    "source": f"{child_doctype}.{fieldname}",
                    "priority": priority,
                }
            )
    return found


def _search_sources() -> list[tuple[str, str | None, tuple, int]]:
    """``(doctype, label field, number fields, priority)`` for the searchable sources.

    Built from ``SOURCE_FIELDS`` so the dialer searches exactly the fields the resolver
    already trusts, plus whatever a System Manager added in «فیلدهای تلفن اضافی».
    """
    grouped: dict[str, dict] = {}
    for doctype, fieldname, label_field, priority in SOURCE_FIELDS + tuple(_allowlist_entries_as_sources()):
        if doctype == "Address":
            # An Address is a place, not a party to dial: a search that answered with a
            # street address would offer the operator the wrong thing to call.
            continue
        entry = grouped.setdefault(doctype, {"label": label_field, "numbers": [], "priority": priority})
        if fieldname not in entry["numbers"]:
            entry["numbers"].append(fieldname)
        if priority < entry["priority"]:
            entry["priority"] = priority
    return [
        (doctype, entry["label"], tuple(entry["numbers"]), entry["priority"])
        for doctype, entry in grouped.items()
    ]


def _allowlist_entries_as_sources() -> list[tuple]:
    """The configured extra fields, in the same shape as ``SOURCE_FIELDS``."""
    return [
        (entry["doctype"], entry["fieldname"], None, entry["priority"])
        for entry in _allowlist_entries()
        if not entry["table_fieldname"]
    ]


def _search_rows(doctype, label_field, number_fields, text, digits, limit) -> list[dict]:
    """One bounded query per source: a name match, a number match, or both."""
    if not doctype or not frappe.db.exists("DocType", doctype):
        return []
    fields = ["name"]
    for fieldname in (label_field, *(number_fields or ())):
        if fieldname and frappe.db.has_column(doctype, fieldname) and fieldname not in fields:
            fields.append(fieldname)

    or_filters = []
    if label_field and frappe.db.has_column(doctype, label_field):
        or_filters.append([label_field, "like", f"%{text}%"])
    or_filters.extend(_number_or_filters(doctype, number_fields, digits))
    if not or_filters:
        return []
    return _list_rows(doctype, or_filters, fields, limit)


def _search_child_rows(child_doctype, parent_doctype, fieldname, or_filters, limit) -> list[dict]:
    """Child tables hold numbers no searchable field on the parent has.

    A child table has no DocPerm of its own, so it is read with ``get_all`` and the
    *parent* is the record whose read permission decides whether the row may be shown.
    ``_search_parties`` applies that check before it accepts the row.
    """
    if not frappe.db.exists("DocType", child_doctype) or not frappe.db.has_column(child_doctype, fieldname):
        return []
    try:
        return frappe.get_all(
            child_doctype,
            filters={"parenttype": parent_doctype},
            or_filters=or_filters,
            fields=["parent", fieldname],
            limit=limit,
        )
    except Exception:
        frappe.clear_last_message()
        return []


def _number_or_filters(doctype: str, number_fields, digits) -> list[list]:
    """One ``like`` filter per shape of the fragment, per field.

    A stored number is rarely written the way it is typed, so the fragment is widened the
    same way a whole number is: ``0912`` also matches a value saved as ``+98912…``. Only
    the fragment is reshaped; the stored value is never rewritten.
    """
    if not digits:
        return []
    shapes = partial_lookup_keys(digits, settings()["country"]) or [digits]
    return [
        [fieldname, "like", f"%{shape}%"]
        for fieldname in (number_fields or ())
        if fieldname and frappe.db.has_column(doctype, fieldname)
        for shape in shapes
    ]


def _list_rows(doctype: str, or_filters, fields, limit) -> list[dict]:
    """``frappe.get_list`` under the caller's own permissions, with a source never fatal."""
    try:
        return frappe.get_list(doctype, or_filters=or_filters, fields=fields, limit=limit)
    except Exception:
        # A DocType this user has no role permission for is simply not searched. The
        # message Frappe queued for the failed query must not surface as a search error.
        frappe.clear_last_message()
        return []


def _numbers_of(row: dict, number_fields, digits) -> list[str]:
    """The row's dialable numbers: the one that matched first, then the rest.

    «Matched» is decided with the same widened shapes the query used, so the number the
    operator was looking for is the one the row leads with.
    """
    shapes = partial_lookup_keys(digits, settings()["country"]) or [digits]
    matched, other = [], []
    for fieldname in number_fields or ():
        value = str(row.get(fieldname) or "").strip()
        if not value:
            continue
        stored = digits_only(value)
        if not digits:
            other.append(value)
        elif any(shape in stored for shape in shapes):
            matched.append(value)
        elif value not in other:
            other.append(value)
    return _dedupe(matched + other)


def _rank_results(results: list[dict]) -> list[dict]:
    """One row per dialable number, best match first.

    A colleague outranks a customer record, and a live CRM object outranks a master
    record — the same order ``resolve`` already uses, so the dialer and the popup agree
    about who is who. Two rows that name the same number and the same record collapse.
    """
    seen = set()
    unique = []
    for row in results:
        number = str(row.get("number") or "").strip()
        if not number:
            continue
        key = (row.get("doctype"), row.get("docname"), _number_key(number))
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return sorted(
        unique,
        key=lambda row: (
            0 if row.get("internal") else 1,
            _rank(row.get("doctype")),
            row.get("priority", 50),
            str(row.get("label") or ""),
        ),
    )


# A field can only be offered to the resolver when it can really hold a phone number. A
# Link, an Int or a Date cannot, and pointing the resolver at one would look like a number
# that never matches rather than like a configuration mistake.
PHONE_CAPABLE_FIELDTYPES = ("Data", "Phone", "Text", "Small Text", "Long Text")


def validate_allowlist_row(row):
    """Reject a typo before it can silently disable a number.

    Called from ``Navatel Settings.validate``, so a row naming a DocType, a field or a
    child table that does not exist is refused when the settings are saved. What this
    cannot decide is read permission: which user may see a number is decided per user at
    resolve time (``frappe.has_permission``), never at configuration time.
    """
    doctype = (row.reference_doctype or "").strip()
    fieldname = (row.fieldname or "").strip()
    if not doctype or not fieldname:
        return
    if not frappe.db.exists("DocType", doctype):
        frappe.throw(frappe._("DocType «{0}» وجود ندارد").format(doctype))

    meta = frappe.get_meta(doctype)
    meta_field = meta.get_field(fieldname)
    if not meta_field:
        frappe.throw(frappe._("فیلد «{0}» در {1} وجود ندارد").format(fieldname, doctype))

    table_field = (row.table_fieldname or "").strip()
    table_phone = (row.table_phone_field or "").strip()
    if table_field or table_phone:
        if not (table_field and table_phone):
            frappe.throw(frappe._("برای حالت جدول، هم نام فیلد جدول و هم فیلد شماره لازم است"))
        child_meta_field = meta.get_field(table_field)
        if not child_meta_field or child_meta_field.fieldtype != "Table":
            frappe.throw(frappe._("«{0}» در {1} یک Table نیست").format(table_field, doctype))
        child_phone_field = frappe.get_meta(child_meta_field.options).get_field(table_phone)
        if not child_phone_field:
            frappe.throw(
                frappe._("فیلد «{0}» در {1} وجود ندارد").format(table_phone, child_meta_field.options)
            )
        _require_phone_capable(child_phone_field, table_phone, child_meta_field.options)
    elif meta_field.fieldtype == "Table":
        frappe.throw(frappe._("«{0}» یک Table است؛ نام فیلد جدول فرزند را پر کنید").format(fieldname))
    else:
        _require_phone_capable(meta_field, fieldname, doctype)


def _require_phone_capable(meta_field, fieldname: str, doctype: str):
    if meta_field.fieldtype not in PHONE_CAPABLE_FIELDTYPES:
        frappe.throw(
            frappe._("فیلد «{0}» در {1} از نوع {2} است و مقدار تلفن نمی‌پذیرد").format(
                fieldname, doctype, meta_field.fieldtype
            )
        )


# --------------------------------------------------------------- resolution internals


def _resolve(number: str | None, user: str | None = None) -> dict:
    country = settings()["country"]
    value = identity(number, country)
    result = {
        "number_raw": value.raw,
        "number_display": value.display,
        "number_canonical": value.canonical,
        "kind": value.kind,
        "internal": False,
        "ambiguous": False,
        "name": UNKNOWN_NAME,
        "doctype": None,
        "docname": None,
        "user": None,
        "extension": None,
        "source": None,
        "numbers": [],
        "related": [],
    }
    if not value.raw:
        return result

    internal = _internal_lookup(value.raw)
    if internal:
        result.update(
            internal=True,
            name=internal.get("label") or internal.get("user"),
            user=internal.get("user"),
            extension=internal.get("extension") or internal.get("sip_username"),
            source="Navatel User Mapping",
        )
        return result

    if not settings()["enabled"]:
        return result

    candidates = _candidates(value, user=user)
    winner = _pick(candidates)
    if winner is None:
        if candidates:
            result["ambiguous"] = True
            result["name"] = AMBIGUOUS_NAME
        return result

    result.update(
        name=winner.name or UNKNOWN_NAME,
        doctype=winner.doctype,
        docname=winner.docname,
        source=winner.source,
        numbers=_number_rows(winner),
        related=winner.related,
    )
    return result


def _candidates(value: PhoneIdentity, user: str | None) -> list[Candidate]:
    """Every readable party this number belongs to, from every configured source."""
    keys = lookup_keys(value.raw, settings()["country"])
    if not keys:
        return []

    found: dict[tuple[str, str], Candidate] = {}

    def consider(doctype, docname, label, number, source, priority):
        if not doctype or not docname:
            return
        key = (doctype, docname)
        entry = found.get(key)
        if entry is None:
            if not _readable(doctype, docname, user):
                return
            entry = Candidate(
                doctype=doctype,
                docname=docname,
                name=_title(doctype, docname, label),
                source=source,
                priority=priority,
            )
            found[key] = entry
        text = str(number or "").strip()
        if text and text not in entry.numbers:
            entry.numbers.append(text)

    for doctype, fieldname, label_field, priority in SOURCE_FIELDS:
        if doctype == "Address":
            # An Address is handled by the block below, where it is resolved to the party
            # it belongs to. Looking it up here too would be the same query twice.
            continue
        for row in _rows_matching(doctype, fieldname, keys, label_field):
            consider(doctype, row["name"], row["_label"], row["_value"], f"{doctype}.{fieldname}", priority)

    for row in _rows_matching("Address", "phone", keys, "address_title"):
        # An Address belongs to a party through the standard Dynamic Link table or as
        # that party's primary address. The owner is the party the operator wants, so it
        # is considered first and outranks the bare Address in ``PARTY_PRIORITY``.
        owners = _address_parties(row["name"])
        if owners:
            for doctype, docname in owners:
                consider(doctype, docname, None, row["_value"], "Address.phone", 65)
        else:
            consider("Address", row["name"], row["_label"], row["_value"], "Address.phone", 70)

    for child_doctype, fieldname, parent_doctype, priority in CHILD_SOURCES:
        for row in _rows_matching(child_doctype, fieldname, keys, None, parenttype=parent_doctype):
            consider(parent_doctype, row["parent"], None, row["_value"], f"{child_doctype}.{fieldname}", priority)

    for entry in _allowlist_entries():
        table_field = entry["table_fieldname"]
        if table_field:
            for row in _rows_matching(
                entry["child_doctype"], entry["table_phone_field"], keys, None, parenttype=entry["doctype"]
            ):
                consider(
                    entry["doctype"],
                    row["parent"],
                    # The configured label names the *field* («شماره دفتر»), never the
                    # counterparty. Using it as the party name would print a field label
                    # in the «طرف تماس» column, so the record's own title field is used
                    # instead — exactly like every audited child source above.
                    None,
                    row["_value"],
                    f"{entry['doctype']}.{table_field}.{entry['table_phone_field']}",
                    entry["priority"],
                )
        else:
            for row in _rows_matching(entry["doctype"], entry["fieldname"], keys, None):
                consider(
                    entry["doctype"],
                    row["name"],
                    None,
                    row["_value"],
                    f"{entry['doctype']}.{entry['fieldname']}",
                    entry["priority"],
                )

    _attach_related_numbers(found.values(), user=user)
    return list(found.values())


def _attach_related_numbers(candidates, user: str | None):
    """Give every candidate its full readable number list, for the call selector."""
    for candidate in candidates:
        numbers = list(candidate.numbers)
        for contact in _related_contacts(candidate.doctype, candidate.docname):
            numbers.extend(row["number"] for row in _field_values("Contact", contact))
        for address in _related_addresses(candidate.doctype, candidate.docname):
            numbers.extend(row["number"] for row in _field_values("Address", address))
        candidate.numbers = _dedupe(numbers)


def _number_rows(candidate: Candidate) -> list[dict]:
    rows = []
    for raw in candidate.numbers:
        value = identity(raw, settings()["country"])
        rows.append({"number": raw, "display": value.display, "kind": value.kind})
    return rows


def _pick(candidates: list[Candidate]) -> Candidate | None:
    """The single best candidate, or None when the match is genuinely ambiguous.

    Candidates are collapsed first: a Contact and the Customer it is the primary contact
    of, and the same record reached through two fields, are one party, not four. Only
    unrelated records at the same priority make a match ambiguous.
    """
    if not candidates:
        return None

    collapsed = _collapse(candidates)
    if len(collapsed) > settings()["max_matches"]:
        return None

    ranked = sorted(collapsed, key=lambda item: (_rank(item.doctype), item.priority, item.docname))
    top_rank = _rank(ranked[0].doctype)
    top = [item for item in ranked if _rank(item.doctype) == top_rank]
    if len(top) > 1:
        return None
    winner = top[0]
    winner.related = [
        {"doctype": item.doctype, "docname": item.docname, "name": item.name}
        for item in ranked[1:]
        if _same_graph(winner, item)
    ]
    return winner


def _collapse(candidates: list[Candidate]) -> list[Candidate]:
    """Merge records that describe one party rather than several."""
    merged: list[Candidate] = []
    for candidate in candidates:
        target = next((item for item in merged if _same_graph(item, candidate)), None)
        if target is None:
            merged.append(candidate)
            continue
        for number in candidate.numbers:
            if number not in target.numbers:
                target.numbers.append(number)
        loser = {"doctype": target.doctype, "docname": target.docname, "name": target.name}
        if _rank(candidate.doctype) < _rank(target.doctype):
            target.related.append(loser)
            target.doctype = candidate.doctype
            target.docname = candidate.docname
            target.name = candidate.name
            target.source = candidate.source
            target.priority = candidate.priority
        else:
            target.related.append(
                {"doctype": candidate.doctype, "docname": candidate.docname, "name": candidate.name}
            )
    return merged


def _same_graph(first: Candidate, second: Candidate) -> bool:
    """Do these two records describe the same counterparty?"""
    if first.doctype == second.doctype and first.docname == second.docname:
        return True
    first_graph = _graph_names(first.doctype, first.docname)
    second_graph = _graph_names(second.doctype, second.docname)
    # A link seen from either direction is enough: Contact.links -> Customer, and
    # Customer.customer_primary_contact -> Contact describe the same relationship.
    return (
        second.docname in first_graph
        or first.docname in second_graph
        or bool(first_graph & second_graph)
    )


def _graph_names(doctype: str, docname: str) -> set:
    """The names of the records this record is the same party as."""
    cache = _request_cache().setdefault("graph", {})
    key = (doctype, docname)
    if key in cache:
        return cache[key]

    names = set()
    if doctype == "CRM Deal" and frappe.db.has_column("CRM Deal", "contact"):
        linked = frappe.db.get_value("CRM Deal", docname, "contact")
        if linked:
            names.add(linked)
    if doctype in ("Contact", "Address"):
        names.update(_dynamic_link_targets(doctype, docname))
    if doctype == "Contact":
        for party_doctype, field in PRIMARY_CONTACT_FIELDS:
            names.update(_names_where(party_doctype, field, docname))
    if doctype in ("Customer", "Supplier"):
        field = "customer_primary_contact" if doctype == "Customer" else "supplier_primary_contact"
        if frappe.db.has_column(doctype, field):
            contact = frappe.db.get_value(doctype, docname, field)
            if contact:
                names.add(contact)
    cache[key] = names
    return names


def _dynamic_link_targets(doctype: str, docname: str) -> set:
    """The records a Contact/Address is linked to through the Dynamic Link table."""
    if not frappe.db.has_column(doctype, "links"):
        return set()
    rows = frappe.get_all(
        "Dynamic Link",
        filters={"parenttype": doctype, "parent": docname},
        fields=["link_doctype", "link_name"],
        limit=50,
    )
    return {row.link_name for row in rows if row.link_name and row.link_doctype in PARTY_PRIORITY}


def _address_parties(address: str) -> list[tuple[str, str]]:
    """The business parties an Address belongs to. An unowned Address is skipped."""
    found: list[tuple[str, str]] = []
    rows = frappe.get_all(
        "Dynamic Link",
        filters={"parenttype": "Address", "parent": address},
        fields=["link_doctype", "link_name"],
        limit=25,
    )
    for row in rows:
        if row.link_name and row.link_doctype in PARTY_PRIORITY and row.link_doctype != "Address":
            found.append((row.link_doctype, row.link_name))

    for doctype, fieldname in PRIMARY_ADDRESS_FIELDS:
        for name in _names_where(doctype, fieldname, address):
            found.append((doctype, name))
    return _dedupe_pairs(found)


def _names_where(doctype: str, fieldname: str, value: str) -> set:
    if not frappe.db.has_column(doctype, fieldname):
        return set()
    rows = frappe.get_all(doctype, filters={fieldname: value}, pluck="name", limit=25)
    return {row for row in rows if row}


def _related_contacts(doctype: str, docname: str) -> list[str]:
    """Contacts whose numbers are also this party's numbers."""
    if doctype == "CRM Deal" and frappe.db.has_column("CRM Deal", "contacts"):
        rows = frappe.get_all(
            "CRM Contacts",
            filters={"parent": docname, "parenttype": "CRM Deal"},
            pluck="contact",
            limit=25,
        )
        return [row for row in rows if row]
    if doctype == "Contact":
        return [docname]
    result = []
    for party_doctype, fieldname in PRIMARY_CONTACT_FIELDS:
        if doctype == party_doctype and frappe.db.has_column(doctype, fieldname):
            value = frappe.db.get_value(doctype, docname, fieldname)
            if value:
                result.append(value)
    return result


def _related_addresses(doctype: str, docname: str) -> list[str]:
    result = []
    for party_doctype, fieldname in PRIMARY_ADDRESS_FIELDS:
        if doctype == party_doctype and frappe.db.has_column(doctype, fieldname):
            value = frappe.db.get_value(doctype, docname, fieldname)
            if value:
                result.append(value)
    return result


def _field_values(doctype: str, docname: str) -> list[dict]:
    """The numbers stored on one document, from audited fields only."""
    found = []
    for source_doctype, fieldname, _label, _priority in SOURCE_FIELDS:
        if source_doctype != doctype or not frappe.db.has_column(doctype, fieldname):
            continue
        value = frappe.db.get_value(doctype, docname, fieldname)
        if value:
            found.append({"number": value, "label": frappe.get_meta(doctype).get_label(fieldname)})
    for child_doctype, fieldname, parent_doctype, _priority in CHILD_SOURCES:
        if parent_doctype != doctype:
            continue
        rows = frappe.get_all(
            child_doctype,
            filters={"parent": docname, "parenttype": doctype},
            pluck=fieldname,
            limit=25,
        )
        found.extend({"number": row, "label": frappe._("شماره")} for row in rows if row)
    for entry in _allowlist_entries():
        if entry["doctype"] != doctype:
            continue
        if entry["table_fieldname"]:
            rows = frappe.get_all(
                entry["child_doctype"],
                filters={"parent": docname, "parenttype": doctype},
                pluck=entry["table_phone_field"],
                limit=25,
            )
            found.extend({"number": row, "label": entry["label"]} for row in rows if row)
        else:
            value = frappe.db.get_value(doctype, docname, entry["fieldname"])
            if value:
                found.append({"number": value, "label": entry["label"]})
    return found


# --------------------------------------------------------------- query helpers


def _rows_matching(
    doctype: str,
    fieldname: str,
    keys: list[str],
    label_field,
    parenttype: str | None = None,
) -> list[dict]:
    """Rows whose ``fieldname`` is one of ``keys``. One bounded query per source field."""
    if not frappe.db.has_column(doctype, fieldname):
        return []
    fields = ["name", fieldname]
    if parenttype:
        fields.append("parent")
    if label_field and frappe.db.has_column(doctype, label_field):
        fields.append(label_field)

    filters = {fieldname: ["in", keys]}
    if parenttype:
        filters["parenttype"] = parenttype
    try:
        rows = frappe.get_all(
            doctype,
            filters=filters,
            fields=fields,
            limit=settings()["max_matches"] + 1,
            distinct=True,
        )
    except Exception:
        return []

    result = []
    for row in rows:
        value = row.get(fieldname)
        if not value:
            continue
        result.append(
            {
                "name": row.get("name"),
                "parent": row.get("parent"),
                "_value": value,
                "_label": row.get(label_field) if label_field else None,
            }
        )
    return result


def _allowlist_entries() -> list[dict]:
    cache = _request_cache()
    if "allowlist" not in cache:
        entries = []
        if frappe.db.exists("DocType", "Navatel Phone Field"):
            rows = frappe.get_all(
                "Navatel Phone Field",
                filters={"parenttype": "Navatel Settings", "enabled": 1},
                fields=[
                    "reference_doctype",
                    "fieldname",
                    "label",
                    "priority",
                    "table_fieldname",
                    "table_phone_field",
                ],
                limit=100,
            )
            for row in rows:
                doctype = (row.reference_doctype or "").strip()
                fieldname = (row.fieldname or "").strip()
                if not doctype or not fieldname:
                    continue
                if not frappe.db.exists("DocType", doctype) or not frappe.db.has_column(doctype, fieldname):
                    continue
                table_field = (row.table_fieldname or "").strip()
                table_phone = (row.table_phone_field or "").strip()
                child_doctype = ""
                if table_field:
                    meta_field = frappe.get_meta(doctype).get_field(table_field)
                    if not meta_field or not meta_field.options:
                        continue
                    child_doctype = meta_field.options
                    if not frappe.db.has_column(child_doctype, table_phone):
                        continue
                entries.append(
                    {
                        "doctype": doctype,
                        "fieldname": fieldname,
                        "label": row.label or frappe.get_meta(doctype).get_label(fieldname),
                        "priority": int(row.priority or 50),
                        "table_fieldname": table_field,
                        "table_phone_field": table_phone,
                        "child_doctype": child_doctype,
                    }
                )
        cache["allowlist"] = entries
    return cache["allowlist"]


def _build_internal_index() -> dict:
    """Extension and SIP username -> mapping row. Built once per request.

    A key that belongs to more than one employee, and a shared/queue extension, are
    still *our* number, but they are nobody's to name. They are therefore indexed
    without a user instead of being resolved to whichever row the database returned
    first: naming the wrong colleague on a Call Log is worse than naming none.
    ``mapping.user_for_extension`` refuses the same values for routing, so both layers
    agree and neither guesses.
    """
    index: dict[str, dict] = {}
    ownerless: set[str] = set()
    rows = frappe.get_all(
        MAPPING,
        filters={"enabled": 1},
        fields=[
            "user",
            "extension",
            "sip_username",
            "display_name",
            "device_mode",
            "default_outgoing",
            "shared_extension",
        ],
        limit=500,
    )
    full_names = {}
    for row in rows:
        user = row.get("user")
        if user and user not in full_names:
            full_names[user] = (frappe.db.get_value("User", user, "full_name") or "").strip()
        entry = {
            "user": user,
            "extension": row.get("extension"),
            "sip_username": row.get("sip_username"),
            "display_name": row.get("display_name"),
            "device_mode": row.get("device_mode"),
            "label": (row.get("display_name") or "").strip()
            or full_names.get(user)
            or (row.get("extension") or "").strip()
            or user,
        }
        for key in (row.get("extension"), row.get("sip_username")):
            cleaned = str(key or "").strip()
            if not cleaned:
                continue
            # The number is indexed under every shape it could be written in, not only
            # under the text this row happens to hold. A mapping saved as ``0098912…``
            # must still recognise a call that reports ``+98912…``, otherwise a real
            # internal leg looks like a customer call and a real call fails to route.
            for alias in identity_aliases(cleaned):
                if alias in ownerless:
                    continue
                if row.get("shared_extension"):
                    ownerless.add(alias)
                    index.pop(alias, None)
                    continue
                existing = index.get(alias)
                if existing is None:
                    index[alias] = entry
                elif existing.get("user") != user:
                    ownerless.add(alias)
                    index.pop(alias, None)

    for key in ownerless:
        # Kept in the index so the number is still recognised as our own, with no name
        # to attach to it. The number itself is the honest label.
        index[key] = {
            "user": None,
            "extension": None,
            "sip_username": None,
            "display_name": None,
            "device_mode": None,
            "label": key,
        }
    return index


def _internal_lookup(number: str | None) -> dict | None:
    """Match an internal identity in every shape the same username could arrive in."""
    value = (number or "").strip()
    if not value:
        return None
    index = internal_users_index()
    found = index.get(value)
    if found:
        return found
    for key in lookup_keys(value, settings()["country"]):
        found = index.get(key)
        if found:
            return found
    return None


def _internal_row_for_user(user: str) -> dict | None:
    cache = _request_cache().setdefault("internal_users", {})
    if user not in cache:
        rows = frappe.get_all(
            MAPPING,
            filters={"user": user, "enabled": 1},
            fields=["user", "extension", "sip_username", "display_name", "default_outgoing"],
            order_by="default_outgoing desc, modified desc",
            limit=1,
        )
        row = dict(rows[0]) if rows else None
        if row:
            row["full_name"] = frappe.db.get_value("User", user, "full_name")
        cache[user] = row
    return cache[user]


def _readable(doctype: str, docname: str, user: str | None) -> bool:
    """May this user read this record? A popup is never a permission bypass."""
    if not doctype or not docname:
        return False
    if not frappe.db.exists(doctype, docname):
        return False

    previous = None
    if user and user != frappe.session.user:
        previous = frappe.session.user
        frappe.set_user(user)
    try:
        return bool(frappe.has_permission(doctype, "read", docname))
    except Exception:
        return False
    finally:
        if previous:
            frappe.set_user(previous)


def _title(doctype: str, docname: str, label) -> str:
    if label:
        return str(label).strip()
    for fieldname in TITLE_FIELDS:
        if frappe.db.has_column(doctype, fieldname):
            value = frappe.db.get_value(doctype, docname, fieldname)
            if value:
                return str(value).strip()
    return ""


def _rank(doctype: str) -> int:
    try:
        return PARTY_PRIORITY.index(doctype)
    except ValueError:
        return len(PARTY_PRIORITY)


def _number_key(text: str) -> str:
    value = identity(text, settings()["country"])
    return value.canonical or digits_only(text) or str(text).strip()


# --------------------------------------------------------------- small helpers


def _request_cache() -> dict:
    cache = getattr(frappe.local, REQUEST_CACHE_KEY, None)
    if cache is None:
        cache = {}
        setattr(frappe.local, REQUEST_CACHE_KEY, cache)
    return cache


def _dedupe(values) -> list:
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _copy_party(party: dict) -> dict:
    """A party a caller may decorate without touching the next caller's answer."""
    copy = dict(party)
    copy["numbers"] = [dict(row) for row in party.get("numbers") or []]
    copy["related"] = [dict(row) for row in party.get("related") or []]
    return copy


def _dedupe_pairs(pairs) -> list:
    seen = set()
    result = []
    for pair in pairs:
        if pair and pair not in seen:
            seen.add(pair)
            result.append(pair)
    return result


def _flag(value, default: bool) -> bool:
    if value is None or value == "":
        return default
    return bool(int(value))


def _positive_int(value, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default
