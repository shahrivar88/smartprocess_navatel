# Skills and knowledge for the next agent

This is a manifest, not a skill pack. The Ubuntu host configures its own tools.
Do not install Cursor plugins or extra AI agents from this repository.

## Frappe development

Use official Frappe skills when they are available:

- `frappe-app-dev` — DocTypes, hooks, whitelist, ORM, tests, bench
- `frappe-ui` — only if you build a Vue SPA. Do not apply it to Desk JS.
- `quality-code-review` — review a diff for correctness and security
- `technical-writing` — README, CHANGELOG, commit, and PR prose
- `code-style` — file and function shape when you edit code

If those skills are not installed, follow the same order: reuse Frappe hooks,
do not edit core, keep changes small, write tests on a non-production site.

## Security review

Recheck these files before any change that touches telephony or auth:

- `integrations/navatel/webhook.py`
- `integrations/navatel/router.py`
- `integrations/navatel/api.py`
- `integrations/navatel/selfservice.py`
- `integrations/navatel/client.py`
- `integrations/navatel/permissions.py`
- `integrations/navatel/crm_timeline.py`
- `integrations/navatel/notify.py`
- `AGENTS.md` section «Security invariants»

## Tests and tools

Required:

- `bench --site <test-site> run-tests --app smartprocess_navatel`
- Node.js for the two JS harnesses

Optional offline scanners (isolated temp env only):

- Bandit
- pip-audit
- Gitleaks or an equivalent secret scan

Do not install scanners into the shared ERPNext backend.

## Documents to read first

1. `AGENTS.md`
2. `docs/HANDOFF.md`
3. `docs/SECURITY_REVIEW.md`
4. `docs/PRODUCTION_CHECKLIST.md`
5. `docs/DEPLOYMENT.md`

## Production checks that remain

- Prove Navatel still POSTs to the Ubuntu public webhook URL.
- Prove one inbound mapped-user call writes one Call Log and one popup.
- Prove one outbound Click-to-Dial produces a webhook. If it does not, leave
  CDR reconciliation off.
- Do not delete historical unanswered calls without evidence.
- Rotate webhook key and REST token if either may have leaked on an old host.
