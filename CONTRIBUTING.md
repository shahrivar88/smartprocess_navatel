# Contributing

The project is **pre-release and unlicensed**. Do not open a public pull request or send
code until the license decision and contributor terms are recorded in
[docs/development.md](docs/development.md). Until then, contributions cannot be accepted.

## Ground rules

- Do not edit Frappe, ERPNext or CRM core. Use hooks, Custom Fields and overrides.
- Do not hard-code a host, domain, port, site name, container name or path.
- Do not put credentials, real phone numbers or customer data in code, tests or docs.
- Keep a change focused: one intent per pull request, one logical commit per step.
- Match the existing Persian UI vocabulary and the English documentation style.

## Workflow

1. Branch from the current development branch.
2. Make the smallest change that solves the problem.
3. Run the checks below.
4. Update `CHANGELOG.md` and the affected document.
5. Open a pull request with the template.

## Checks

```bash
ruff check .
python -m compileall -q smartprocess_navatel

NODE_PATH="$HOME/smartprocess-dev/.js-tools/node_modules" \
  node smartprocess_navatel/tests/js/notice_lifecycle.mjs
node smartprocess_navatel/tests/js/notice_layout.mjs
node smartprocess_navatel/tests/js/dialer_layout.mjs
node smartprocess_navatel/tests/js/overlay_layout.mjs
node smartprocess_navatel/tests/js/portability_guard.mjs
```

Python tests need a disposable site:

```bash
bench --site <test-site> run-tests --app smartprocess_navatel
```

Never run them against a site with real data.

## Documentation

- User-facing docs live in `docs/` and are written in English; `README.fa.md` is the
  Persian overview.
- Describe what the code actually does. Mark anything not verified as
  **Untested** / **Code Verified**, never as Tested.
- Never add a screenshot or log that contains a key, a token, a real phone number or a
  customer name.

## Commit style

Conventional prefixes: `feat:`, `fix:`, `docs:`, `test:`, `chore:`. The subject describes
the change, not the process. Keep formatting-only changes in their own commit.
