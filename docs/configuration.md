# Configuration

All settings live in the **Navatel Settings** Single DocType. User identity and SIP
credentials live in **Navatel User Mapping**. This page lists the fields the code reads;
the UI labels are Persian, so both are given.

## Core connection

| Field | Label | Purpose |
| --- | --- | --- |
| `enabled` | فعال‌سازی اتصال نواتل | Master switch for the integration. |
| `api_enabled` | فعال‌سازی REST API | Enables calls to the PBX REST API. |
| `api_base_url` | آدرس پایهٔ API | PBX API origin, for example `https://pbx.example.com`. |
| `api_token` | توکن / کلید API | REST token. Stored as a Password field. |
| `tenant` | مستأجر | Tenant identifier used in CDR paths. |
| `request_timeout` | مهلت درخواست | Per-request timeout in seconds. |
| `dial_number_format` | فرمت شمارهٔ ارسالی | Outgoing number shape: bare country code, E.164, national, or unchanged. |
| `default_country_code` | کد کشور پیش‌فرض | Used to normalise stored numbers. |
| `phone_normalization_enabled` | نرمال‌سازی شماره | Normalise before matching/storing. |
| `inbound_did` | شماره عمومی ورودی | Company DID shown/dialled where relevant. |
| `admin_phone` | ادمین | Shared admin number for diagnostics only. |

## Webhook

| Field | Label | Purpose |
| --- | --- | --- |
| `webhook_enabled` | فعال‌سازی Webhook | Accept provider callbacks. |
| `webhook_auth_mode` | روش احراز هویت | `ApiKey` header or `Authorization` header. |
| `webhook_api_key` | کلید Webhook | Shared secret, stored as a Password field. |
| `crm_base_url` | آدرس پایهٔ CRM | Public HTTPS origin of this site. |
| `webhook_public_url` | آدرس عمومی Webhook | Derived as `<crm_base_url>/api/navatel/Voip/Call/`. |
| `last_webhook_received_at` | آخرین دریافت Webhook | Diagnostic timestamp. |

`crm_base_url` must be the public origin the PBX can reach. An internal hostname produces
a webhook URL the provider cannot deliver to. See [webhooks.md](webhooks.md).

## Call surfaces

| Field | Values | Purpose |
| --- | --- | --- |
| `notify_incoming_calls` | check | Master switch for the incoming-call notice. |
| `call_popup_scope` | `navatel_both`, `navatel_crm`, `navatel_erpnext`, `navatel_off` | Which shell may draw the popup. |
| `dialer_scope` | same values | Which shell shows the floating dialer. |
| `dial_actions_enabled` | check | Show the «تماس» action on records. |
| `call_log_callback_enabled` | check | Show «تماس مجدد» on the Call Log list. |

## SIP / WebRTC

| Field | Purpose |
| --- | --- |
| `sip_enabled` | Turn on the browser phone for users whose mapping asks for it. |
| `sip_domain` | SIP domain used to build the URI. |
| `sip_server_host`, `sip_port`, `sip_transport` | Registrar address and transport (`TCP` or `TLS`). |
| `sip_register_expires` | Registration lifetime in seconds. |
| `sip_username`, `sip_password` | Shared fallback credentials only; per-user credentials belong in the mapping. |
| `outbound_proxy_enabled`, `outbound_proxy_host`, `outbound_proxy_port` | Optional outbound proxy. |
| `nat_enabled` | NAT handling for the SIP stack. |
| `webrtc_enabled` | Turn on the WebRTC transport. |
| `websocket_url`, `websocket_port` | WSS endpoint advertised by the PBX. |
| `webrtc_preferred_codec` | `g711 ulaw`, `G711 a-law` or `opus`. |
| `ice_stun_server`, `turn_server`, `turn_username`, `turn_password` | ICE configuration. |
| `use_srtp` | Enable SRTP. |
| `dtmf_mode` | DTMF signalling. |

Per-user overrides in **Navatel User Mapping** take precedence over these shared values.
See [webrtc.md](webrtc.md).

## User mapping

| Field | Purpose |
| --- | --- |
| `user` | Frappe user. One user may have several mappings. |
| `enabled` | Disable without deleting history. |
| `display_name` | Name shown on the call surface. |
| `extension` | Navatel extension for this employee. |
| `default_outgoing` | One default outgoing row per user. |
| `sip_enabled`, `sip_username`, `sip_password` | Per-user SIP identity. |
| `device_mode` | `تلفن IP` (desk phone) or `کامپیوتر / WebRTC` (browser phone). |
| `crm_telephony_agent` | Optional link to the CRM telephony agent. |
| `shared_extension` | Marks a queue/shared extension. |
| `sip_*_override`, `outbound_proxy_*_override` | Optional per-user overrides. |

A user with no mapping can still open pages, but cannot place or receive a routed call.
The surfaces report this instead of falling back to another employee's number.

## Display scopes

`call_popup_scope` and `dialer_scope` use one vocabulary:

- `navatel_both` — CRM and Desk.
- `navatel_crm` — CRM shell only.
- `navatel_erpnext` — Desk only.
- `navatel_off` — neither.

The setting is read at load and re-read when **Navatel Settings** is saved; open tabs pick
it up without a reload. A scope change never removes a popup for a call that is already
ringing.

## Service status vocabulary

Each diagnostic row (`api_connectivity_status`, `api_auth_status`, `cdr_read_status`,
`missed_calls_status`, `webhook_status`, `sip_configuration_status`,
`webrtc_configuration_status`, `recording_status`) uses:

`تنظیم نشده` · `آماده تست` · `متصل` · `خطا` · `غیرفعال`

The **تست / بررسی** buttons update these values and `last_test_result` /
`last_test_at`. They only perform the read the label says; none of them places a call.

## Secrets

`api_token`, `webhook_api_key`, `sip_password`, `turn_password` and the mapping's
`sip_password` are Password fields. They are never written to logs, error messages or the
browser. Do not put real credentials in documentation, fixtures or screenshots.
