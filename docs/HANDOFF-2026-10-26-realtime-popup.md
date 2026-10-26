# Handoff — Navatel incoming-call popup and realtime (PRE)

Date: 2026-10-26 (Tehran +03:30)
Server: PRE `192.168.3.14`, SSH alias `smartprocess-admin` (Linux user `smartprocess-pre`)
Site: `erp.local`, public `https://erp.smartprocess.co`
Scope: PRE only. **Production is a separate server and was never contacted.**

This document is for the OpenCode agent taking over development on PRE. It records only
verified findings. Where something is a proposal, it is marked as such.

---

## 1. Executive summary

The incoming-call popup does not appear in **either** Frappe CRM or ERPNext Desk. This is
**not** an app rendering bug and **not** a namespace bug.

The realtime socket is rejected by Frappe's realtime server with:

```
connect_error: Invalid origin
```

Cause: the frontend nginx template sends `Origin: https://erp.local` while passing
`Host: erp.smartprocess.co` for `/socket.io`. `realtime/middlewares/authenticate.js`
compares the two hostnames and refuses the connection. Because both shells use the same
socket path, no popup can ever arrive in either shell.

A second, independent blocker: after the origin check passes, authentication calls back
to the web server using the request `Origin`. From inside the `websocket` container the
public domain is unreachable (HTTP `000`), while `http://backend:8000` answers `200`.
Unless `webserver_host` + `webserver_port` are set, authentication fails anyway.

The webhook, user mapping, `frappe.publish_realtime`, Redis publish, call-log write and
CRM notification are all verified healthy.

---

## 2. Verified runtime evidence

Browser session: Playwright Chromium, logged in as `shahrivar88@gmail.com` (the second
mapped user; the calls below were routed to `babak.azizi2015@gmail.com`).

CRM shell (`https://erp.smartprocess.co/crm/leads/view/list`):

| Probe | Result |
| --- | --- |
| `window.NavatelShell` | `"crm"` |
| `window.site_name` | `"erp.local"` |
| `window.sitename` | `null` |
| `window.frappe.boot` | absent (empty `frappe` object exists, no `realtime`, no `call`) |
| `typeof window.NavatelPhoneNotice` | `function` |
| `typeof window.NavatelCall` | `object` |
| assets loaded | `jssip-3.13.8.min.js`, `navatel_softphone.js`, `navatel_call_actions.js`, `navatel_dialer.js` |
| manual `NavatelPhoneNotice({mode:'ip_phone',event_type:'ringing',...})` | **element `#navatel-phone-notice` rendered** |
| socket probe to `location.origin + "/" + window.site_name` | **`connect_error: Invalid origin`** |
| console | WebSocket closed before established (CRM client and socket.io client) |

Server side:

- Webhook events exist for the 16:47 and 16:49 calls; `resolved_user` correct.
- `CRM Notification` rows were created at ring time.
- A synthetic publish produced this exact Redis message:

```json
{"event":"navatel_phone_notice",
 "message":{"event_type":"ringing","mode":"ip_phone"},
 "namespace":"erp.local",
 "room":"user:babak.azizi2015@gmail.com"}
```

Conclusion: the chain webhook → mapping → publish → Redis is correct. The break is
between Redis and the browser, inside realtime authentication.

---

## 3. Root cause detail

Template: `frappe_docker/overrides/nginx/frappe.conf.template` (bind-mounted into the
frontend container at `/templates/nginx/frappe.conf.template`; the entrypoint renders
`/etc/nginx/conf.d/frappe.conf` from it at container start).

```nginx
location /socket.io {
    ...
    proxy_set_header X-Frappe-Site-Name ${FRAPPE_SITE_NAME_HEADER};   # erp.local
    proxy_set_header Origin $proxy_x_forwarded_proto://${FRAPPE_SITE_NAME_HEADER};
    proxy_set_header Host $host;                                      # erp.smartprocess.co
    ...
}
```

Realtime server (`apps/frappe/realtime/middlewares/authenticate.js`):

```js
if (get_hostname(socket.request.headers.host) != get_hostname(socket.request.headers.origin))
    next(new Error("Invalid origin"));
```

`get_hostname()` strips scheme and port. `erp.smartprocess.co` ≠ `erp.local` → rejected.

Authentication then calls `frappe.realtime.get_user_info` through `get_url()`
(`apps/frappe/realtime/utils.js`):

```js
if (conf.webserver_host && conf.webserver_port) { /* use that host:port */ }
else { /* use socket.request.headers.origin */ }
```

