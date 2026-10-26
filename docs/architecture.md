# Architecture

`smartprocess_navatel` is a Frappe app. It connects a Navatel (Navaphone) PBX to Frappe CRM
and ERPNext Desk. It does not edit Frappe, ERPNext or CRM core files.

## Request path

```
Navatel PBX
  POST /api/navatel/Voip/{Call|Answer|EndCall}/
  header ApiKey (or Authorization Bearer)
        |
        v
reverse proxy (Caddy, nginx, or other)
        |
        v
hooks.before_request -> integrations/navatel/router.py
        |
        v
webhook.py   auth, size limit, idempotency
        |
        +--> events.py          payload -> CallEvent
        +--> mapping.py         destination -> one user
        +--> crm_sink.py        one CRM Call Log per webhook callID
        +--> notify.py          realtime to that user only
```

Frappe reserves `/api/*`. A normal whitelisted method cannot serve the Navatel path.
`router.before_request` answers only those three paths and leaves every other request
alone.

## Identity

- Webhook `callID` is `CRM Call Log.id`.
- Webhook `linkedId` is `Navatel Webhook Event.linked_id`.
- Navatel CDR `x_cid` equals webhook `linkedId`.
- CDR `id` is a 24-character row id. It is not `callID`.

## Call Log

`crm_sink.upsert_call_log` creates or advances one `CRM Call Log` with `medium = Navatel`.
Ringing, answer and hangup with the same `callID` touch the same row. Status never moves
backwards.

An internal PBX leg (two different mapped identities, or a short outgoing operator
destination) is stored only as a Webhook Event.

## Permissions

`permissions.py` narrows `CRM Call Log` through `permission_query_conditions` and
`has_permission`. `crm_timeline.get_activities` applies the same rule to the CRM
timeline. `System Manager` and `Sales Manager` keep the full view.

## Popup

`notify.py` publishes to the mapped user only. There is no Administrator fallback.

- Browser mode: `navatel_incoming_call` / `navatel_call_update`
- IP-phone mode: `navatel_phone_notice`

`call_popup_scope` and `dialer_scope` choose Desk, CRM, both, or off.

## Click-to-Dial

`call_party` is the user action. It chooses WebRTC or REST from the user's own
`device_mode`. `crm_call` and `click_to_dial` both require a personal mapping.
Neither falls back to the shared `operator_from` number.

Click-to-Dial does not write a Call Log. It waits for the webhook.

## CDR

`reconcile.py` is off by default. When on, it updates an existing Call Log through
`x_cid` → webhook `linked_id`. It never creates a Call Log from CDR.

## Supported versions (verified on the development stack)

| Component | Version |
| --- | --- |
| Frappe | 16.x (verified 16.35 and 16.53) |
| ERPNext | 16.x (verified 16.35 and 16.52) |
| Frappe CRM | 1.85.1 original target; current stack 1.89.1 |
| Python | 3.14 |
| JsSIP (vendored) | 3.13.8 |

## Module map

| Path | Responsibility |
| --- | --- |
| `hooks.py` | Hook registration and asset order. |
| `overrides.py` | `CRM Call Log` controller override. |
| `integrations/navatel/router.py` | Serves the three webhook paths. |
| `integrations/navatel/webhook.py` | Auth, size limit, idempotency, dispatch. |
| `integrations/navatel/events.py` | Payload → `CallEvent`. |
| `integrations/navatel/mapping.py` | Number → mapped user. |
| `integrations/navatel/crm_sink.py` | One Call Log per provider call. |
| `integrations/navatel/notify.py` | Realtime event to the mapped user. |
| `integrations/navatel/phonebook.py` | Central number resolver. |
| `integrations/navatel/api.py` | REST calls, click-to-dial, call actions. |
| `integrations/navatel/webrtc*.py` | SIP account, registration state, media. |
| `integrations/navatel/renderers.py` | Attaches scripts to the CRM shell. |
| `public/js/navatel_softphone.js` | Browser phone and WebRTC overlay. |
| `public/js/navatel_call_actions.js` | One call action, IP notice. |
| `public/js/navatel_dialer.js` | Floating dial pad. |

## Extension points used

`before_request`, `page_renderer`, `override_doctype_class`,
`override_whitelisted_methods`, `permission_query_conditions`, `has_permission`,
`doctype_js`, `doctype_list_js`, `doc_events`, `scheduler_events`, and Custom Fields on
`CRM Call Log`. No core file is edited.

## Security model

- The webhook is authenticated by a shared key with a timing-safe compare.
- Every realtime publish is scoped to one user's room.
- `CRM Call Log` reads are filtered by owner, mapping or manager role.
- Secrets are Password fields and never returned to the browser or written to logs.
- The app never changes proxy, TLS, session or CSRF configuration.

## Related documents

Installation: [installation.md](installation.md) · Configuration:
[configuration.md](configuration.md) · Realtime: [realtime.md](realtime.md) · Webhooks:
[webhooks.md](webhooks.md) · WebRTC: [webrtc.md](webrtc.md) · Compatibility:
[compatibility.md](compatibility.md) · Security policy: [../SECURITY.md](../SECURITY.md)
