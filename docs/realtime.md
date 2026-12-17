# Realtime

The popup and every live call update arrive over Frappe's realtime channel. The app does
not run its own socket server and does not open a port.

## Events

| Event | Audience | Purpose |
| --- | --- | --- |
| `navatel_incoming_call` | one mapped user | Opens the interactive SIP popup. |
| `navatel_call_update` | the same user | Answer/hangup updates for a popup already on screen. |
| `navatel_phone_notice` | one mapped user | Informational popup for a call handled on an IP desk phone. |
| `navatel_settings_changed` | everyone in the site | Tells open tabs to re-read `Navatel Settings`. It carries no data. |

Server-side publishes use `frappe.publish_realtime(event, message=..., user=<email>,
after_commit=True)`. `user=` puts the message in that user's private room, so another user
never receives another employee's call. The server decides the target from the
`Navatel User Mapping`, never from the caller-supplied number.

## Client connection

- **Desk**: the app uses `frappe.realtime` and waits until Frappe has built its socket
  before registering a listener. Registering earlier is silently dropped by Frappe.
- **Frappe CRM**: the CRM shell has no `frappe` object. The app loads Frappe's own
  `/socket.io/socket.io.js`, then connects to `window.location.origin + "/" + <site-name>`
  with `withCredentials: true`. Only the `on` surface it needs is wrapped; the rest of
  `frappe.realtime` is not re-implemented.
- The **site name** comes from `frappe.boot.sitename`, then `window.site_name`, then
  `window.sitename`. It is never derived from the address bar: a public host and the site
  name may differ, and the server rejects a namespace that is not the site name.
- No origin, host, port or domain is hard-coded. The socket uses the origin that served the
  page.
- A listener is registered once per document and retried only until a real socket accepts
  it, so a reconnect cannot create a second popup handler.

## Reverse proxy requirements

These belong to the Frappe host, not to the app. The app never edits nginx or site config.

1. `/socket.io` must be proxied to Frappe's realtime service with the **same `Host` and
   `Origin` hostnames**. Frappe's realtime middleware compares them and refuses a
   mismatch with `connect_error: Invalid origin`.
2. The request must carry `X-Frappe-Site-Name: <site-name>`. A reverse proxy that already
   serves one site usually sets this.
3. If realtime authentication cannot reach the public origin from inside the websocket
   container, set **both** `webserver_host` and `webserver_port` in
   `common_site_config.json` so `get_url()` calls the app server directly. With only one
   of the two keys, Frappe silently falls back to the public origin.

Example for a host whose internal site name differs from the public hostname:

```nginx
location /socket.io {
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    # Same hostname as Host. Never hard-code a site name here.
    proxy_set_header Origin $proxy_x_forwarded_proto://$host;
    proxy_set_header X-Frappe-Site-Name <site-name>;
    proxy_pass http://<realtime-upstream>;
}
```

```bash
bench --site <site> set-config -g webserver_host <app-host>
bench --site <site> set-config -g webserver_port <app-port>
```

Both `set-config` commands are optional; they are needed only for the loopback case above.

## Verification

From a machine that can reach the site:

```bash
# The browser must see the public origin, not the internal site name.
curl -sD- -o /dev/null -H 'Origin: https://<public-host>' \
  https://<public-host>/socket.io/?EIO=4\&transport=polling | grep -i allow-origin
```

A socket that joins the namespace answers `40/<site-name>,{"sid":"..."}`. A refusal is
`44/<site-name>,{"message":"Invalid origin"}` or `Invalid namespace`.

## Multi-site

The namespace is the site name and Frappe's realtime service is per site, so two sites on
one bench do not share rooms. This is **Code Verified**; no multi-site test was run on the
staging host.

## When realtime is unavailable

The app degrades: no popup, but the CRM notification row and the Call Log are still
written. The client retries the socket connection. A tab that loses the network for a
minute keeps trying instead of losing the next call for the day.
