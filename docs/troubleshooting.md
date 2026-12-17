# Troubleshooting

Work from the outside in: provider → webhook → Call Log → realtime → popup → browser
phone. Each step has one cheap check.

## The call reaches the PBX but no record appears

| Check | How |
| --- | --- |
| Webhook enabled? | `Navatel Settings.webhook_enabled` is on. |
| Public URL reachable? | `webhook_public_url` uses the public HTTPS origin. `curl -I` it from outside. |
| Authentication? | Provider sends `ApiKey` or `Authorization: Bearer`, matching `webhook_auth_mode`. |
| Delivery result? | Provider log shows `200`; `last_webhook_received_at` updates. |
| Rejected payload? | Search **Error Log** for `Navatel webhook failed`; the body is not logged. |

`401`: key mismatch. `403`: webhook disabled. `405`: not a POST. `413`: body too large.
`400`: payload could not be normalised.

## The record exists but the popup never appears

| Check | How |
| --- | --- |
| Is the user mapped? | **Navatel User Mapping** has an enabled row for that user. |
| Is the notice enabled? | `notify_incoming_calls` is on and the scope includes this shell. |
| Is the tab connected? | Browser DevTools → Network → `/socket.io/` requests; Console for socket errors. |
| Correct site namespace? | The socket URL ends with `/<site-name>`, not `/`. |
| Same host and origin? | The proxy sets `Host` and `Origin` with the **same hostname** and adds `X-Frappe-Site-Name`. |
| Loopback auth? | If the websocket container cannot reach the public origin, set **both** `webserver_host` and `webserver_port`. |

Common socket errors:

- `Invalid origin` — `Origin` and `Host` hostnames differ. Fix the proxy, not the app.
- `Invalid namespace` — the socket joined `/` or the wrong site. Check how the shell
  exposes its site name.
- `Missing cookie and authorization header` / `Unauthorized` — the page's session cookie
  was not sent; check the cookie domain and `withCredentials`.
- `WebSocket connection failed` — the proxy does not upgrade `/socket.io`, or
  `X-Frappe-Site-Name` is missing.

See [realtime.md](realtime.md) for the exact proxy requirements.

## Two popups for one call

A second listener exists. This happens when a shell is initialised twice or a page embeds
the phone script twice. The app guards against a second copy, but a custom template that
includes the script manually can defeat it. Remove the duplicate include.

## The popup shows «شماره ناشناس» / no name

The number did not match a contact. Check `party_resolver_enabled`,
`phone_normalization_enabled`, `default_country_code`, and whether the contact really has
that number. Ambiguous matches are reported as ambiguous instead of picking one.

## The floating dialer is missing

`dialer_scope` must include the current shell. In Desk the dialer also needs
`dial_actions_enabled`. A page that loads neither the call actions nor the dialer (for
example a custom portal page) has no dialer.

## The browser phone does not register

| Check | Detail |
| --- | --- |
| Device mode | `device_mode` must be `کامپیوتر / WebRTC` for that user. |
| SIP credentials | Per-user username/password, or the shared fallback; no empty password. |
| WSS URL | Reachable from the **browser**, correct port, trusted certificate. |
| Transport | `sip_transport` matches the PBX (`TCP`/`TLS`). |
| NAT/ICE | STUN/TURN set for networks behind NAT. |
| Console | JsSIP errors are mirrored to the popup note; check the browser console for the SIP status code. |

## No audio

The browser blocked autoplay until a user gesture. Click the page (the popup says so), then
use the call controls. Check microphone permission and that the selected device is not in
use by another application.

## Status rows say «خطا»

Each diagnostic button tests exactly one thing:

- **REST API / احراز هویت** — base URL, token, tenant.
- **CDR / تماس‌های بی‌پاسخ** — CDR endpoints and tenant.
- **Webhook** — local configuration, not provider delivery.
- **SIP / WebRTC** — settings completeness, not a live registration.
- **ضبط مکالمه** — recording endpoint shape.

`last_test_result` holds the last message. Secrets are never included.

## Logs

- Frappe **Error Log** for webhook failures (no request body, no token).
- Browser console for realtime and JsSIP.
- Reverse-proxy log for `/socket.io` upgrades and webhook status codes.

When reporting a problem, include the app version, Frappe/CRM versions, the failing step,
and the status code. Never include keys, tokens, full phone numbers or customer data.
