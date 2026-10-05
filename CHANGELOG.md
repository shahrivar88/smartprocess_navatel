# Changelog

All notable changes to `smartprocess_navatel`.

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
