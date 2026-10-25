# Handoff for the Ubuntu coding agent

Start here with `AGENTS.md`. Do not repeat the Windows audit.

The next environment may be a graphical agent on Ubuntu (for example DeepSeek).
It will not see the previous chat. Everything needed is in this repository.

## Repository state

- App: `smartprocess_navatel`
- Version: `1.1.1`
- Review branch: `review/hardening-20261025`
- Base: `769fe56` (`v1.1.0` on `origin/main`)
- Remote: GitHub. Publication needs owner approval.
- Do not push, tag, merge, or deploy until the owner says so.

## What 1.1.1 already contains

1. `crm_timeline.get_activities` whitelist for signed-in `GET` and `POST`.
2. Mutating methods accept `POST` only.
3. Webhook router commits only `2xx` and rolls back a refusal.
4. CDR reconciliation reads `cdrs` / `x_cid` and only updates an existing Call
   Log. The switch stays off.
5. Unique active `sip_username`. Country code comes from Settings.
6. No `operator_from` fallback on Click-to-Dial.
7. Self-service writes assert ownership.
8. HTTP client refuses redirects.
9. Docs: `README.md`, `CHANGELOG.md`, `docs/*`, `AGENTS.md`.

## What is still unproven

The previous production site stopped receiving Navatel `Go-http-client` POSTs
after `2026-10-08 16:00:11 UTC`. Nginx, Caddy, TLS and Frappe auth were healthy.
The URL stored in ERPNext is not proof of the URL stored in the Navatel panel.
The exact external cause remains unproven.

The application previously worked. Click-to-Dial was confirmed functional.
Outgoing Call Logs still depend on webhook delivery. A working dial is not
proof that a Call Log will appear.

Do not delete or treat historical unanswered calls as duplicates without
evidence.

## Do first on Ubuntu

1. Install or upgrade from the approved commit. See `docs/DEPLOYMENT.md`.
2. Fill Settings and user mappings. Do not copy secrets into git.
3. Confirm the Navatel panel callback is
   `https://<this-host>/api/navatel/Voip/Call/`.
4. Send one unauthenticated `POST` to that path. Expect HTTP 401.
5. Place one inbound test call to a mapped ordinary user. Confirm:
   - proxy log shows `POST /api/navatel/Voip/Call` from the provider
   - one `Navatel Webhook Event`
   - one `CRM Call Log`
   - popup only for that user
6. Place one outbound Click-to-Dial. Confirm a webhook arrives. If it does not,
   leave CDR reconciliation off and record the provider limitation.
7. Restart the backend once and repeat one inbound call.

## Do not

- Do not enable periodic CDR reconciliation until step 6 is understood.
- Do not merge old isolated branches such as `audit/safe-fixes-20261010`.
- Do not edit Frappe, ERPNext or CRM core.
- Do not run tests on a production site (`tests/guard.py` refuses it).
- Do not commit secrets, site configs, backups or `audit_*` folders.
- Do not rewrite git history or force-push without owner approval.

## Tests already run on the Windows review host

Python on an isolated test site (2026-10-25): 408 tests, OK, 3 skipped.
The three skips are CRM Lead inserts that need `tldextract` (CRM 1.89.1
environment gap). That is not an app defect. Do not install packages into a
shared production backend without owner approval.

JavaScript harnesses: 26 + 11, all passed.

```bash
node smartprocess_navatel/tests/js/notice_lifecycle.mjs
node smartprocess_navatel/tests/js/scope_checkboxes.mjs
```

## Read next

- `AGENTS.md`
- `docs/SECURITY_REVIEW.md`
- `docs/PRODUCTION_CHECKLIST.md`
- `docs/SKILLS.md`
- `docs/ARCHITECTURE.md`
- `README.md`
