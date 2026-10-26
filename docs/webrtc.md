# WebRTC browser phone

The browser phone is optional. It shares the same call records and popup as the IP-phone
path; it only changes who owns the SIP session.

## How a user is routed

`Navatel User Mapping.device_mode` decides:

| `device_mode` | Behaviour |
| --- | --- |
| `تلفن IP` | The desk phone rings. The browser must **not** register; it shows an informational popup. |
| `کامپیوتر / WebRTC` | The browser registers and shows the interactive popup with **پاسخ** and **رد تماس**. |

The server picks the path from the mapping, not from the browser. A browser in IP-phone
mode cannot accidentally register, and a WebRTC user never gets a desk-phone-only popup.

## Requirements

- Frappe `sip_enabled` and `webrtc_enabled` on.
- A WSS endpoint (`websocket_url`, `websocket_port`) reachable from the browser.
- Per-user `sip_username` / `sip_password`, or the shared fallback in settings.
- A valid certificate on the WSS endpoint. Browsers refuse mixed content and most refuse
  a self-signed certificate without an exception.
- HTTPS for the Frappe site itself; `getUserMedia` is unavailable on plain HTTP.
- Microphone permission granted by the user.
- `ice_stun_server` and, for restrictive networks, `turn_server` / `turn_username` /
  `turn_password`.

## Registration and tabs

The app owns one JsSIP user agent per **browser document**. A second copy of the script
does not build a second phone. Tabs coordinate through `BroadcastChannel`: the tab that
holds the session answers, rejects, mutes and hangs up, and other tabs show a mirrored
popup with a link to that tab.

A mode change in settings is re-read; a change that arrives while a call is active is
applied after the call ends, and the popup says so.

## Codec and transport

`webrtc_preferred_codec` selects `g711 ulaw`, `G711 a-law` or `opus`. `dtmf_mode` is the
DTMF signalling the PBX expects. `use_srtp` enables SRTP when the PBX offers it.
`nat_enabled` and the outbound proxy fields are passed to the SIP stack.

The vendored client is JsSIP 3.13.8 (MIT), loaded from
`public/js/vendor/jssip-3.13.8.min.js`. There is no bundler and no npm dependency at
runtime.

## Browser permissions and audio

Autoplay policies can block the remote audio until the user interacts with the page. The
popup reports this and asks for a click instead of failing silently. The microphone is
requested when a call is answered, not on page load.

## What the app does not do

- It does not terminate SIP or media; the PBX does.
- It does not proxy media through Frappe.
- It does not manage PBX extensions or create SIP accounts.
- It does not record calls. Recording is a PBX feature; the app only links to a recording
  the provider exposes, under the caller's permissions.
- It does not fall back to another employee's extension when a mapping is missing.

## Verification status

The IP-phone path and the popup are verified end to end on a private staging stack,
including real inbound calls. Version 1.1.4 verifies REGISTER and an outgoing INVITE to an internal extension
(`180 Ringing`), including cancel and session release. A call to an external number
returned `408 Request Timeout` from the provider in the test environment. An **answered**
WebRTC call with bidirectional audio remains the final acceptance step for a new
installation.
