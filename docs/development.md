# Development

## Repository layout

```
smartprocess_navatel/
├── smartprocess_navatel/          app package
│   ├── hooks.py                   hooks and asset loading
│   ├── overrides.py               CRM Call Log override
│   ├── install.py                 after_install / before_uninstall
│   ├── integrations/navatel/      API, webhook, realtime, phonebook, SIP
│   ├── navatel/doctype/           DocTypes and workspace
│   ├── public/js/                 browser phone, popup, dialer
│   ├── patches/                   data patches
│   └── tests/                     Python tests and JS harnesses
├── docs/                          user and developer documentation
├── .github/                       issue/PR templates and CI
├── AGENTS.md                      rules for coding agents
├── README.md / README.fa.md
└── pyproject.toml
```

## Rules

- Do not edit Frappe, ERPNext or CRM core. Use hooks, Custom Fields, overrides and
  `before_request`.
- Do not create a site, a bench, a Docker stack or a volume from the app.
- Do not add a hard-coded domain, host, port, site name or container name.
- Do not put credentials, real phone numbers or customer data in code, tests or docs.
- Keep one behaviour change per commit.

## Tests

### JavaScript (no Frappe required)

```bash
npm install --no-save playwright
npx playwright install chromium
node smartprocess_navatel/tests/js/notice_lifecycle.mjs
node smartprocess_navatel/tests/js/scope_checkboxes.mjs
node smartprocess_navatel/tests/js/dialer_layout.mjs
node smartprocess_navatel/tests/js/notice_layout.mjs
node smartprocess_navatel/tests/js/overlay_layout.mjs
node smartprocess_navatel/tests/js/portability_guard.mjs
```

`notice_lifecycle` and `scope_checkboxes` run the real files against a tiny fake DOM.
`dialer_layout`, `notice_layout` and `overlay_layout` use Playwright and need Chromium.
`portability_guard` is dependency-free and fails on private environment strings or private
docs in the tree.

### Python

```bash
ruff check .
python -m compileall -q smartprocess_navatel
bandit -q -r smartprocess_navatel -x tests
```

The Python suite imports `frappe` and writes data. Run it only on a disposable site:

```bash
bench --site <test-site> run-tests --app smartprocess_navatel
```

Never run it against a site with real data. In the current release the suite was **not**
run (no disposable site was available); this is recorded in the release report.

### Security scans

```bash
gitleaks dir . --redact --no-banner
semgrep scan --config <rules> --metrics off .
```

## Release checklist

Do not call a release public until every item is done:

- [ ] License selected, `LICENSE` added, `app_license` updated, contributor terms decided.
- [ ] `pyproject.toml` version and `smartprocess_navatel.__version__` match.
- [ ] `CHANGELOG.md` has a dated section.
- [ ] JS harnesses pass; Python suite passed on a disposable site.
- [ ] Gitleaks, Semgrep, Bandit and Ruff are clean or have documented findings.
- [ ] No private infrastructure, hostnames, IPs, paths, accounts or docs in the tree or in
      the branch history that will be published.
- [ ] Docs match the code (settings, endpoints, versions).
- [ ] A real IP-phone call and a real WebRTC call were accepted on a staging site.
- [ ] CI is green on the release branch.
- [ ] A clean image (if one is published) contains no private documentation.
- [ ] Tag created locally; publishing is a separate, explicit decision.

## License decision (open)

`app_license` is `UNLICENSED` and no `LICENSE` file is included. Do not choose a license
without the owner and legal review. The dependency licenses constrain the options:

| Dependency | License |
| --- | --- |
| Frappe Framework | MIT |
| ERPNext | GPL-3.0 |
| Frappe CRM | AGPL-3.0 |
| JsSIP (vendored) | MIT |
| Navatel API | Vendor terms, not code distributed here |

This app imports CRM modules and subclasses `CRM Call Log` from an AGPL-3.0 application,
and runs on ERPNext (GPL-3.0). A permissive MIT release is therefore a legal question, not
a formatting choice. The conservative options are GPL-3.0 (compatible with ERPNext) or
AGPL-3.0 (matches CRM). Record the decision together with the contributor terms.

## Current blockers

See the release report in the private knowledge base. In short: license not selected,
Python suite not run, real WebRTC call not accepted, and the imported Git history contains
private handoff documents. The latter means a public release must start from a clean
history (an orphan/squashed snapshot), not from the current branch.
