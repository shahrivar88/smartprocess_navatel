# Agent instructions — smartprocess_navatel

Portable rules for any coding agent. Read this file first. Do not repeat the
Windows audit. Do not invent a new product.

## Purpose

Frappe app that connects a Navatel (Navaphone) PBX to Frappe CRM and ERPNext
Desk. One provider call becomes one `CRM Call Log`. The app also provides a
browser softphone, a floating dialer, a central phonebook, and scoped Call Log
access.

It does not edit Frappe, ERPNext, or CRM core.

## Versions

| Component | Support |
| --- | --- |
| App | 1.1.5 |
| Frappe / ERPNext | v16 |
| Frappe CRM | 1.85.1 or later (verified on 1.89.1) |
| Python | 3.14 |
| JsSIP (vendored) | 3.13.8 |

Required apps: `frappe`, `crm`.

## Architecture (short)

- Public webhook: `POST /api/navatel/Voip/{Call,Answer,EndCall}/`
- Served by `hooks.before_request` → `integrations/navatel/router.py`
- Auth, size, idempotency: `integrations/navatel/webhook.py`
- Mapping: `integrations/navatel/mapping.py`
- Call Log write: `integrations/navatel/crm_sink.py`
- Dial: `call_party` → `crm_call` (REST) or WebRTC
- Settings diagnostic: `click_to_dial` (same mapping rule as `crm_call`)
- HTTP client: `integrations/navatel/client.py` (`urlopen_no_redirect`)
- Permissions: `integrations/navatel/permissions.py`
- Timeline filter: `crm_timeline.get_activities` via `override_whitelisted_methods`

Identity: webhook `callID` = `CRM Call Log.id`. Webhook `linkedId` = CDR `x_cid`.

## Security invariants

Do not weaken these to improve connectivity.

1. A webhook with a missing, empty, or wrong key is refused before any write.
2. Key compare is timing-safe (`hmac.compare_digest` on SHA-256).
3. Mutating methods accept `POST` only.
4. A user may originate a call only from their own usable mapping. No
   `operator_from` fallback on any call-placing path.
5. Self-service writes only the signed-in user's row and the allowed fields.
6. The HTTP client does not follow redirects. Do not disable TLS verification.
7. A normal user sees only Call Logs where they are receiver, caller, or owner.
   `System Manager` and `Sales Manager` keep the full view.
8. Secrets stay in Password fields. Do not log tokens, keys, or SIP passwords.
9. CDR reconciliation stays off by default and must never create a Call Log
   from an unmatched CDR.
10. Do not store owner-specific IPs, domains, credentials, or customer phones
    in git or documentation.

## Known limits (do not treat as app defects)

- After `2026-10-08 16:00:11 UTC` the previous site stopped receiving Navatel
  `Go-http-client` POSTs. Nginx, Caddy, TLS, and Frappe auth were healthy.
  The URL stored in ERPNext is not proof of the URL stored in the Navatel
  panel. The exact external cause is unproven.
- The application previously worked, including inbound Call Logs and popup.
- Click-to-Dial was confirmed functional. Outgoing Call Logs still depend on
  webhook delivery. A working dial is not proof that a Call Log will appear.
- Live telephony acceptance on the Ubuntu host is still outstanding.
- Do not delete or treat historical unanswered calls as duplicates without
  evidence.
- Three CRM Lead tests skip when `tldextract` is missing (CRM 1.89.1
  environment gap). Do not pip-install into a shared production backend.

## Tests

Never run tests on a production site. `tests/guard.py` refuses the production
site name and requires `allow_tests`.

```bash
bench --site <test-site> run-tests --app smartprocess_navatel
node smartprocess_navatel/tests/js/notice_lifecycle.mjs
node smartprocess_navatel/tests/js/scope_checkboxes.mjs
```

Do not place a real phone call. Do not call the live Navatel API from tests.

## Development rules

- Reuse Frappe hooks. Do not monkey-patch core.
- Smallest supported fix. No unrelated refactor.
- Controlled `ignore_permissions` only with ownership and an allowed-field list.
- Hermetic tests patch `client.urlopen_no_redirect`.
- Write owner-facing reports in Persian. Keep identifiers in English.

## Release boundaries

Do not commit, push, tag, merge, or deploy unless the owner approved that step.
Prefer a Pull Request into `main`. Do not force-push or rewrite history without
approval.

## Read next

- `README.md`
- `docs/installation.md`
- `docs/configuration.md`
- `docs/architecture.md`
- `docs/realtime.md`
- `docs/webhooks.md`
- `docs/webrtc.md`
- `docs/compatibility.md`
- `docs/troubleshooting.md`
- `docs/development.md`
- `SECURITY.md`
- `CHANGELOG.md`
