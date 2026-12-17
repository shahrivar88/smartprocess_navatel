## What changed

<!-- One paragraph. What behaviour is different, and why. -->

## Scope

- [ ] App code only; no Frappe/ERPNext/CRM core edit
- [ ] No hard-coded host, domain, port, site name, container name or path
- [ ] No credentials, real phone numbers or customer data added
- [ ] Documentation updated (`docs/` and, if user-facing, `README.fa.md`)
- [ ] `CHANGELOG.md` updated

## Verification

```text
ruff check .                         -> 
ruff format --check .                -> 
node .../notice_lifecycle.mjs        -> 
node .../notice_layout.mjs           -> 
node .../dialer_layout.mjs           -> 
node .../overlay_layout.mjs          -> 
node .../portability_guard.mjs       -> 
```

Python suite: not run / run on a disposable site (which?):

## Screenshots

<!-- Before/after for UI changes. Redact names, numbers and credentials. -->

## Risk and rollback

<!-- What can break? How is it reverted? -->
