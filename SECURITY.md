# Security policy

## Status

Version 1.1.3 is a pre-release. The project is not yet published and has no selected
license. Security reports are welcome, but do not publish a report, a proof of concept or
customer data in a public issue.

## Reporting

- **Before the repository is public:** report through the same private channel that
  delivered this package to you.
- **After the repository is public:** use GitHub's private *Report a vulnerability*
  (Security Advisory) flow.

Include the app version, Frappe/ERPNext/CRM versions, the affected endpoint or file, the
impact, and a minimal reproduction with dummy data. Never include real API tokens, webhook
keys, SIP passwords, phone numbers or customer records.

## Supported versions

| Version | Supported |
| --- | --- |
| 1.1.x | Yes, on Frappe v16 |
| < 1.1 | No |

## Security model

- **Webhook**: shared key in `ApiKey` or `Authorization: Bearer`, timing-safe compare,
  `POST` only, hard body-size limit, idempotency key per delivery.
- **Realtime**: every publish uses `user=<email>`; a user never receives another user's
  call. The namespace is the site name.
- **Permissions**: `CRM Call Log` reads go through `permission_query_conditions` and
  `has_permission`; the CRM timeline applies the same rule.
- **Input**: payloads are normalised and validated; no raw SQL is built from request data;
  recording URLs are checked before use.
- **Secrets**: Password fields; never returned by an endpoint, written to logs or included
  in error messages.
- **No bypass**: the app never disables CSRF, session checks, same-origin checks or TLS
  verification, and never sets CORS to `*`.

## Out of scope

- Frappe, ERPNext, CRM, the PBX and the reverse proxy themselves.
- SIP provider configuration and network/firewall policy.
- Deployments that disable TLS, reuse shared SIP credentials across employees, or expose
  the site over plain HTTP.

## Hardening for operators

- Use a dedicated, random webhook key and rotate it in both systems.
- Keep `crm_base_url` on the public HTTPS origin.
- Give `System Manager` only to administrators.
- Run the app's diagnostic buttons after any credential change.
- Keep the host, not the app, responsible for the proxy, TLS and `/socket.io` routing.


## Static analysis snapshot (1.1.3 readiness)

| Tool | Result |
| --- | --- |
| Ruff | Clean. |
| Bandit | 3 Low: one hardcoded-string false positive (`sip_password_missing` status key) and two `try/except/pass` blocks that intentionally keep a logging or cache failure from breaking a call. No Medium or High. |
| Semgrep (`frappe/semgrep-rules`) | 0 errors, 28 warnings. The reviewed classes are: site-wide empty settings wake-up (intentional, carries no data), `set_user("Administrator")` around the authenticated webhook write (restored in `finally`), explicit commits required by the short-circuit response, the documented `override_doctype_class` for `CRM Call Log`, and missing translation wrappers. |
| Gitleaks | No leaks in the working tree or the imported history. |
| Python test suite | **Not run**: it needs a disposable site and no such site exists in the release environment. |

The `receive()` whitelisted method is a backward-compatibility entry point for older
setups. It is guest-accessible by design, protected by the same webhook key, POST-only and
size-limited. New installations use the `before_request` endpoints.

## Known gaps in this release

No live penetration test was performed. A real WebRTC call has not been accepted yet. See
`docs/compatibility.md`.
