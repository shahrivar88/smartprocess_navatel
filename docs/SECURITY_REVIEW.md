# Security review — smartprocess_navatel 1.1.1

Review date: 2026-10-25  
Branch: `review/hardening-20261025`  
Scope: application code in this repository. Not a live penetration test of Ubuntu,
Navatel, or public infrastructure.

Independent scan (2026-10-25, isolated Windows temp, not the ERPNext backend):

| Tool | Version | Scope | Result |
| --- | --- | --- | --- |
| Bandit | 1.9.4 | `smartprocess_navatel/` except public, tests, patches | 3 Low. 0 Medium. 0 High. |
| pip-audit | 2.10.1 | app `pyproject.toml` | Could not parse PEP 621 file. App has no third-party runtime dependencies. |
| Semgrep | not installed | — | Not run. Isolated install was not justified for this step. |
| Gitleaks | 8.30.1 (official GitHub release, temp copy) | 3 reachable commits and the working tree (`--no-git`) | No leaks found. |
| Git history scan | local script | reachable refs | No PEM keys, no `AKIA` access-key ids. 175 objects. |

Bandit Low findings (false positive or accepted):

- `REASON_PASSWORD_MISSING = "sip_password_missing"` is a reason code, not a secret.
- Two `except Exception: pass` blocks swallow a failed realtime wake-up so a Settings
  or mapping save cannot fail. The browser re-reads state on a timer.

A clean scan is not proof that the application has no vulnerabilities.

This document is the handoff for a later Ubuntu agent. Do not repeat the Windows
audit. Confirm the production checklist and the remaining operational items below.

## Threat model

### Assets

- Public webhook routes (`/api/navatel/Voip/{Call,Answer,EndCall}/`)
- Navatel REST token and webhook key
- SIP usernames, passwords, extensions
- CRM Call Log, Lead, Contact, phone numbers
- Click-to-Dial / call-control methods
- Background CDR jobs (disabled by default)
- Realtime popup and Socket.IO notices
- Navatel Settings (tenant, endpoints, timeouts)

### Trust boundaries

| Boundary | Who is trusted |
| --- | --- |
| Internet → webhook | Only a request with the exact stored key |
| Desk/CRM session → dial APIs | Signed-in user with their own mapping |
| Self-service mapping | Signed-in user, own row, allowed fields |
| HTTP client → Navatel | Administrator-configured HTTPS base URL |
| Realtime notice | Server publishes to the routed user only |
| Call Log read | Receiver, caller, owner, or Sales/System Manager |

### Attackers considered

Anonymous internet users, low-privilege ERPNext users, a compromised operator,
an attacker with a stolen webhook key, and a malicious HTTP response from the
configured host (redirect, oversized body, echoed secrets).

## Findings

Severity uses exploitability on this app as installed, not theoretical framework
risks outside this repository.

### Critical

None remaining.

### High (closed in this review)

| ID | Issue | Impact | Fix |
| --- | --- | --- | --- |
| H1 | `click_to_dial` used `resolve_from_number`, which falls back to shared `operator_from` | A mapped-less user could originate a billable call as the company operator | `click_to_dial` now uses `resolve_user_from` and refuses `none` / `multiple` |
| H2 | `save_my_phone` / `disable_my_phone` used `ignore_permissions` without an ownership assert | A confused or crafted write could theoretically touch another row if the lookup ever drifted | Forced `doc.user`, `shared_extension=0`, `_assert_own_mapping` before save |
| H3 | `urllib.request.urlopen` followed HTTP redirects | A compromised or mis-set API host could bounce the worker, with the token, onto an internal URL | `urlopen_no_redirect` + `_NoRedirect` (3xx is not followed) |

### Medium (accepted or residual)

| ID | Residual | Why it remains |
| --- | --- | --- |
| M1 | A stolen webhook key can write Call Logs and fire notices | Inherent to a shared secret. Rotate the key after any leak. Empty key is refused. |
| M2 | Webhook has size and auth limits, not a request-rate limiter | Provider bursts are expected. Exhaustion is a host/proxy concern. |
| M3 | HTTP response size is not capped | Recordings and CDR use the same client. Timeouts are clamped (1–120s). Do not point `api_base_url` at an untrusted host. |
| M4 | A Website User can create their own mapping | Intended self-service. They still cannot dial as `operator_from` or take another user's row. |
| M5 | `resolve_from_number` still exists | Legacy helper for tests only. No call-placing path imports it. |

