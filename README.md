# smartprocess_navatel

> **Project status: pre-release, not licensed.** Version 1.1.4 is verified on a private
> staging stack. No license has been selected and no `LICENSE` file is included; the app
> reports `UNLICENSED`. Do not publish, redistribute, or accept outside contributions
> until the release checklist in [docs/development.md](docs/development.md) is complete.

Navatel (Navaphone) PBX integration for **Frappe CRM** and **ERPNext**.

The app turns Navatel call events into native records: one provider call becomes exactly
one **CRM Call Log**, and the same record carries the CRM timeline activity, the
click-to-call / call-back action and the call recording. On top of that it adds a real
**browser softphone**, a **floating dialer**, one **central phonebook resolver** and a
**scoped access rule** for `CRM Call Log`.

Start with [docs/installation.md](docs/installation.md). The rest of the documentation is
indexed below. A coding agent that opens this repository should start with `AGENTS.md`.

## Documentation

| Document | What it covers |
| --- | --- |
| [Installation](docs/installation.md) | prerequisites, install, first checks |
| [Configuration](docs/configuration.md) | every setting, user mapping, display scopes |
| [Architecture](docs/architecture.md) | request path, modules, extension points |
| [Realtime](docs/realtime.md) | event flow, namespace, proxy requirements |
| [Webhooks](docs/webhooks.md) | endpoints, authentication, lifecycle |
| [WebRTC](docs/webrtc.md) | browser phone, SIP credentials, limits |
| [Compatibility](docs/compatibility.md) | tested versions and support status |
| [Troubleshooting](docs/troubleshooting.md) | symptom → cause → fix |
| [Deployment](docs/deployment.md) | upgrade, rollback, Docker notes |
| [Development](docs/development.md) | tests, layout, release process |
| [Security policy](SECURITY.md) | reporting and security model |
| [Contributing](CONTRIBUTING.md) | workflow and rules |

A Persian overview is in [README.fa.md](README.fa.md).

The app does not modify Frappe, ERPNext or CRM core files. Every extension point it uses
is a documented Frappe hook (`before_request`, `page_renderer`, `override_doctype_class`,
`override_whitelisted_methods`, `permission_query_conditions`, `has_permission`,
`doctype_js`, `doctype_list_js`, `doc_events`). It does not install `frappe/telephony`,
and it does not impersonate Twilio or Exotel.

---

## Table of contents

