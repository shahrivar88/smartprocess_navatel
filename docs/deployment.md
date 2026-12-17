# Deployment

Install this app on a compatible Frappe bench. Do not edit Frappe, ERPNext or CRM core.

## Requirements

- Frappe v16
- Frappe CRM 1.85.1 or a compatible 1.8x build
- ERPNext v16 if Desk party forms are used
- Python 3.14, as declared in `pyproject.toml`
- A public HTTPS hostname that can reach the Frappe site
- A Navatel tenant, REST token, webhook key and user extensions

Installation-specific values come from `Navatel Settings` and `Navatel User Mapping`.
Do not hardcode a company domain, IP, tenant, extension or credential in the app.

For the full install and first-run flow see [installation.md](installation.md). For
configuration see [configuration.md](configuration.md).

## Install

```bash
bench get-app <repository-url> --branch <tag>
bench --site <site> install-app smartprocess_navatel
bench --site <site> migrate
bench --site <site> clear-cache
```

Restart the backend after migrate if Gunicorn runs with `--preload`.

## Upgrade

```bash
bench --site <site> migrate
bench --site <site> clear-cache
```

`after_migrate` syncs CRM Form Scripts and the Navatel sidebar. Existing Settings,
mappings, Webhook Events and CRM Call Logs stay in place.

No new data patch is required for 1.1.5. The UI, realtime and whitelist changes are
code-only; settings, mappings and CRM Call Logs stay in place.

## Required Navatel Settings

Fill these before live calls:

1. `enabled`
2. `api_base_url`, `api_token`, `tenant`
3. `admin_phone` for Click-to-Dial
4. `webhook_enabled`, `webhook_api_key`, `webhook_auth_mode`
5. `crm_base_url` — the public HTTPS origin, for example `https://crm.example.com`
6. `default_country_code`

`webhook_public_url` is derived as `{crm_base_url}/api/navatel/Voip/Call/`.

## Navatel panel

Set the provider callback to the public CRM origin, not an internal hostname.

- `POST https://<public-host>/api/navatel/Voip/Call/`
- `POST https://<public-host>/api/navatel/Voip/Answer/`
- `POST https://<public-host>/api/navatel/Voip/EndCall/`

Send the same ApiKey that is stored in Settings. Confirm the provider delivery log
after a test call. A `GET /api/method/ping` 200 does not prove the webhook.

## Reverse proxy

Route the public host to the Frappe frontend. Preserve `POST` and the `ApiKey` header.
Set `X-Frappe-Site-Name` to the site that has this app installed.

## Realtime (socket.io) behind a reverse proxy

The popup and every live call event travel over socket.io. Two independent settings must be
right, or the browser connects and the server refuses it.

1. **`/socket.io` must send a matching `Host` and `Origin`.** Frappe's realtime server
   compares their hostnames (`realtime/middlewares/authenticate.js`). The frontend template
   therefore derives `Origin` from the request host:

   ```nginx
   proxy_set_header Host $host;
   proxy_set_header Origin $proxy_x_forwarded_proto://$host;
   proxy_set_header X-Frappe-Site-Name <site-name>;
   ```

   Hard-coding the site name (for example `//<site-name>`) makes `Origin` differ from the
   public `Host` and produces `connect_error: Invalid origin`.

2. **Realtime authentication must be able to call the app server.** When both keys exist,
   `realtime/utils.js` uses them instead of the request `Origin`:

   ```bash
   bench set-config -g webserver_host backend
   bench set-config -g webserver_port 8000
   ```

   Set **both**. With only one key, `get_url()` silently falls back to the public origin,
   which a container may not reach. Requests keep `X-Frappe-Site-Name`, so the site is still
   resolved correctly.

Verification:

```bash
# Origin visible to the browser must be the public origin, not the site name
curl -sD- -o /dev/null -H 'Origin: https://<public-host>' \
  https://<public-host>/socket.io/?EIO=4\&transport=polling | grep -i allow-origin

# The socket namespace must answer with 40 (connected), not 44 (error)
```

Restart `frontend` after changing the template and `websocket` after changing the two keys.
Neither change touches the database.

## User mapping

Create one `Navatel User Mapping` per employee: extension, optional SIP username,
`device_mode` (`تلفن IP` or `کامپیوتر / WebRTC`), and one default outgoing row.

## Uninstall

```bash
bench --site <site> uninstall-app smartprocess_navatel
```

`before_uninstall` keeps `CRM Call Log` rows. App-owned DocTypes are removed with the
app.

## Rollback

1. Check out the previous tag (`v1.1.0` or the last known-good commit).
2. Run `bench --site <site> migrate` and `clear-cache`.
3. Restart the backend.
4. Leave `cdr_reconciliation_enabled` off unless the new join is in that revision.

Do not restore a database backup only to roll back this app. Call history is CRM data.