### Low

| ID | Note |
| --- | --- |
| L1 | `Navatel API Log` is written with `ignore_permissions` | Audit row only; no secrets in the stored detail. |
| L2 | Vendor JsSIP is a minified third-party bundle | Pinned file in-tree. Treat as a supply-chain watch item. |
| L3 | Three CRM Lead tests skip when `tldextract` is missing | CRM 1.89.1 environment gap. Not an app defect. Do not pip-install into the shared backend. |

## Previously verified controls (re-checked)

- Mutating methods are `POST` only (`click_to_dial`, `crm_call`, `call_party`, self-service, settings tests, reconcile).
- Webhook router commits only `2xx`; otherwise the request rolls back.
- Empty, missing, or wrong `ApiKey` / Bearer is HTTP 401 before any write. Compare is `hmac.compare_digest` on SHA-256.
- Duplicate webhook payload is idempotent (`duplicate: true`, one Call Log).
- Oversized body (> 1 MB) is HTTP 413. Malformed JSON is HTTP 400.
- CRM timeline override is whitelisted for signed-in `GET`/`POST`; Guest is refused.
- Call Log list and document hooks hide a colleague's call from a normal Sales User.
- Active `sip_username` is unique.
- Click-to-Dial JSON no longer returns `admin`.
- CDR reconciliation is update-only via `cdrs` / `x_cid` and stays off by default.
- Settings defaults contain no tenant IP, domain, or credential.

## Regression tests added here

`smartprocess_navatel/tests/test_security_hardening.py`

- Guest cannot dial or save a mapping
- Empty / wrong webhook key → 401, no Call Log
- Oversized / malformed webhook
- Identical webhook replay
- Execute without a mapping cannot use `operator_from`
- Mapped user dials only their own extension
- Self-service cannot take over another mapping
- Ordinary user cannot read a colleague's Call Log

Also: `test_execute_without_a_mapping_cannot_use_operator_from` and
`test_redirects_are_refused`.

## Security configuration (production)

1. Set a long random `webhook_api_key`. Never leave it empty with the webhook enabled.
2. Set `api_base_url` to the official Navatel HTTPS origin only.
3. Keep `cdr_reconciliation_enabled` off until outbound webhooks are proven.
4. Give each agent one mapping. Do not share `operator_from` as a calling identity.
5. Restrict Navatel Settings and API Log to System Manager.
6. Terminate TLS at the public proxy. Do not disable certificate validation.

## Incident response and rotation

If a webhook key or REST token may be leaked:

1. Rotate the value in Navatel Settings and in the Navatel panel in the same window.
2. Expect 401s until the panel is updated.
3. Review `Navatel Webhook Event` and `Navatel API Log` around the suspected time.
4. Rotate SIP passwords on affected mappings; those users must re-enter the password.
5. Do not commit the new secrets.

## Limitations of this review

- No live call, no live Navatel request, no Ubuntu host access.
- No authenticated scan of the production site.
- Semgrep and Gitleaks binaries were not present. pip-audit could not parse the
  PEP 621 `pyproject.toml`. A clean or skipped scan is not proof of absence of
  vulnerabilities.
- CRM `tldextract` is an environment gap on the shared backend.
- Provider-side webhook delivery after 2026-10-08 remains an operational unknown,
  not an application authentication defect.

## Ubuntu acceptance (security only)

See `docs/PRODUCTION_CHECKLIST.md`. Minimum security gates on the new host:

- Unauthenticated `POST /api/navatel/Voip/Call/` → HTTP 401
- `GET` on that path → HTTP 405
- A mapped ordinary user can Click-to-Dial
- A user without a mapping cannot
- A second Sales User cannot open the first user's Call Log
- `cdr_reconciliation_enabled` is off