1. [Compatibility](#compatibility)
2. [Architecture](#architecture)
3. [Installation](#installation)
4. [Navatel Settings](#navatel-settings)
5. [Navatel User Mapping](#navatel-user-mapping)
6. [Browser phone (WebRTC)](#browser-phone-webrtc)
7. [Floating dialer](#floating-dialer)
8. [Call actions (click-to-dial and call-back)](#call-actions-click-to-dial-and-call-back)
9. [Phonebook](#phonebook)
10. [REST token vs. Webhook ApiKey](#rest-token-vs-webhook-apikey)
11. [Webhook endpoints](#webhook-endpoints)
12. [Call / Answer / EndCall lifecycle](#call--answer--endcall-lifecycle)
13. [CRM Call Log](#crm-call-log)
14. [Who may read a Call Log](#who-may-read-a-call-log)
15. [Notifications](#notifications)
16. [CDR reconciliation](#cdr-reconciliation)
17. [Missed calls](#missed-calls)
18. [Recordings](#recordings)
19. [Phone number handling](#phone-number-handling)
20. [Security notes](#security-notes)
21. [Testing](#testing)
22. [Troubleshooting](#troubleshooting)
23. [Upgrade and migrate](#upgrade-and-migrate)
24. [Uninstall](#uninstall)
25. [Capability matrix](#capability-matrix)
26. [Roadmap](#roadmap)
27. [License and third-party code](#license-and-third-party-code)

---

## Compatibility

| Component | Version |
| --- | --- |
| Frappe Framework | v16 |
| ERPNext | v16 |
| Frappe CRM | 1.85.1 or later (verified on 1.89.1) |
| Python | 3.14 |
| JsSIP (vendored, MIT) | 3.13.8 |
| Required apps | `frappe`, `crm` |

`required_apps` is declared in `hooks.py`, so `bench install-app` refuses to run without
CRM. Node.js is only needed to run the optional JavaScript test harnesses; it is not
needed to install or run the app. The softphone uses the vendored JsSIP bundle, so there
is no build step.

---

## Architecture

```
Navatel PBX
   |  HTTPS webhook  (Call / Answer / EndCall)
   v
integrations/navatel/router.py        -> serves the exact provider path, no core edit
   v
integrations/navatel/webhook.py       -> auth, dedupe, raw event archive
   v
integrations/navatel/events.py        -> provider payload  -> CallEvent
   v
integrations/navatel/crm_sink.py      -> upsert CRM Call Log (idempotent by call id)
   |                                     + Dynamic Link, same as CRM's native providers
   +--> integrations/navatel/notify.py        -> resolve the party, user-targeted notice
   +--> integrations/navatel/recording.py     -> Navatel reference -> private File

Outbound reads (per operator action, never automatic):
  integrations/navatel/api.py           -> CDR, missed calls, click-to-dial, recording
  integrations/navatel/phonebook.py     -> one resolver for every number
  integrations/navatel/reconcile.py     -> scheduled CDR reconciliation (opt-in)

The phone in the browser:
  public/js/vendor/jssip-3.13.8.min.js  -> the SIP stack (vendored)
  public/js/navatel_softphone.js        -> the ONE JsSIP user agent per document
  public/js/navatel_call_actions.js     -> the ONE call action + the IP-phone notice
  public/js/navatel_dialer.js           -> the dial pad (a view over the two above)
  integrations/navatel/webrtc_softphone.py -> who may register, and the one credential

Access and presentation:
  integrations/navatel/permissions.py   -> permission_query_conditions + has_permission
  integrations/navatel/crm_timeline.py  -> the same rule in front of CRM's timeline
  integrations/navatel/renderers.py     -> attach the phone to the CRM shell (no core edit)
  integrations/navatel/audit.py         -> read-only classification of stored calls
```

Design rules that the code keeps:

* **One call, one record.** `crm_sink.upsert_call_log` is keyed on the provider call id,
  so `ringing` -> `answer` -> `hangup` and a duplicated delivery all advance the *same*
  CRM Call Log.
* **One link mechanism.** A matched Lead / Contact / Deal is attached through the
  `Dynamic Link` child table only — the same mechanism CRM uses for its own telephony
  integrations. `reference_doctype` / `reference_docname` stay empty, because CRM's
  timeline reads both sources without de-duplicating.
* **One phone per browser document.** Exactly one JsSIP user agent exists per document,
  and exactly one tab per account registers it. Nothing else in the app creates a UA.
* **One number resolver.** `phonebook.resolve` is the only place a number becomes a party
  and a display string; the popup, the dialer, the Call Log and the audit all read it.
* **Never invent data.** A field is written only when the provider actually sent a value.
  An incomplete event produces no Call Log instead of a fabricated one, and an unreadable
  provider answer is reported with an explicit wording, never an empty status.
* **No secrets in code.** Every credential lives in a `Password` field of
  `Navatel Settings` or `Navatel User Mapping`.

---

## Installation

Install the app only on the site that should use Navatel.

```bash
cd frappe-bench
bench get-app smartprocess_navatel <repository-url>
bench --site <site> install-app smartprocess_navatel
bench --site <site> migrate
bench --site <site> clear-cache
```

Then open **Navatel Settings** (`تنظیمات نواتل`) as System Manager.

`after_migrate` runs two idempotent synchronisers:

* `integrations.navatel.form_scripts.sync_form_scripts` keeps the CRM Form Scripts and
  List Scripts (call action, call-back) aligned with the app.
* `navatel_navigation.sync_navatel_sidebars` keeps the desk navigation of the module
  identical to the workspace navigation, so the menu does not change while the user moves
  inside the module.

The app ships no fixture and no seed data. Every switch is off until an operator turns it
on, except `dial_actions_enabled` and `party_resolver_enabled`, which default to on
because they only read data the user may already read.

---

## Navatel Settings

`Navatel Settings` is a single document with nine content tabs plus the advanced
troubleshooting tab.

| Tab | What it holds |
| --- | --- |
| عمومی و وضعیت | master switch, default country code, phone normalisation, company DID, and the live status of every service |
| REST API | API base URL, token, tenant, default offset, admin number, dial format, timeout, endpoint templates |
| تماس ورودی و Webhook | webhook switch, authentication mode, webhook key, CRM base URL, public webhook URL, incoming-call notification, the two display scopes, the record call button |
| SIP / PBX | shared SIP service values (domain, host, port, transport, register expiry, outbound proxy, NAT) |
| ضبط مکالمه | recording switch, base URL, storage mode, retention days |
| CDR / تطبیق | opt-in periodic CDR reconciliation and look-back window |
| WebRTC | browser-phone infrastructure (switch, WSS URL, port, codec, ICE/STUN, TURN, SRTP, DTMF) |
| پیشرفته و عیب‌یابی | operator/from fallback, last-test result and timestamp |
| دفترچه تلفن | central resolver switch, external and internal display shapes, match limit, call-back switch, extra phone-field allowlist |

### Display scopes: two Checkboxes, one stored value

The **نمایش و اعلان تماس (Display and call notice)** section asks two questions —
*where may the incoming-call popup appear?* and *where may the floating dialer appear?* —
and shows each as two independent Checkboxes:

* نمایش در CRM
* نمایش در ERPNext

The **stored value stays a single code** per question, so the API, the previous data and
every open tab keep reading the same field. The form only projects the code onto two
Checkboxes and folds them back on save:

| نمایش در CRM | نمایش در ERPNext | Stored code |
| --- | --- | --- |
| ✔ | ✔ | `navatel_both` |
| ✔ | — | `navatel_crm` |
| — | ✔ | `navatel_erpnext` |
| — | — | `navatel_off` |

`call_popup_scope` and `dialer_scope` remain `Select` fields in the DocType and in the
database; only the form view changed. A legacy spelling and an empty value are read the
same way the server reads them, so an old row opens with the pair that means what it
already meant. Turning the dialer off never disables the call button on a record
(`dial_actions_enabled`), and turning a display scope off never disables the webhook, the
Call Log or the SIP/WebRTC receive path.

After a save, CRM and Desk apply the new scope without a reload: the save publishes
`navatel_settings_changed` with an empty payload, and each shell re-reads its own scope
with its own permissions.

### Status vocabulary

| Value | Meaning |
| --- | --- |
| `متصل` | a real response was received, or a valid webhook was accepted |
| `آماده تست` | every required field is filled, but nothing has answered yet |
| `تنظیم نشده` | the feature is on but required fields are empty |
| `غیرفعال` | the feature or the master switch is off — **this is not an error** |
| `خطا` | the provider answered with an error, or could not be reached |

Only a real response or an accepted webhook sets `متصل`. A configured but untested
service never claims to be connected.

### Inline service checks

Every service in عمومی و وضعیت has its own button next to its status:

| Service | Button | What it does |
| --- | --- | --- |
| REST API | تست | `GET /` on the base URL, unauthenticated reachability |
| احراز هویت | تست | one authenticated CDR read |
| CDR | تست | one CDR read and JSON shape check |
| تماس‌های بی‌پاسخ | تست | one missed-call read |
| وب‌هوک | تست | readiness only — a real webhook is what sets `متصل` |
| تنظیمات SIP | بررسی | configuration readiness only |
| تنظیمات WebRTC | بررسی | configuration readiness only |
| ضبط مکالمه | بررسی | configuration readiness only |

No check registers a SIP device, opens a WebRTC socket, or places a call.

`/navatel_status` renders the same picture read-only, and only for a **System Manager**.

---

## Navatel User Mapping

`Navatel User Mapping` maps one Frappe user to one or more Navatel extensions.

* `extension` — the internal Navatel extension.
* `sip_username` — the SIP register name for that employee.
* `sip_password` — that employee's own SIP password (`Password` field).
* `device_mode` — `تلفن IP` or `کامپیوتر / WebRTC`. See
  [Browser phone](#browser-phone-webrtc).
* `default_outgoing` — marks the extension used when the user starts an outgoing call.
* `shared_extension` — marks a hunt-group / shared extension. A shared extension is never
  treated as the direct owner of an inbound call, because several users would otherwise
  claim it.
* `sip_*_override` — optional per-user SIP service overrides.

Per-employee SIP credentials live here, **not** on `Navatel Settings`. The global
`sip_username` / `sip_password` fields are deprecated and hidden. The shared `sip_domain` /
`sip_server_host` / `sip_port` / transport values remain company-wide.

Employees can read and update their own row through the self-service page
(`/navatel_my_phone`). A stored password is reported as “set / not set” and is never
returned to the browser.

---

## Browser phone (WebRTC)

A Frappe user works in either the **Desk** shell or the **Frappe CRM** shell. Both are
single-page applications, so each shell loads exactly one controller that owns the single
JsSIP user agent for that browser document:

| Shell | How the phone is attached |
| --- | --- |
| Frappe Desk | `app_include_js` (the vendor bundle, then the phone, the call actions and the dialer) |
| Frappe CRM | the `page_renderer` hook in `renderers.py`, because CRM's shell is a plain HTML file that `app_include_js` and `web_include_js` never reach |
| `/navatel_softphone` | the page includes the same files itself — it is a view of the one controller, never a second phone |

### Who may register

The only identity the server ever resolves is the **signed-in user's own mapping**,
through `sip.effective_sip_config`. There is no `Administrator` fallback and no shared
`sip_username` fallback, so one employee can never register another's account. The
decision is an ordered list of reasons, and the browser is told which one applies instead
of a bare “no”: `settings_disabled`, `webrtc_disabled`, `config_incomplete`, `no_mapping`,
`sip_disabled`, `device_ip_phone`, `sip_username_missing`, `sip_password_missing`, then
`ok`.

### The credential

SIP over WebSocket must perform a digest challenge, so the browser has to hold the SIP
password for the life of a registration. This is a property of the protocol, not a design
choice, and the app limits it as far as the technology allows:

* the password leaves the server **once**, over `POST` with the session and the CSRF
  check, in the response of `get_my_softphone_credentials`, and only when every gate
  is open;
* it is never logged, never audited, never written into an error, and never part of a
  generic response — every other answer reports it as a boolean;
* it lives in the page's closure and inside the JsSIP session only — never `localStorage`,
  `sessionStorage`, a cookie, the DOM, the console or a log;
* JsSIP debug logging stays off, because it prints full SIP messages with the
  `Authorization` header to the console.

**Security fact, not a bug:** while a browser softphone is registered, that plaintext SIP
password exists in the memory of that browser tab. The only way to avoid it is to not run
a browser softphone.

### One phone across tabs

Two tabs of the same account must not both register the same SIP identity. The controller
asks the browser for an exclusive **Web Lock**:

* the tab granted the lock is the **primary** and registers;
* every other tab is a **follower**: it registers nothing, mirrors the call state over a
  `BroadcastChannel`, and forwards Answer / Reject / Hangup to the primary;
* when the primary tab closes, the next tab in line is granted the lock and takes over.

A browser without Web Locks falls back to a channel claim (`electRole()`).

### Live mode changes

A tab holds its registration for a whole session, so it must learn when its own mode stops
being `کامپیوتر / WebRTC`. A save of `Navatel User Mapping` or `Navatel Settings` publishes
`navatel_softphone_state` with an **empty** payload — a wake-up call, not data. Every tab
re-reads its own state with its own permissions, and drops the registration itself instead
of holding the extension until `sip_register_expires`. A short poll (`STATE_CHECK_SECONDS`)
is the safety net for a push that never arrived.

### Answering and the IP phone

In `تلفن IP` mode the browser must **not** register: the desk phone rings, and the call is
answered and ended there. The app draws an informational popup only. No Answer / Reject
control is ever shown for an IP-phone call, so the operator never sees a button that does
nothing.

The `/navatel_softphone` page renders state only. Opening it never contacts Navatel and
never registers an account; the browser asks for the credential only after the user
presses the register button.

---

## Floating dialer

`public/js/navatel_dialer.js` is the dial pad, in Frappe CRM and in Desk. It is a **view**:
it owns no SIP session, no REST call and no permission decision.

* A call goes to `window.NavatelCall.dial(...)`, the one «تماس» action, which asks the
  server and gets back either “the browser dials” or “Navatel Click-to-Dial”, decided from
  the signed-in user's own mapping.
* Search results and the name under a number being typed come from the app's phonebook
  endpoints, so the dialer names a caller exactly the way the incoming-call popup and the
  Call Log name them.
* The call state is read from the single browser phone and from the informational IP-phone
  channel.

Placement and direction: the launcher sits at the physical **left** edge and the panel
opens just above it. This app runs RTL, where a logical “inline-start” is the right edge,
so the placement is written with physical properties. A left-docked column — Desk's own
sidebar — is measured and stepped over instead of being covered. Inside the panel the
Persian titles are RTL while the keypad grid and the number field are LTR, which keeps the
keys in reading order (1 2 3 / 4 5 6 / 7 8 9 / * 0 #) in any layout.

Keyboard: `0-9 * #` type, Backspace erases, Enter calls, `-` hangs up, Escape closes. The
same actions are buttons, so the panel is fully usable without a keyboard. The panel is a
singleton — a second copy of the file never builds a second dialer — and **closing it is
never a hang-up**: the browser phone keeps its own popup with its own hangup.

The dialer is shown in the shells allowed by `dialer_scope`.

---

## Call actions (click-to-dial and call-back)

`public/js/navatel_call_actions.js` publishes exactly two globals:

* `window.NavatelCall` — the one «تماس» action every call button in the app uses;
* `window.NavatelPhoneNotice` — the informational popup for an incoming IP-phone call.

The action never decides the transport itself. It calls the server, which reads the
signed-in user's own device mode and answers either “dial from the browser” or
“Click-to-Dial over the Navatel REST API”. One decision, one place, no surface
re-implementing provider logic.

### The «تماس» button on records

Loaded through `doctype_js` for **Contact**, **Customer**, **Supplier**, **Lead** and
**CRM Call Log**, so no core form is edited and no Custom Script document is created. The
button hands the record to the server, which returns that party's own numbers; a party with
several numbers is asked which one first. The button itself never picks a number.

### The «تماس مجدد» action on the Call Log list

Loaded through `doctype_list_js`. Desk renders list rows itself and exposes no per-row
action slot, so the action is a selection action: select one call, then «تماس مجدد». The
number is never read in the browser — the action sends the Call Log's own name and the
server resolves the **outside** party of that call. A row whose only legs are internal is
refused with a reason instead of a guess, so a call-back can never be aimed at our own
extension. The switch is `call_log_callback_enabled`.

### Click-to-Dial rules

* A user with no mapping, or with no `default_outgoing` mapping, gets a clear message — the
  request is refused instead of silently falling back to another identity.
* `operator_from` is a Settings field only. Click-to-Dial never uses it.
* A duplicate-dial guard stops the same user from dialling the same destination twice in a
  short window.
* Every attempt is written to **Navatel API Log** with method, path, status, duration and a
  redacted request summary.

---

## Phonebook

`integrations/navatel/phonebook.py` is one deterministic resolver for every phone number.
Before it, a number was looked up in one place only — CRM's own
`get_contact_lead_or_deal_from_number` — so a number on a Customer's primary Contact, on an
Address, on an ERPNext Lead or in a custom field was simply “unknown”, and an internal
extension was never looked up at all.

`resolve` answers one question for one number: *is this one of our own identities, or which
external party is it, and how should it be shown?* It never guesses:

* internal identities come from `Navatel User Mapping` only (extension or SIP username),
  never from a numeric shape;
* external parties come from a fixed source list plus the fields a System Manager added in
  «فیلدهای تلفن اضافی» (the `Navatel Phone Field` DocType);
* a number that matches more than one **unrelated** record is reported as ambiguous
  («چند مخاطب») with no reference, instead of picking one;
* every candidate is filtered through `frappe.has_permission` before it is shown, so a popup
  or a Call Log can never disclose a document the operator may not read.

One number costs a bounded set of queries — one per configured source field — and the
answer is remembered for the rest of the request only, so a cached answer can never be
shown under permissions it was not checked with.

The **دفترچه تلفن** tab controls it: `party_resolver_enabled`, the external display shape
(`فقط نام` / `فقط شماره` / `نام + شماره`), the internal display shape (`نام کاربر` /
`نام نمایشی تماس` / `داخلی / SIP Username` / `نام + داخلی`), `phone_match_limit` and the
phone-field allowlist. When the resolver is off, the app falls back to CRM's own lookup.

### Read-only Call Log audit

`integrations/navatel/audit.py` classifies every stored row as `DEFINITE_INTERNAL_LEG`
(two different identities of ours hold both sides), `DEFINITE_EXTERNAL_CALL` (one side is
ours, the other is not) or `AMBIGUOUS` (the row contradicts itself). It issues reads and
returns dicts — it never writes, updates, deletes, flags or backfills anything. The cleanup
decision is the operator's, and is taken later and separately.

---

## REST token vs. Webhook ApiKey

These are two different credentials and must not be confused.

| Direction | Credential | Where |
| --- | --- | --- |
| App -> Navatel (CDR, click-to-dial, recording) | **API Token** | `Navatel Settings.api_token`, sent as the `Authorization` header |
| Navatel -> App (Call / Answer / EndCall) | **Webhook ApiKey** | `Navatel Settings.webhook_api_key`, compared against the `ApiKey` header (or `Authorization: Bearer` when Authorization mode is selected) |

Both are `Password` fields, are read at request time, and are never written to a log, an
error message or a status payload.

---

## Webhook endpoints

Navatel appends fixed paths to the CRM base URL. Frappe reserves `/api/method/*`, so the
app serves the provider paths through a `before_request` hook — no core file is edited.

| Method | Path | Meaning |
| --- | --- | --- |
| POST | `/api/navatel/Voip/Call/` | call started / ringing |
| POST | `/api/navatel/Voip/Answer/` | call answered |
| POST | `/api/navatel/Voip/EndCall/` | call ended |

Every request must carry the matching webhook key, compared with a timing-safe comparison.
A request that is missing the key, or carries a wrong key, is rejected before any record is
created. Requests are only served on those exact paths.

Each accepted payload is archived once in **Navatel Webhook Event** with the raw body, the
headers that matter for support, and the resulting CRM Call Log. Duplicate deliveries are
detected by idempotency key and do not create a second Call Log.

---

## Call / Answer / EndCall lifecycle

```
ringing  -> CRM Call Log created, status "Ringing", notification sent
answer   -> same CRM Call Log advanced, duration filled when reported
hangup   -> same CRM Call Log advanced, end time set, status terminal
```

`next_status` never downgrades a finished call, so an out-of-order or replayed event cannot
reopen a completed call.

For an **outgoing** call the customer is the destination. A two-leg click-to-dial also
produces a short internal PBX leg (for example `210` or `308`) toward the operator; that
leg is recognised and deliberately **not** written, so the CRM timeline never shows a
customer-facing “call to 210”.

---

## CRM Call Log

`CRM Call Log` is the single source of truth for call history. The app does not create a
second call-log DocType.

`smartprocess_navatel.overrides.NavatelCRMCallLog` is registered through
`override_doctype_class` and only changes the **default list columns** so the list is
readable instead of showing two empty User links. CRM's own controller is subclassed, not
patched.

Columns that the app fills:

| Column | Source |
| --- | --- |
| نوع / جهت | webhook direction |
| وضعیت | mapped Navatel state |
| از شماره / به شماره | provider numbers, canonical (E.164 for the bare `98...` shape) |
| مدت | provider duration |
| تماس‌گیرنده | Frappe user resolved from the extension |
| زمان شروع / پایان | provider timestamps, otherwise the moment the event arrived |

Displayed phone numbers are shown in the Iranian national shape (`09...`) in the CRM UI and
in notifications, while the stored value stays canonical. See
[Phone number handling](#phone-number-handling).

### The party fields

The `add_call_log_party_fields` patch adds the canonical party fields (`caller`, `receiver`
and the resolved party reference) that the routing, the permission rule and the call-back
action read. A `CRM Call Log` created before the patch keeps its old rows; nothing is
backfilled or deleted to make the new rule work.

---

## Who may read a Call Log

Frappe CRM ships `CRM Call Log` with a plain role permission: every **Sales User** may read
every call. On a shared queue that means a salesperson can open the CRM, remove the list
filter, or call the API directly and read the calls of a colleague — the number, the
customer, the recording. A client-side filter cannot fix that, because the row is already in
the response by the time the browser filters it.

So the rule is enforced where Frappe enforces every other permission, through the two hooks
Frappe provides for a scripted DocType permission:

| Hook | What it covers |
| --- | --- |
| `permission_query_conditions` | narrows every `frappe.get_list` / report-view query — the CRM list API, the Desk list, the report view and CSV export |
| `has_permission` | refuses one document — `frappe.has_permission(...)`, `frappe.client.get` and CRM's own `get_call_log` |

The rule:

* **System Manager** and **Sales Manager** see every call. Management access that already
  exists is never taken away.
* Everyone else sees a call only when they are one of its people: the routed `receiver` of
  an incoming call, the `caller` of an outgoing one, or the `owner`.
* A call whose people are all empty — an unmapped extension, or a row created before the
  routing existed — is therefore not shown to a normal user. It is not hidden from
  management, and no row is backfilled or deleted.

`Administrator` is never reached: Frappe answers `True` for that user before any hook runs.

`integrations/navatel/crm_timeline.py` closes the remaining gap. CRM's timeline builds a
Lead's or a Deal's call list with `frappe.db.get_all` and `frappe.qb`, which deliberately
bypass `permission_query_conditions`. The module puts the same rule in front of
`crm.api.activities.get_activities` through `override_whitelisted_methods`, and hands back
every other activity (notes, tasks, attachments) exactly as CRM produced it.

No CRM file is edited, no DocPerm is rewritten and no core permission is monkey patched.
Removing the two `hooks.py` entries and the `override_whitelisted_methods` entry restores
CRM's exact behaviour.

---

## Notifications

```
incoming webhook -> resolve destination extension -> one Frappe user
                 -> one CRM Notification targeted at that user
```

* The notification is a native **CRM Notification**, so CRM's own panel reacts to it on
  every page. No global popup, no broadcast and no `Administrator` fallback is used.
* A matched caller links the notification to the Lead / Contact / Deal. An unmatched caller
  links it to the CRM Call Log and is labelled `شماره ناشناس`.
* An extension mapped to more than one enabled user is ambiguous: the call is still stored,
  but no notification is sent and the reason is written to the error log.
* `notify_incoming_calls` switches the whole behaviour off without losing the Call Log.
* The realtime message is published to the resolved `user` only, with `after_commit=True`.

The browser phone draws its own incoming-call popup for a `کامپیوتر / WebRTC` user, and the
IP-phone notice is drawn for a `تلفن IP` user. `call_popup_scope` decides in which shell the
popup may appear. See [Display scopes](#display-scopes-two-checkboxes-one-stored-value).

---

## CDR reconciliation

`reconcile_recent_calls` runs on the `*/15` cron but is a **no-op unless** «تطبیق دوره‌ای
CDR» is enabled. Leave it off until a System Manager turns it on.

Verified Navatel CDR keys: the list is `cdrs`, the join key is `x_cid` (same value as
webhook `linkedId`), direction is `call_type` (`enterprise_did` incoming,
`enterprise_out` outgoing), and start time is `setup_time`. The CDR `id` is a 24-character
row id. It is not the webhook `callID`.

When enabled the job:

1. reads the `cdrs` list,
2. joins each row through `x_cid` to `Navatel Webhook Event.linked_id`,
3. updates duration, hang-up time and a missing recording on that existing `CRM Call Log`,
4. skips every CDR row that has no matching webhook event.

The job never creates a `CRM Call Log` from CDR alone. A missed webhook stays missed. A
later webhook that used a different `callID` would otherwise create a second row.

`run_reconciliation_now` is POST-only and runs the same job for a System Manager.

---

## Missed calls

Missed / no-answer calls use their own documented path
(`/api/v1/cdr/canceled/noanswer/cumulative/{offset}`) and their own status field on
`Navatel Settings`. They are **not** inferred from CDR, so the two features can be diagnosed
separately.

The check reports exactly what the provider said. During verification the provider answered
`404` for this path, and the settings page shows that failure as `خطا` with the HTTP code —
it never reports `متصل` for a service that did not answer. If the provider later enables the
path, no code change is needed.

---

## Recordings

When recording is enabled:

1. the CDR or webhook provides the Navatel recording reference;
2. the app validates the reference (no `..`, no absolute path, no scheme, no backslash)
   **and** checks it against the trusted prefixes configured for the tenant;
3. the file is fetched server-side with the API token — the token never reaches the browser;
4. the bytes are stored as a **Frappe private File**;
5. the File is attached to the same CRM Call Log.

The provider path is never returned to the browser. Permission to read the File follows
normal Frappe file permissions.

An end-to-end download of a real recording has not been confirmed yet; the backend and the
guard rails are in place and the readiness check never triggers a download.

---

## Phone number handling

Two shapes are deliberately separated.

| Purpose | Shape | Example |
| --- | --- | --- |
| canonical: storage, matching, API, SIP | E.164 | `+989121234567` |
| user-facing: CRM list, call card, notification, dialer | Iranian national | `09121234567` |

* `normalization.normalize_phone` produces the canonical shape and is used for matching.
* `normalization.format_for_display` produces the national shape and is used only for
  presentation. The dialer sends the shape configured by `dial_number_format`.
* A foreign number (`+1415...`), an extension (`210`), and a malformed value are returned
  unchanged by `format_for_display`, so nothing is corrupted.
* Matching tries the canonical shape and the value as entered, and the CRM person is
  resolved through the app's own `phonebook` resolver, which still calls CRM's
  `get_contact_lead_or_deal_from_number`.

When several CRM records match, the app does not guess: the number is reported as ambiguous
(«چند مخاطب»).

---

## Security notes

* All credentials are `Password` fields. No token, password or key is stored in the
  repository.
* `Navatel Settings` is readable and writable by **System Manager** only (`permissions` in
  the DocType). `/navatel_status` is `only_for("System Manager")`.
* The webhook key is compared with a timing-safe comparison, on the three exact paths only.
* API responses are scrubbed: a credential that appears in a provider error body is removed
  before it reaches a log, an error or the UI.
* The browser softphone resolves the signed-in user's own mapping only; there is no shared
  identity and no fallback. The SIP password is delivered once, over POST with the CSRF
  check, and never reaches a log or browser storage.
* `CRM Call Log` reads are narrowed by `permission_query_conditions` and `has_permission`,
  and the same rule is applied to CRM's timeline.
* The phonebook filters every candidate through `frappe.has_permission`, so a popup cannot
  disclose a document the operator may not read.
* Recording references are validated against a trusted-prefix allow-list; the download is
  server-side, so SSRF and path traversal are both rejected.
* Endpoint templates must be relative paths starting with `/`. Absolute URLs, whitespace,
  `\` and `..` are rejected in the UI.
* Every server value the browser renders is written with `textContent`, never as HTML, so a
  caller number cannot inject markup.
* No test in the suite opens a network connection, registers a SIP device or places a call.

---

## Testing

The suite refuses to run on a production site. `before_tests` calls
`smartprocess_navatel.tests.guard.assert_test_environment`, and every test helper calls the
same guard before writing anything. Two conditions must hold and the site *name* is never
trusted alone:

1. the site is not a known production site (`SmartProcessERP`, or a site that sets
   `navatel_production_sites`), and
2. `allow_tests` is enabled in that site's configuration.

```bash
# Python (isolated test site)
bench --site <test-site> set-config allow_tests true
bench --site <test-site> run-tests --app smartprocess_navatel

# JavaScript (Node.js, no Frappe needed; runs the real files unmodified)
node smartprocess_navatel/tests/js/notice_lifecycle.mjs
node smartprocess_navatel/tests/js/scope_checkboxes.mjs
```

The two JavaScript harnesses execute the real form file
(`navatel_settings.js`) and the real controller file against a small fake Desk / Frappe
environment, so a regression in the Checkbox mapping or in the realtime listener fails the
harness rather than a browser test that nobody runs.

---

## Troubleshooting

| Symptom | Check |
| --- | --- |
| webhook returns 401/403 | `webhook_enabled`, the key value, and `webhook_auth_mode` |
| webhook returns 404 | the CRM base URL, and that the three provider paths are reachable |
| no webhook in nginx after a real call | the URL in the Navatel panel, not only the URL stored in ERPNext. Confirm `POST /api/navatel/Voip/...` with `Go-http-client`. A working `GET /api/method/ping` does not prove the webhook. |
| no notification, call log exists | the destination extension must map to exactly one enabled user |
| no CRM Call Log | the event must contain a call id, a direction and both numbers |
| call appears as “unknown caller” | the number shape; check `phone_normalization_enabled` and the default country code, and whether `party_resolver_enabled` is on |
| a colleague's calls are not visible | working as designed — see [Who may read a Call Log](#who-may-read-a-call-log) |
| the browser does not register | `device_mode` must be `کامپیوتر / WebRTC`; then `webrtc_enabled`, `websocket_url` and the user's own SIP password |
| two tabs both try to ring | only the primary tab registers; a follower mirrors the primary. If both register, the browser lacks Web Locks and the channel claim failed |
| the popup does not appear in one shell | `call_popup_scope` / `dialer_scope` — see [Display scopes](#display-scopes-two-checkboxes-one-stored-value) |
| `تماس‌های بی‌پاسخ` shows `خطا` | press تست and read the reported HTTP status — this is a provider answer, not a local failure |
| click-to-dial refused | the user has no enabled mapping, or no `default_outgoing` mapping |
| CDR reconciliation does nothing | «تطبیق دوره‌ای CDR» is off by default |

**Navatel API Log** records every outbound call the app makes.
**Navatel Webhook Event** records every accepted inbound payload with its raw body.
**Navatel User Mapping** shows which extension belongs to which user.
The page `/navatel_status` shows the effective configuration and per-service state.

---

## Upgrade and migrate

```bash
bench --site <site> migrate
bench --site <site> clear-cache
```

`migrate` runs the app's patches, re-syncs the CRM Form / List Scripts and re-syncs the desk
navigation. The navigation sync only rewrites a sidebar when its items actually differ, so a
second run is a no-op.

Upgrading `1.0.0` -> `1.1.0` is data-compatible: the DocTypes and the four scope codes are
unchanged. Two patches run — `add_call_log_party_fields` and `call_display_scopes` — and both
are idempotent. No credential, call log or recording is deleted or rewritten by the upgrade.

`1.1.0` adds the vendored JsSIP bundle under `public/js/vendor/`; run
`bench build --app smartprocess_navatel` (or `bench --site <site> clear-cache`) after
upgrading so the new asset is served.

---

## Uninstall

```bash
bench --site <site> uninstall-app smartprocess_navatel
```

Uninstall removes this app's DocTypes. It does **not** delete CRM Call Log records, Contacts,
Leads or Deals, so no business history is lost.

---

## Capability matrix

| Capability | Status | Endpoint | Implementation |
| --- | --- | --- | --- |
| Click-to-Dial | IMPLEMENTED | `/ipbx/api/v1/click2dial/dial` | `api.py: click_to_dial` |
| In-browser dial and answer (softphone) | IMPLEMENTED | configured WSS endpoint | `webrtc_softphone.py`, `navatel_softphone.js` |
| Floating dialer | IMPLEMENTED | — | `navatel_dialer.js` |
| Call-back from a Call Log row | IMPLEMENTED | — | `navatel_call_log_list.js`, `api.py: call_party` |
| Call events (Call/Answer/EndCall) | IMPLEMENTED | app routes under `/api/navatel/Voip/` | `router.py`, `webhook.py` |
| Call history (CDR) | IMPLEMENTED | `/cdr/api/v2/cdr/cdrLogs/{tenant}/{offset}` | `api.py: read_cdr` |
| Full CDR detail | IMPLEMENTED | `/cdr/api/v2/cdr/cdrFullLogs/{tenant}/{offset}` | `api.py: read_cdr(full=True)` |
| Periodic CDR reconciliation | IMPLEMENTED (opt-in) | CDR endpoints | `reconcile.py` |
| Missed / no-answer calls | PARTIAL — implemented, provider answered `404` during verification | `/api/v1/cdr/canceled/noanswer/cumulative/{offset}` | `api.py: read_missed` |
| Recording download | IMPLEMENTED (backend); live end-to-end download not yet verified | `/ipbx/api/v1/download/{path}` | `api.py: download_recording`, `recording.py` |
| Inbound call notification | IMPLEMENTED | — | `notify.py` |
| Central number resolution / phonebook | IMPLEMENTED | — | `phonebook.py` |
| Per-user SIP identity / password | IMPLEMENTED | — | `mapping.py`, `selfservice.py`, `sip.py` |
| Per-user device mode (IP phone / browser) | IMPLEMENTED | — | `mapping.py`, `webrtc_softphone.py` |
| CRM Call Log + timeline link | IMPLEMENTED | — | `crm_sink.py`, `overrides.py` |
| Scoped Call Log access | IMPLEMENTED | — | `permissions.py`, `crm_timeline.py` |
| Read-only Call Log audit | IMPLEMENTED | — | `audit.py` |
| Voicemail | NOT IMPLEMENTED — no endpoint in the material available here | — | — |
| Operator statistics / advanced reports | NOT IMPLEMENTED — no endpoint in the material available here | — | — |
| Contact / phonebook synchronisation (push to the PBX) | BLOCKED BY MISSING NAVATEL CONTACT API | — | — |

### Note on voicemail and operator statistics

The repository contains **no copy of the Navatel API guide**: the only endpoint evidence
available to this project is the templates the app ships and the paths verified live. For
voicemail, operator statistics and advanced reports there is no template and no verified
path, so they are reported as `NOT IMPLEMENTED` rather than assumed.

To move them forward, request from Navatel:

* the exact relative path of each endpoint,
* the HTTP method and required parameters,
* the pagination/offset semantics,
* the authentication header and whether the existing API token is sufficient,
* an example response body.

The same information is what is needed for the contact/phonebook **push** capability (the
in-app resolver reads Frappe data only; it does not write anything to the PBX). Until the
API exists, the app does not invent endpoints and does not send contact data anywhere.

---

## Roadmap

1. Live end-to-end verification of one real recording download.
2. Contact/phonebook **synchronisation** to the PBX, if and when a documented Navatel
   contact API exists. The intended shape is: disabled by default, explicit direction,
   dry-run preview before any bulk change, no silent deletion, central phone normalisation
   and an audit log.
3. Voicemail and operator statistics, once their endpoints are documented.
4. Optional browser Notification API as a secondary notice, after an explicit user gesture.

---

## License and third-party code

**License: not selected.** This repository is not licensed for redistribution. `hooks.py`
reports `app_license = "UNLICENSED"` and no `LICENSE` file is included. The decision and
its consequences are tracked in [docs/development.md](docs/development.md). Until it is
made, do not publish the repository, publish a package or image, or accept outside
contributions.

The vendored **JsSIP** bundle (`public/js/vendor/jssip-3.13.8.min.js`) is third-party
software under the MIT license, included so the browser softphone needs no build step. Its
version is part of the file name, and it is never loaded by a Frappe page that is not a
phone surface.
