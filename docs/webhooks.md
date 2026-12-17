# Webhooks

Navatel posts call events to three paths under the site's public origin. The app serves
them through a `before_request` hook, because `/api/*` is reserved by Frappe's own router
and a normal whitelisted method cannot own these paths.

## Endpoints

| Event | Path |
| --- | --- |
| Call / ringing | `POST /api/navatel/Voip/Call/` |
| Answer | `POST /api/navatel/Voip/Answer/` |
| End call | `POST /api/navatel/Voip/EndCall/` |

A trailing slash is optional. Any other method returns `405`; only `POST` is accepted.
`webhook_public_url` in **Navatel Settings** is derived from `crm_base_url` and shows the
Call path.

## Authentication

Every request must carry the shared key in the header chosen by `webhook_auth_mode`:

| Mode | Header |
| --- | --- |
| `هدر ApiKey (ApiKey Header)` | `ApiKey: <key>` |
| `هدر Authorization (Authorization Header)` | `Authorization: Bearer <key>` |

The key is `webhook_api_key`. Comparison is timing-safe. The provided value is never
echoed or logged.

Responses:

| Status | Meaning |
| --- | --- |
| `200` | Accepted (including an idempotent repeat). |
| `401` | Missing or wrong key. |
| `403` | Webhook disabled in settings. |
| `405` | Method other than `POST`. |
| `413` | Body above the size limit. |
| `400` | Invalid payload or processing failure. |

## Idempotency and ordering

Every delivery is stored as a **Navatel Webhook Event** with an idempotency key derived
from the payload. A repeat delivery finds the existing row and returns success without
creating a second `CRM Call Log` or a second notification.

`Answer` and `EndCall` callbacks may carry only `linkedId`. The app reuses the provider
call id stored by the earlier ringing event, so an update attaches to the right record.
Transient MariaDB deadlocks and lock timeouts are retried a bounded number of times; the
processing is idempotent, so a retry is safe.

## Payload

The app accepts the Navatel envelope (`data` / `cdrs`, `x_cid`, `call_type`, `setup_time`
and so on) and normalises it before use. Unknown fields are ignored. The body is read with
a hard size limit before buffering.

Validation covers the fields the app needs: direction, status, caller/callee numbers,
provider call id and timestamps. A payload that cannot be normalised is rejected with
`400` and the failure is logged without the request body.

## What a delivery writes

1. One `Navatel Webhook Event` row (idempotency claim).
2. One `CRM Call Log` for the call, updated by later events.
3. CRM timeline activity and, for eligible users, an assignment notification.
4. A realtime event to the mapped user (see [realtime.md](realtime.md)).

## Registering in Navatel

Set the provider callback base to the public CRM origin and add the three paths above.
Send the same key that is stored in `webhook_api_key`. Delivery must reach the site over
HTTPS; an internal hostname is not reachable by the provider.

After a test call, confirm in the provider's delivery log that the request returned `200`,
and check **آخرین دریافت Webhook** in settings. A `200` from `/api/method/ping` does not
prove the webhook path works.

## Security notes

- Use a dedicated, random webhook key; rotate it in both systems.
- Do not enable the webhook until `crm_base_url` is the public HTTPS origin.
- The endpoint is CSRF-exempt by design (it is a machine callback). Its protection is the
  shared key, the method check and the size limit.
- There is no built-in IP allowlist. If the provider publishes stable egress addresses,
  enforce them at the host or proxy, not in this app.
