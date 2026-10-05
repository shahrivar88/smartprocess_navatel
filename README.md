# smartprocess_navatel

Navatel (Navaphone) PBX integration for **Frappe CRM**.

The app turns Navatel call events into native CRM records: one provider call becomes
exactly one **CRM Call Log**, and the same record carries the CRM timeline activity,
the click-to-call action and the call recording.

The app does not modify Frappe, ERPNext or CRM core files. It does not install
`frappe/telephony`, and it does not impersonate Twilio or Exotel.

---

## Table of contents

1. [Compatibility](#compatibility)
2. [Architecture](#architecture)
3. [Installation](#installation)
4. [Navatel Settings](#navatel-settings)
5. [Navatel User Mapping](#navatel-user-mapping)
6. [REST token vs. Webhook ApiKey](#rest-token-vs-webhook-apikey)
7. [Webhook endpoints](#webhook-endpoints)
8. [Click-to-Dial](#click-to-dial)
9. [Call / Answer / EndCall lifecycle](#call--answer--endcall-lifecycle)
10. [CRM Call Log](#crm-call-log)
11. [Notifications](#notifications)
12. [CDR reconciliation](#cdr-reconciliation)
13. [Missed calls](#missed-calls)
14. [Recordings](#recordings)
15. [WebRTC (current limitation)](#webrtc-current-limitation)
16. [Phone number handling](#phone-number-handling)
17. [Security notes](#security-notes)
18. [Troubleshooting](#troubleshooting)
19. [Upgrade and migrate](#upgrade-and-migrate)
20. [Uninstall](#uninstall)
21. [Capability matrix](#capability-matrix)
22. [Roadmap](#roadmap)

---

## Compatibility

| Component | Version |
| --- | --- |
| Frappe Framework | v16 |
| ERPNext | v16 |
| Frappe CRM | 1.85.1 |
| Python | 3.14 |
| Required apps | `frappe`, `crm` |

`required_apps` is declared in `hooks.py`, so `bench install-app` refuses to run without
CRM.

---

## Architecture

```
Navatel PBX
   |  HTTPS webhook  (Call / Answer / EndCall)
   v
integrations/navatel/router.py      -> serves the exact provider path, no core edit
   v
integrations/navatel/webhook.py     -> auth, dedupe, raw event archive
   v
integrations/navatel/events.py      -> provider payload  -> CallEvent
   v
integrations/navatel/crm_sink.py    -> upsert CRM Call Log (idempotent by call id)
   |                                  + Dynamic Link, same as CRM's native providers
   +--> integrations/navatel/notify.py   -> user-targeted CRM Notification
   +--> integrations/navatel/recording.py -> Navatel reference -> private File

Outbound reads (per operator action, never automatic):
  integrations/navatel/api.py -> CDR, missed calls, click-to-dial, recording download
  integrations/navatel/reconcile.py -> scheduled CDR reconciliation (opt-in)
```

Design rules that the code keeps:

* **One call, one record.** `crm_sink.upsert_call_log` is keyed on the provider call id,
  so `ringing` -> `answer` -> `hangup` and a duplicated delivery all advance the *same*
  CRM Call Log.
* **One link mechanism.** A matched Lead / Contact / Deal is attached through the
  `Dynamic Link` child table only — the same mechanism CRM uses for its own telephony
  integrations. `reference_doctype` / `reference_docname` stay empty, because CRM's
  timeline reads both sources without de-duplicating.
* **Never invent data.** A field is written only when the provider actually sent a
  value. An incomplete event produces no Call Log instead of a fabricated one.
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

* `integrations.navatel.form_scripts.sync_form_scripts` keeps the CRM form scripts
  (click-to-call button, incoming-call popup) aligned with the app.
* `navatel_navigation.sync_navatel_sidebars` keeps the desk navigation of the module
  identical to the workspace navigation, so the menu does not change while the user
  moves inside the module.

---

## Navatel Settings

`Navatel Settings` is a single document with eight tabs.

| Tab | What it holds |
| --- | --- |
| عمومی و وضعیت | master switch, default country code, phone normalisation, company DID, and the live status of every service |
| REST API | API base URL, token, tenant, default offset, admin number, dial format, timeout, endpoint templates |
| تماس ورودی و Webhook | webhook switch, authentication mode, webhook key, CRM base URL, public webhook URL, notification switch, last received webhook |
| SIP / PBX | shared SIP service values (domain, host, port, transport, register expiry, outbound proxy, NAT) |
| ضبط مکالمه | recording switch, base URL, storage mode, retention days |
| CDR / تطبیق | opt-in periodic CDR reconciliation and look-back window |
| WebRTC | browser-phone infrastructure (inactive, see [WebRTC](#webrtc-current-limitation)) |
| پیشرفته و عیب‌یابی | operator/from fallback, last-test result and timestamp, restore-defaults action |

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

---

## Navatel User Mapping

`Navatel User Mapping` maps one Frappe user to one or more Navatel extensions.

* `extension` — the internal Navatel extension.
* `sip_username` — the SIP register name for that employee.
* `sip_password` — that employee's own SIP password (`Password` field).
* `default_outgoing` — marks the extension used when the user starts an outgoing call.
* `shared_extension` — marks a hunt-group / shared extension. A shared extension is
  never treated as the direct owner of an inbound call, because several users would
  otherwise claim it.
* `sip_*_override` — optional per-user SIP service overrides.

Per-employee SIP credentials live here, **not** on `Navatel Settings`. The global
`sip_username` / `sip_password` fields are deprecated and hidden. The shared
`sip_domain` / `sip_server_host` / `sip_port` / transport values remain company-wide.

Employees can read and update their own row through the self-service page
(`/navatel_my_phone`). A stored password is reported as “set / not set” and is never
returned to the browser.

---

## REST token vs. Webhook ApiKey

These are two different credentials and must not be confused.

| Direction | Credential | Where |
| --- | --- | --- |
| App -> Navatel (CDR, click-to-dial, recording) | **API Token** | `Navatel Settings.api_token`, sent as the `Authorization` header |
| Navatel -> App (Call / Answer / EndCall) | **Webhook ApiKey** | `Navatel Settings.webhook_api_key`, compared against the `ApiKey` header (or `Authorization: Bearer` when Authorization mode is selected) |

Both are `Password` fields, are read at request time, and are never written to a log,
an error message or a status payload.

---

## Webhook endpoints

Navatel appends fixed paths to the CRM base URL. Frappe reserves `/api/method/*`, so the
app serves the provider paths through a `before_request` hook — no core file is edited.

| Method | Path | Meaning |
| --- | --- | --- |
| POST | `/api/navatel/Voip/Call/` | call started / ringing |
| POST | `/api/navatel/Voip/Answer/` | call answered |
| POST | `/api/navatel/Voip/EndCall/` | call ended |

Every request must carry the matching webhook key. A request that is missing the key, or
carries a wrong key, is rejected before any record is created. Requests are only served
on those exact paths.

Each accepted payload is archived once in **Navatel Webhook Event** with the raw body,
the headers that matter for support, and the resulting CRM Call Log. Duplicate
deliveries are detected and do not create a second Call Log.

---

## Click-to-Dial

The CRM form script renders a click-to-call button for Lead / Contact / Deal.

1. The button resolves the customer's number from the document.
2. The current user is resolved to a Navatel extension through `Navatel User Mapping`.
3. A preview shows source, destination and the remaining balance of the daily guard.
4. With confirmation, the app calls the click-to-dial endpoint.

Rules:

* A user with no mapping, or with no `default_outgoing` mapping, gets a clear message —
  the request is refused instead of silently falling back to another identity.
* The global `operator_from` value is a **diagnostic fallback only**. A CRM
  click-to-dial never uses it.
* A duplicate-dial guard stops the same user from dialling the same destination twice in
  a short window (protects against double clicks).
* Every attempt is written to **Navatel API Log** with method, path, status, duration
  and a redacted request summary.

---

## Call / Answer / EndCall lifecycle

```
ringing  -> CRM Call Log created, status "Ringing", notification sent
answer   -> same CRM Call Log advanced, duration filled when reported
hangup   -> same CRM Call Log advanced, end time set, status terminal
```

`next_status` never downgrades a finished call, so an out-of-order or replayed event
cannot reopen a completed call.

For an **outgoing** call the customer is the destination. A two-leg click-to-dial also
produces a short internal PBX leg (for example `210` or `308`) toward the operator; that
leg is recognised and deliberately **not** written, so the CRM timeline never shows a
customer-facing “call to 210”.

---

## CRM Call Log

`CRM Call Log` is the single source of truth for call history. The app does not create a
second call-log DocType.

`smartprocess_navatel.overrides.NavatelCRMCallLog` is registered through
`override_doctype_class` and only changes the **default list columns** — direction,
status, from, to, duration and time — so the list is readable instead of showing two
empty User links. CRM's own controller is subclassed, not patched.

Columns that the app fills:

| Column | Source |
| --- | --- |
| نوع / جهت | webhook direction |
| وضعیت | mapped Navatel state |
| از شماره / به شماره | provider numbers, canonical (E.164 for the bare `98...` shape) |
| مدت | provider duration |
| تماس‌گیرنده / تماس‌گیرنده | Frappe user resolved from the extension |
| زمان شروع / پایان | provider timestamps, otherwise the moment the event arrived |

Displayed phone numbers are shown in the Iranian national shape (`09...`) in the CRM
UI and in notifications, while the stored value stays canonical. See
[Phone number handling](#phone-number-handling).

---

## Notifications

```
incoming webhook -> resolve destination extension -> one Frappe user
                 -> one CRM Notification targeted at that user
```

* The notification is a native **CRM Notification**, so CRM's own panel reacts to it on
  every page. No global popup, no broadcast and no `Administrator` fallback is used.
* A matched caller links the notification to the Lead / Contact / Deal. An unmatched
  caller links it to the CRM Call Log and is labelled `شماره ناشناس`.
* An extension mapped to more than one enabled user is ambiguous: the call is still
  stored, but no notification is sent and the reason is written to the error log.
* `notify_incoming_calls` switches the whole behaviour off without losing the Call Log.

---

## CDR reconciliation

`reconcile_recent_calls` runs on the `*/15` cron but is a **no-op unless**
«تطبیق دوره‌ای CDR» is enabled. When enabled it:

1. reads the CDR window,
2. fills only what the webhook missed,
3. never creates a duplicate CRM Call Log,
4. downloads a recording that is still missing, if recording is enabled.

`run_reconciliation_now` runs the same job on demand for a System Manager.

---

## Missed calls

Missed / no-answer calls use their own documented path
(`/api/v1/cdr/canceled/noanswer/cumulative/{offset}`) and their own status field on
`Navatel Settings`. They are **not** inferred from CDR, so the two features can be
diagnosed separately.

The check reports exactly what the provider said. During verification the provider
answered `404` for this path, and the settings page shows that failure as `خطا` with the
HTTP code — it never reports `متصل` for a service that did not answer.

If the provider later enables the path, no code change is needed.

---

## Recordings

When recording is enabled:

1. the CDR or webhook provides the Navatel recording reference,
2. the app validates the reference (no `..`, no absolute path, no scheme, no backslash)
   **and** checks it against the trusted prefixes configured for the tenant,
3. the file is fetched server-side with the API token — the token never reaches the
   browser,
4. the bytes are stored as a **Frappe private File**,
5. the File is attached to the same CRM Call Log.

The provider path is never returned to the browser. Permission to read the File follows
normal Frappe file permissions.

An end-to-end download of a real recording has not been confirmed yet; the backend and
the guard rails are in place and the readiness check never triggers a download.

---

## WebRTC (current limitation)

The webhook, the notification and the click-to-dial flows are complete. What is missing
is the **browser-phone** mode: the WSS endpoint Navatel exposes for a browser SIP
registration is not documented in the material available to this project.

The app therefore refuses to guess:

* `webrtc_enabled` stays off,
* no browser SIP socket is opened,
* the check reports readiness, never `متصل`.

When the WSS endpoint, the ICE/TURN values and the expected registration/fork behaviour
are provided, the browser phone can be enabled without changing the rest of the
integration.

---

## Phone number handling

Two shapes are deliberately separated.

| Purpose | Shape | Example |
| --- | --- | --- |
| canonical: storage, matching, API, SIP | E.164 | `+989121234567` |
| user-facing: CRM list, call card, notification | Iranian national | `09121234567` |

* `normalization.normalize_phone` produces the canonical shape and is used for matching.
* `normalization.format_for_display` produces the national shape and is used only for
  presentation.
* A foreign number (`+1415...`), an extension (`210`), and a malformed value are returned
  unchanged by `format_for_display`, so nothing is corrupted.
* Matching tries the canonical shape and the value as entered, and CRM's own
  `get_contact_lead_or_deal_from_number` is used to resolve the CRM person.

When several CRM records match, the app does not guess.

---

## Security notes

* All credentials are `Password` fields. No token, password or key is stored in the
  repository.
* API responses are scrubbed: a credential that appears in a provider error body is
  removed before it reaches a log or the UI.
* The webhook is authenticated on every request and served only on the three exact
  paths.
* Recording references are validated against a trusted-prefix allow-list; the download
  is server-side, so SSRF and path traversal are both rejected.
* Endpoint templates must be relative paths starting with `/`. Absolute URLs,
  whitespace, `\` and `..` are rejected in the UI.
* No test in the suite opens a network connection or places a call.

---

## Troubleshooting

| Symptom | Check |
| --- | --- |
| webhook returns 401/403 | `webhook_enabled`, the key value, and `webhook_auth_mode` |
| webhook returns 404 | the CRM base URL, and that the three provider paths are reachable |
| no notification, call log exists | the destination extension must map to exactly one enabled user |
| no CRM Call Log | the event must contain a call id, a direction and both numbers |
| call appears as “unknown caller” | the number shape; check `phone_normalization_enabled` and the default country code |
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

`migrate` runs the app's patches, re-syncs the CRM form scripts and re-syncs the desk
navigation. The navigation sync only rewrites a sidebar when its items actually differ,
so a second run is a no-op.

---

## Uninstall

```bash
bench --site <site> uninstall-app smartprocess_navatel
```

Uninstall removes this app's DocTypes. It does **not** delete CRM Call Log records,
Contacts, Leads or Deals, so no business history is lost.

---

## Capability matrix

| Capability | Status | Endpoint | Implementation |
| --- | --- | --- | --- |
| Click-to-Dial | IMPLEMENTED | `/ipbx/api/v1/click2dial/dial` | `api.py: click_to_dial` |
| Call events (Call/Answer/EndCall) | IMPLEMENTED | app routes under `/api/navatel/Voip/` | `router.py`, `webhook.py` |
| Call history (CDR) | IMPLEMENTED | `/cdr/api/v2/cdr/cdrLogs/{tenant}/{offset}` | `api.py: read_cdr` |
| Full CDR detail | IMPLEMENTED | `/cdr/api/v2/cdr/cdrFullLogs/{tenant}/{offset}` | `api.py: read_cdr(full=True)` |
| Periodic CDR reconciliation | IMPLEMENTED (opt-in) | CDR endpoints | `reconcile.py` |
| Missed / no-answer calls | PARTIAL — implemented, provider answered `404` during verification | `/api/v1/cdr/canceled/noanswer/cumulative/{offset}` | `api.py: read_missed` |
| Recording download | IMPLEMENTED (backend); live end-to-end download not yet verified | `/ipbx/api/v1/download/{path}` | `api.py: download_recording`, `recording.py` |
| Inbound call notification | IMPLEMENTED | — | `notify.py` |
| Per-user SIP identity / password | IMPLEMENTED | — | `mapping.py`, `selfservice.py`, `sip.py` |
| CRM Call Log + timeline link | IMPLEMENTED | — | `crm_sink.py`, `overrides.py` |
| Browser phone (WebRTC) | NOT IMPLEMENTED — no documented WSS endpoint | — | `webrtc.py` (readiness only) |
| Voicemail | NOT IMPLEMENTED — no endpoint in the material available here | — | — |
| Operator statistics / advanced reports | NOT IMPLEMENTED — no endpoint in the material available here | — | — |
| Contact / phonebook synchronisation | BLOCKED BY MISSING NAVATEL CONTACT API | — | — |

### Note on voicemail and operator statistics

The repository contains **no copy of the Navatel API guide**: the only endpoint evidence
available to this project is the five templates the app ships and the paths verified
live. For voicemail, operator statistics and advanced reports there is no template and
no verified path, so they are reported as `NOT IMPLEMENTED` rather than assumed.

To move them forward, request from Navatel:

* the exact relative path of each endpoint,
* the HTTP method and required parameters,
* the pagination/offset semantics,
* the authentication header and whether the existing API token is sufficient,
* an example response body.

The same information is what is needed for the contact/phonebook capability. Until it
exists, the app does not invent endpoints and does not send contact data anywhere.

---

## Roadmap

1. Browser phone mode per employee: `تلفن IP` / `کامپیوتر (WebRTC)` / `هر دو`.
   Blocked on the Navatel WSS documentation and on the documented behaviour of
   simultaneous registrations.
2. Contact/phonebook synchronisation, if and when a documented Navatel contact API
   exists. The intended shape is: disabled by default, explicit direction, dry-run
   preview before any bulk change, no silent deletion, central phone normalisation and
   an audit log.
3. Voicemail and operator statistics, once their endpoints are documented.
4. Live end-to-end verification of one real recording download.

---

## License

MIT. See `license.txt`.
