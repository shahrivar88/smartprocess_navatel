# Changelog

All notable changes to `smartprocess_navatel`.

## 1.1.5

### Fixed

- A browser-originated (WebRTC) outgoing call was stored as `Incoming` because Navatel
  labels the leg entering the PBX `callType: in`. The direction is now corrected only
  when the source belongs to a WebRTC-mapped user and the destination belongs to no
  mapped user; every other direction, including internal legs, keeps the provider value.
- Routing now resolves the employee on the correct side for an outgoing call (source)
  instead of the destination, so the Call Log has an owner and the correct party fields.

## 1.1.4

### Fixed

- **WebRTC outgoing calls.** The dialer now waits for the SIP registration before it
  sends an INVITE, disables the call button while the request is in flight, and reports
  `calling → ringing → connected` instead of showing an in-call card from the first
  moment. While the call is still ringing, the overlay offers only «قطع تماس»; mute and
  the duration appear once the call is confirmed. A second click cannot start a parallel
  call.

### Changed

- The open-source readiness sanitization is included in the runtime source: private
  handoff/checklist/review documents are no longer packaged, the metadata reports
  `UNLICENSED`, and no internal email or workspace path remains. No behaviour changes.

### Verified

- SIP REGISTER completes (`200 OK` after the digest challenge).
- An internal WebRTC INVITE reaches `180 Ringing`; the call is cancelled from the browser
  and the session is released.
- A call to an external number was attempted with explicit permission and returned
  `408 Request Timeout` from the provider; the browser path was not at fault. Bidirectional
  audio is therefore **not live verified**.

## Open-source readiness (included in 1.1.4)

### Added

- Public documentation set: installation, configuration, architecture, realtime, webhooks,
  WebRTC, compatibility, troubleshooting, development and deployment.
- `README.fa.md`, `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, issue and pull
  request templates, and a CI workflow that runs lint, JavaScript harnesses and browser
  layout tests.
- `tests/js/portability_guard.mjs`: fails on private hostnames, IPs, paths, accounts,
  private documents, key material, or missing public docs.

### Changed

- Private handoff, production-checklist and security-review documents were moved out of
  this repository; they are kept in the maintainers' private knowledge base.
- Documentation no longer contains a real site name, public domain, IP or host path.
- `app_license` is `UNLICENSED` and the MIT scaffold `license.txt` was removed. The license
  decision is still open; see `docs/development.md`.
- `pyproject.toml` no longer carries an internal email address.

### Fixed

- Ruff findings: import order, shadowed `field` names in the phonebook, iterable
  concatenation, unused variables, implicit optional and a mutable class attribute.
- `form_scripts._template` accepts only a base file name, so a caller cannot walk out of
  the module directory.

## 1.1.3

One visual language for both call surfaces. Behaviour, permissions and the realtime
contract are unchanged.

### Changed

- The IP-phone notice and the WebRTC call overlay now share one card: the same design
  tokens (Frappe `--surface-modal`, `--ink-*`, `--outline-*`, `--green-500`, `--red-500`),
  the same header/chip/caller/note/action structure, and the same 14px radius, 1px border,
  soft shadow and RTL layout. Both work in light and dark mode, including shells that only
  set `data-theme="dark"` without the tokens.
- Caller info is one block: a 36px handset badge, the name as the strongest line (clamped
  to two lines), the number in LTR with tabular figures, and a separate muted line for
  «به: …» / «تماس داخلی». Long names and international numbers no longer stretch the card.
- The notice no longer carries a footer «بستن» button or a technical sentence mixed into
  the recipient line. A 26px round «×» in the header closes it, and the note is one short
  line. An empty action row is removed instead of reserving dead height.
- The WebRTC overlay shows a small state chip («تلفن مرورگری» / «در حال گفت‌وگو» /
  «بی‌صدا» / «پایان یافت»), colours «پاسخ» green and «رد تماس» red, gives each button an
  icon and a 38px touch target, and keeps the duration in its own slot. «رد تماس» shows a
  disabled loading state while the rejection is in flight.
- Both cards sit 84px above the bottom edge, clear of the floating dialer launcher, and
  span the safe width on mobile.
- The close control is offered only where closing is safe: always for the informational
  IP notice, and for the WebRTC overlay only when the call is mirrored in this tab or has
  already ended.

## 1.1.2

Fixes the realtime socket that blocked the incoming-call popup in both shells, and makes
the dialer panel compact and height-stable.

### Fixed

- The realtime socket now connects from the public domain. The frontend nginx template
  rewrites the `/socket.io` `Origin` header from the request `Host`
  (`$proxy_x_forwarded_proto://$host`), so the hostname sent as `Host` and the hostname in
  `Origin` match and Frappe's same-origin check passes. Previously it was hard-wired to
  `//<site-name>`, which produced `connect_error: Invalid origin` whenever the site was
  reached as `<public-host>`.