Measured from the `websocket` container:

- `https://erp.smartprocess.co/api/method/ping` → `000` (not reachable)
- `http://backend:8000/api/method/ping` with `X-Frappe-Site-Name: erp.local` → `200`

`webserver_host` / `webserver_port` are read only by `realtime/utils.js`. A grep of the
Python code base finds them only in `frappe/tests/test_realtime_py.py`.

---

## 4. Deployment state (as of this handoff)

| Item | State |
| --- | --- |
| Image | `smartprocess-erpnext-ai:v16.52.1-persian1.2.2-navatel1.1.1-crmfix1` (`sha256:8f49ed21…`) |
| Services | 6 app services on `crmfix1`; `db` (mariadb:11.8) healthy; redis containers unchanged |
| Restarts after config edits | **none** |
| Live nginx (`/etc/nginx/conf.d/frappe.conf` in frontend) | still `Origin $proxy_x_forwarded_proto://erp.local` (old value) |
| Site health | `ping` → `pong`; webhook `GET` → 405, `POST` without key → 401 |

The running stack is therefore **functionally unchanged** by the pending config edits.

---

## 5. Changes already made

### 5.1 App code (built and deployed as `crmfix1`)

Local clone: `C:\Users\shahr\smartprocess_navatel`, branch `fix/crm-realtime-namespace`
(not pushed). Files:

- `smartprocess_navatel/public/js/navatel_call_actions.js` — resolves the socket site name
  from `frappe.boot.sitename`, then `window.site_name`, then `window.sitename`, and throws
  when empty (instead of joining namespace `/`).
- `smartprocess_navatel/tests/js/notice_lifecycle.mjs` — two new scenarios covering a CRM
  shell without `window.frappe`, and the empty-site-name case.
- `CHANGELOG.md` — entry under “Unreleased”.

**Important:** this change is harmless but **not the fix** for this environment.
`window.site_name` is `erp.local` in the CRM shell, so the old code already used the
correct namespace. Keep or revert later; it does not affect the remaining bug.

PRE source copy: `/home/smartprocess-pre/erpnext/frappe_docker/custom_apps/smartprocess_navatel`
(not a git repository; synced from the clone above).

### 5.2 nginx template (file edited, NOT active)

`frappe_docker/overrides/nginx/frappe.conf.template`, line 44:

```diff
- proxy_set_header Origin $proxy_x_forwarded_proto://${FRAPPE_SITE_NAME_HEADER};
+ proxy_set_header Origin $proxy_x_forwarded_proto://$host;
```

No container was restarted, so the live config still has the old value.

### 5.3 `common_site_config.json` (PARTIAL, NOT active)

`webserver_host` was written as `backend`. `webserver_port` was **not** written (the
command sequence was interrupted). Current keys:

```json
{"webserver_host": "backend", "webserver_port": null, "socketio_port": 9000}
```

`get_url()` needs **both** keys, so this partial state is inert today. It is still a
hazard: see section 7.

---

## 6. Proposed changes (NOT applied)

Complete the same fix deliberately, then restart only what is necessary:

1. Set the missing key:
   `bench set-config -g webserver_port 8000` (inside `smartprocess-erpnext-backend-1`).
2. Keep the template edit from 5.2 (Origin = `$proxy_x_forwarded_proto://$host`).
   This preserves the same-origin check: the browser's `Host` and `Origin` must still
   match; the site is resolved separately from `X-Frappe-Site-Name: erp.local`.
3. Restart **only** `frontend` and `websocket`, always with the project name:

```bash
cd /home/smartprocess-pre/erpnext/frappe_docker
sudo -n docker compose -p smartprocess-erpnext \
  -f compose.production.yaml -f overrides/compose.smartprocess-ai.yaml \
  restart frontend websocket
```

4. Verify in order:
   a. Browser probe socket → `connect` (no `Invalid origin`).
   b. Synthetic publish to the logged-in user → popup appears.
   c. One real inbound call → popup appears.

Synthetic publish used during diagnosis:

```bash
sudo -n docker exec -i smartprocess-erpnext-backend-1 bench --site erp.local \
  execute frappe.publish_realtime --kwargs '{"event":"navatel_phone_notice","message":{"mode":"ip_phone","event_type":"ringing","party_label":"تست","party_number":"0912"},"user":"<mapped-user-email>"}'
```

---

## 7. Hazard in the current half-applied state

If `frontend` is restarted **without** completing section 6:

