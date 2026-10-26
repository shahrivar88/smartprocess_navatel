# Compatibility

Tested means it was run on the private staging stack. Code Verified means the behaviour is
covered by a test or a direct code path, but not by a live environment of that shape.
Documented means only the procedure exists. Unsupported means it will not work and no fix
is planned in this release.

## Versions

| Component | Version used | Support |
| --- | --- | --- |
| Frappe Framework | 16.53.0 | v16 only. Older majors are Untested. |
| ERPNext | 16.52.1 | v16 only. Optional at runtime. |
| Frappe CRM | 1.89.1 | **Required.** |
| Python | 3.14 | `pyproject.toml` requires `>=3.14`. |
| MariaDB | 11.8 | The version used by the supported Frappe stack. |
| Node.js | none at runtime | Only for the JavaScript test harnesses. |
| JsSIP | 3.13.8 (vendored, MIT) | Pinned in the file name. |

The app declares `required_apps = ["frappe", "crm"]`. A site without CRM cannot install
it. Do not assume ERPNext is required: the app avoids importing ERPNext at module load, and
the Desk party forms are optional.

## Scenarios

| Scenario | Status | Notes |
| --- | --- | --- |
| Standard bench install | Code Verified | Standard hooks; no bench-specific code. Not installed on a fresh public bench in this phase. |
| Standard Docker install | Tested | Private staging stack, Frappe/ERPNext/CRM containers. |
| Site name equals public host | Tested | Same-origin socket, no extra configuration. |
| Site name differs from public host | Tested | Requires the proxy rules in [realtime.md](realtime.md). |
| HTTPS reverse proxy | Tested | Public HTTPS origin in front of the app. |
| CRM installed | Tested | Popup in the CRM shell, Call Log timeline. |
| CRM not installed | Unsupported | `required_apps` blocks installation; the app owns CRM Call Log extensions. |
| Multiple sites on one bench | Code Verified | Namespace is the site name; rooms are per user. No multi-site run in this phase. |
| User without a Navatel mapping | Code Verified | Surfaces report the missing mapping; no fallback to another employee. |
| Realtime connection lost | Code Verified | Client retries; popup is skipped, Call Log and notification remain. |
| Socket reconnect | Code Verified | Listener is registered once; reconnect does not duplicate it. |
| Real inbound call, IP-phone mode | Tested | Popup, Call Log, timeline, notification. |
| Real inbound call, WebRTC mode | **Untested** | Markup, styles and command handlers are verified; a real SIP call is the remaining acceptance step. |
| Real outbound call (click-to-dial / softphone) | Tested (IP) / Untested (WebRTC) | Click-to-dial was used against the PBX; a real WebRTC call was not. |
| Recording download | Tested (shape) / Untested (live) | Endpoint validation and permissions are covered; a real recording download was not. |
| Dark mode / RTL / mobile layout | Tested | Browser tests on the call surfaces. |
| Migration from 1.1.3 | Tested | No schema or patch change in 1.1.5. |
| Uninstall | Code Verified | Keeps CRM Call Logs. |

## Browser support

The call surfaces use standard DOM, CSS custom properties, `color-mix()` and
`BroadcastChannel`. A current Chromium-based browser or Firefox is expected; older browsers
without `color-mix()` fall back to the defined colours. Safari is Code Verified only.

## What would need work for wider support

- Frappe v15: untested; hooks and CRM internals differ.
- Python below 3.14: untested; relax `requires-python` only after a full test run.
- A site without CRM: would require making CRM optional, which is a larger change than a
  patch. Tracked as a future enhancement, not claimed here.
- Multi-tenant isolation beyond one site per namespace: not implemented.
