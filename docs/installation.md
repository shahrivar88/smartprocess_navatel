# Installation

This app is a standard Frappe app. It does not patch Frappe, ERPNext or CRM core, and it
does not require a front-end build step.

## Prerequisites

| Requirement | Notes |
| --- | --- |
| Frappe Framework | v16. The app is developed and run against v16 hooks and APIs. |
| Frappe CRM | **Required.** `hooks.py` declares `required_apps = ["frappe", "crm"]`. |
| ERPNext | Optional. Needed only for party forms and the Desk workspace. |
| Python | `>=3.14`, as declared in `pyproject.toml`. |
| Database | MariaDB, as used by the supported Frappe versions. |
| HTTPS | Required for the browser phone (WebRTC needs a secure context). |
| Navatel account | API base URL, API token, tenant, webhook key, extensions. |

A site that does not have CRM cannot install this app. See
[compatibility.md](compatibility.md).

## Bench install

```bash
cd frappe-bench
bench get-app https://github.com/<owner>/smartprocess_navatel --branch <tag>
bench --site <site> install-app smartprocess_navatel
bench --site <site> migrate
bench --site <site> clear-cache
```

`after_install` reloads this app's DocTypes, adds the CRM Call Log party fields, syncs the
Navatel sidebar and CRM form scripts, and reports any field that is missing from the
database. It does not call the PBX.

If Gunicorn runs with `--preload`, restart the backend after `migrate`.

## Docker install

The app must be inside the image, not fetched into a running container. In a Docker build based on the official Frappe image, copy the app into `apps/` and include it in the app list:

```dockerfile
COPY --chown=frappe:frappe custom_apps/smartprocess_navatel /home/frappe/frappe-bench/apps/smartprocess_navatel
```

Then install it on the site once:

```bash
docker compose exec backend bench --site <site> install-app smartprocess_navatel
docker compose exec backend bench --site <site> migrate
```

The Compose project name, service names, volumes and image are deployment decisions and
belong to the host, not to this app. See [deployment.md](deployment.md).

## First configuration

1. Open **Navatel Settings** (`/app/navatel-settings`).
2. Set `api_base_url`, `api_token`, `tenant`, and `default_country_code`.
3. Set `crm_base_url` to the public HTTPS origin of the site. The generated
   `webhook_public_url` must be reachable by the PBX.
4. Enable the webhook and choose its authentication mode, then copy the key into the PBX.
5. Enable SIP/WebRTC only if you intend to use the browser phone.
6. Create one **Navatel User Mapping** per employee (extension, SIP credentials,
   `device_mode`, one default outgoing number).
7. Use the inline **تست / بررسی** buttons to check API, authentication, CDR, missed calls,
   webhook, SIP and WebRTC.
8. Register the webhook endpoints in the PBX. See [webhooks.md](webhooks.md).
9. Place one test call and confirm the Call Log, the popup and, if enabled, the recording.

## Upgrade

```bash
bench --site <site> migrate
bench --site <site> clear-cache
```

No data patch is required for 1.1.4. Settings, mappings, webhook events and CRM Call Logs
stay in place.

## Uninstall

```bash
bench --site <site> uninstall-app smartprocess_navatel
```

`before_uninstall` keeps `CRM Call Log` rows: they are CRM data. App-owned DocTypes are
removed with the app.

## What installation does not do

- It does not edit nginx, `common_site_config.json` or any reverse proxy.
- It does not create a site, a bench, a Docker stack or a volume.
- It does not contact Navatel during install or migrate.
- It does not install `frappe/telephony` or replace Twilio/Exotel.

Realtime needs one host-side configuration step; see [realtime.md](realtime.md).