- Realtime authentication now calls the app server directly. `webserver_host=backend` and
  `webserver_port=8000` are both set in `common_site_config.json`, so `realtime/utils.js`
  uses `http://backend:8000` instead of the public origin, which is not reliably reachable
  from inside the `websocket` container. Requests still carry
  `X-Frappe-Site-Name: <site-name>`.
- The incoming-call popup now works in the Frappe CRM shell. The socket namespace was
  read from `window.site_name` and `frappe.boot.sitename`; the CRM shell prints boot keys
  as bare globals (`window.sitename`) and defines no `window.frappe`, so the app joined
  namespace `/`, which the realtime server rejects as `Invalid namespace`. The name is now
  read from `frappe.boot.sitename`, then `window.site_name`, then `window.sitename`, and a
  missing name fails loudly instead of joining `/`.
- The dialer panel is compact: the «شماره‌گیر» title, the full-width footer «بستن» button
  and the keyboard hint line are gone. A 26px round «×» in the header closes it, and
  paddings, gaps and the keypad were tightened. The «تلفن IP» chip is kept.
- The dialer no longer jumps in height while a number is typed. The name line under the
  number has a fixed 18px single-line height, the previous answer stays visible (dimmed)
  until the debounced lookup answers, and an in-flight lookup for an older number can no
  longer overwrite a newer one.

## 1.1.1

Hardening and documentation for a portable install. Live telephony acceptance is still
required on the destination Ubuntu server.

### Fixed

- `crm_timeline.get_activities` is whitelisted for signed-in `GET` and `POST`, so the
  `override_whitelisted_methods` entry no longer returns 403. Guest is still refused.
- Mutating dial, self-service, settings-test and reconciliation methods accept `POST`
  only. A cross-site `GET` can no longer place a call or change a SIP mapping.
- The webhook router commits only a `2xx` response. A refused request rolls back so a
  partial Call Log cannot remain.
- CDR reconciliation reads the verified Navatel envelope (`cdrs`, `x_cid`, `call_type`,
  `setup_time`). It updates an existing Call Log through `x_cid` = webhook `linkedId`.
  It never creates a Call Log from CDR. The switch stays off by default.
- An active SIP username cannot belong to two employees.
- `CRM Call Log` stores a bare country-code number using the site `default_country_code`,
  not a hardcoded `98`.
- Click-to-Dial responses no longer return the shared `admin` number to the browser.
- `click_to_dial` no longer falls back to the shared `operator_from`. A user without a
  personal mapping cannot place or preview a call.
- Self-service mapping writes assert ownership, force `doc.user` to the caller, and
  clear `shared_extension`.
- The Navatel HTTP client refuses redirects, so a 3xx cannot bounce the token onto
  another host.

### Changed

- Example numbers in `normalization.py` comments are sample values, not a tenant number.
- Added `AGENTS.md` and `docs/SKILLS.md` so a later coding agent can continue
  without repeating the Windows audit.

## 1.1.0

The release that finishes the phone: a browser softphone, a floating dialer, one central
phonebook resolver, a scoped `CRM Call Log` permission and a settings form that shows two
Checkboxes instead of a four-option Select — while the stored value stays the single code
1.0.0 already wrote.

### Added