- nginx starts sending `Origin: https://<public-host>`, matching `Host`.
- `get_url()` still uses that Origin, because `webserver_port` is missing.
- The websocket container cannot reach the public host (`000`), so authentication fails
  with a *different* error.

**Therefore: before any restart, either complete section 6 or revert section 5.2/5.3.**

---

## 8. Backups and rollback

| What | Where |
| --- | --- |
| App source + Dockerfile + compose override | `/home/smartprocess-pre/erpnext/backups/navatel-crmfix-20261026-162922/` |
| Site DB + files (pre-deploy) | `sites/erp.local/private/backups/20261026_162924-*` |
| nginx template (pre-edit) | `/home/smartprocess-pre/erpnext/backups/navatel-realtime-20261026-175528/frappe.conf.template` |
| `common_site_config.json` (pre-edit) | same folder, `common_site_config.json` |
| Live nginx config snapshot | same folder, `frappe.conf.generated` |

Rollback steps:

- Template: copy the backup over `overrides/nginx/frappe.conf.template`, then restart
  `frontend` (with `-p smartprocess-erpnext`).
- Config: copy the backup into the backend container at
  `/home/frappe/frappe-bench/sites/common_site_config.json`, then restart `websocket`
  (with `-p smartprocess-erpnext`).
- App image: change the single image line in
  `overrides/compose.smartprocess-ai.yaml` back to `...-navatel1.1.1`, then
  `docker compose -p smartprocess-erpnext ... up -d`. The old image
  `sha256:92db2934…` is untouched.
- Database: restore the 2026-10-26 16:29 backup only if a migration damaged data. None of
  the current changes touch the database.

**Compose pitfall:** `.env` has no `COMPOSE_PROJECT_NAME`. Running `docker compose`
without `-p smartprocess-erpnext` derives the project name from the directory
(`frappe_docker`) and creates a parallel stack on the same volumes. This happened once on
2026-10-26 and produced a second MariaDB on the live data volume; it was stopped and
removed.

---

## 9. Tests

| Test | Result |
| --- | --- |
| `node smartprocess_navatel/tests/js/notice_lifecycle.mjs` (with `crmfix1` code) | 28/28 passed |
| Same harness against the pre-fix JS (negative control) | 26/28 — the two new CRM scenarios fail |
| `node smartprocess_navatel/tests/js/scope_checkboxes.mjs` | 11/11 passed |
| Python suite (`bench run-tests`) | **not run** (writes data; needs `allow_tests` on a test site) |
| Browser: manual popup invocation in CRM | passed — popup rendered |
| Browser: socket connect | **failed** — `Invalid origin` |
| Real inbound calls at 16:47 and 16:49 (2026-10-26) | webhook + Call Log + CRM Notification OK; popup missing |

Historical baseline (2026-10-25, Windows review host): 408 Python tests OK, 3 skipped
(`tldextract` gap), JS harnesses 26 + 11 passed.

---

## 10. Open app issues (not investigated — do not lose them)

1. **Dialer window cannot be minimized** (کوچک‌سازی پنجرهٔ شماره‌گیر کار نمی‌کند).
2. **Dialer height jumps** while a number is being typed
   (پرش ارتفاع هنگام وارد کردن شماره).

Both are UI-only and unrelated to realtime. Likely files:
`smartprocess_navatel/public/js/navatel_dialer.js` and its CSS/template. No investigation
has been done and no fix should be assumed.

---

## 11. Access and command reference (PRE only)

- `ssh smartprocess-admin` (key auth). `smartprocess-dev` cannot read the project and has
  no Docker access.
- Docker needs sudo: a drop-in `/etc/sudoers.d/smartprocess-pre-docker` grants
  `NOPASSWD` for `/usr/bin/docker`. Root-equivalent on PRE; project use only.
- `bench` exists only inside the containers:
  `sudo -n docker exec -i smartprocess-erpnext-backend-1 bench --site erp.local <cmd>`.
- Services run with the project name `smartprocess-erpnext` (nine services total).
- The app is baked into the image; there is no bind mount of the app source. Any code
  change needs a new image tag, a one-line override change and `up -d`.

---

## 12. Suggested next steps for OpenCode

1. Read this document, `custom_apps/smartprocess_navatel/AGENTS.md` and the project
   `CLAUDE.md`.
2. Decide section 7 first: complete (section 6) or revert (section 8) **before any
   restart**.
3. Apply the complete realtime fix and verify the three checks in section 6.4.
4. Only after a real call shows the popup, treat the issue as closed.
5. Then pick up the two dialer UI issues in section 10.