- **Browser softphone (WebRTC).** One controller per browser document
  (`public/js/navatel_softphone.js`) holds the single JsSIP user agent, registers over the
  configured WSS endpoint and draws the incoming-call popup. `webrtc_softphone.py` decides
  who may register and hands out the SIP credentials once, over POST, to the signed-in
  user's own mapping only.
- **One phone across tabs.** An exclusive Web Lock elects one primary tab per account; every
  other tab is a follower that mirrors the call state over a `BroadcastChannel` and forwards
  Answer / Reject / Hangup to the primary. When the primary closes, the next tab takes over.
  A browser without Web Locks falls back to a channel claim.
- **Device mode per employee.** `Navatel User Mapping.device_mode` chooses between
  `تلفن IP` (a desk phone; the browser must not register) and `کامپیوتر / WebRTC` (the
  browser registers). A mode change invalidates a live registration in seconds through a
  targeted realtime wake-up plus a short poll — the password never takes part in it.
- **Floating dialer.** A singleton dial pad with a phonebook search, a live number name and
  the call state, docked at the physical left edge and stepping over Desk's own sidebar.
  Closing the panel never ends a call.
- **One call action for every call button.** `navatel_call_actions.js` publishes
  `window.NavatelCall`, which asks the server which transport the signed-in user's own mode
  requires. The Desk forms Contact / Customer / Supplier / Lead / CRM Call Log get the
  «تماس» button through `doctype_js`, and the Desk Call Log list gets a «تماس مجدد»
  selection action through `doctype_list_js` — no core form and no Custom Script document.
- **Central phonebook resolver.** `phonebook.py` answers one question for one number: is it
  one of our own identities, or which external party is it, and how should it be shown. It
  reads internal identities from `Navatel User Mapping` only, external parties from a fixed
  source list plus the fields an operator allows in «فیلدهای تلفن اضافی» (the new
  `Navatel Phone Field` DocType), reports a multi-match as ambiguous instead of guessing, and
  filters every candidate through `frappe.has_permission`. One answer is remembered for the
  rest of a request and never beyond it.
- **Scoped `CRM Call Log` access.** `permissions.py` narrows the list with
  `permission_query_conditions` and refuses a single document with `has_permission`: a
  `System Manager` or `Sales Manager` keeps the full view, everyone else sees a call only as
  its routed receiver, its caller or its owner. `crm_timeline.py` puts the same rule in front
  of `crm.api.activities.get_activities` through `override_whitelisted_methods`, so the
  timeline cannot leak a call that the list already hides. No DocPerm is rewritten.
- **Read-only Call Log audit.** `audit.py` classifies every stored row as
  `DEFINITE_INTERNAL_LEG`, `DEFINITE_EXTERNAL_CALL` or `AMBIGUOUS` from evidence, and writes
  nothing.
- **Two Checkboxes over the one stored value.** The «نمایش و اعلان تماس» section shows
  «نمایش در CRM» and «نمایش در ERPNext» for both the incoming-call popup and the floating
  dialer, while `call_popup_scope` and `dialer_scope` keep their four documented codes.
- **Phonebook tab and `Navatel Phone Field`.** A tenth settings tab holds
  `party_resolver_enabled`, the external and internal display shapes, the match limit, the
  «تماس مجدد» switch and the phone-field allowlist.
- **Tests.** `tests/guard.py` refuses to run on a production site; `tests/js/` runs the real
  form and controller files under Node; `test_webrtc_softphone.py`,
  `test_dialer_and_timeline.py` and `test_call_log_audit.py` cover the new modules.
- **Vendored JsSIP 3.13.8** (`public/js/vendor/jssip-3.13.8.min.js`, MIT) so the softphone
  needs no build step.

### Changed

- `Navatel Settings` now has nine content tabs plus the advanced troubleshooting tab; the
  «دفترچه تلفن» tab is new.
- The CRM shell is attached through Frappe's supported `page_renderer` hook
  (`renderers.py`), because `app_include_js` and `web_include_js` never reach CRM's plain
  HTML shell. If CRM renames its shell, the phone is simply not attached — it cannot break
  the page.
- An outbound call can now be dialled from the browser or through Navatel Click-to-Dial; the
  server decides from the caller's own mapping, and no surface re-implements that decision.
- Settings saves publish `navatel_settings_changed` with an empty payload; each shell
  re-reads its own scope with its own permissions.

### Fixed

- A tab no longer holds a SIP registration after its own device mode leaves
  «کامپیوتر / WebRTC»: the mapping and settings saves publish an empty wake-up, and the tab
  drops the registration itself instead of waiting for the register expiry.
- The settings form can no longer show a choice the row does not make: the Checkbox pair is
  derived from the stored code and written back as the same code, and is never stored a
  second time.
- A missing or unreadable provider answer is reported with an explicit wording instead of an
  empty status or an invented SIP code.

### Notes

- `1.1.0` is source- and data-compatible with `1.0.0`: the DocTypes, the four scope codes and
  every `Password` field are unchanged. `bench --site <site> migrate` runs the two new
  patches (`add_call_log_party_fields`, `call_display_scopes`) and is idempotent.

## 1.0.0

First production-ready baseline.

### Added

- Inbound call handling for the exact Navatel paths `/api/navatel/Voip/Call/`,
  `/api/navatel/Voip/Answer/` and `/api/navatel/Voip/EndCall/`, served through a
  `before_request` hook so no core file is edited.
- `CRM Call Log` as the single call-history record, written idempotently from the
  provider call id.
- CRM timeline linking through the `Dynamic Link` child table only, matching the
  behaviour of CRM's own telephony integrations.
- User-targeted native `CRM Notification` for a routed incoming call.
- Click-to-Dial from a CRM Lead, Contact or Deal, with a preview, a confirmation step,
  a duplicate-dial guard and a per-user identity requirement.
- Per-employee SIP identity and password on `Navatel User Mapping`, plus a self-service
  page where an employee can read and update only their own row.
- CDR read, full CDR read, missed-call read and recording download endpoints, each with
  its own configurable relative path.
- Opt-in periodic CDR reconciliation that only fills gaps and never duplicates a call.
- Recording download to a Frappe private `File`, attached to the same CRM Call Log,
  behind a path guard and a trusted-prefix allow-list.
- `Navatel API Log` for every outbound request and `Navatel Webhook Event` for every
  accepted inbound payload.
- Inline per-service checks in `Navatel Settings`, each updating only its own status.
- Persian translations and a Persian desk workspace with stable navigation.

### Changed

- `Navatel Settings` is organised into eight tabs; the company inbound DID moved to
  `عمومی و وضعیت`, and `Operator / From` was reduced to an advanced diagnostic field
  with a clearer label.
- The services status vocabulary is now `متصل` / `آماده تست` / `تنظیم نشده` / `غیرفعال`
  / `خطا`, and a switched-off feature is no longer reported as an error.
- Phone numbers are stored canonically (E.164) but displayed in the Iranian national
  shape (`09...`) in the CRM UI and in notifications.
- `CRM Call Log` default list columns show direction, status, numbers, duration and
  time instead of two empty User links, through `override_doctype_class`.

### Fixed

- Desk navigation no longer changes while the user moves inside the module: the module
  sidebar and the workspace sidebar now carry the same item list.
- A matched caller no longer shows as `Unknown`; a call links the CRM person through one
  mechanism, so the timeline shows one activity instead of two.
- Legacy call logs that carried both a reference and a Dynamic Link were repaired by
  clearing only `reference_doctype` / `reference_docname`. No call log, metadata,
  timestamp or recording was deleted.
- Raw request bodies and API status values are never written into an outbound request.

### Known limitations

- WebRTC browser phone mode is inactive: the Navatel WSS endpoint is not documented in
  the material available to this project.
- The missed-call endpoint answered `404` from the provider during verification. The app
  reports that honestly instead of claiming a connection.
- An end-to-end download of one real recording has not yet been confirmed.
- Voicemail, operator statistics and contact/phonebook synchronisation are not
  implemented, because no endpoint for them is available in this project.
