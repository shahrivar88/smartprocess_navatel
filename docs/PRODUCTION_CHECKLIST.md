# Production checklist

Use this list on the Ubuntu server after install or upgrade. The Windows/Docker host
is not the live telephony target.

## Before traffic

- [ ] App version is 1.1.2 (or the approved commit).
- [ ] `bench --site <site> list-apps` shows `smartprocess_navatel`.
- [ ] `bench --site <site> migrate` completed. No unexpected pending patches.
- [ ] Backend was restarted if Gunicorn uses `--preload`.
- [ ] `Navatel Settings.enabled` is on.
- [ ] REST token, tenant and `admin_phone` are set. Do not paste them into chat.
- [ ] Webhook key and auth mode match the Navatel panel.
- [ ] `crm_base_url` is the public HTTPS origin of this site.
- [ ] Each agent has one `Navatel User Mapping` and a device mode.
- [ ] `cdr_reconciliation_enabled` is off.

## Webhook path

- [ ] Navatel panel callback is `https://<public-host>/api/navatel/Voip/Call/`.
- [ ] Answer and EndCall paths exist on the same origin.
- [ ] Unauthenticated `POST` to `/api/navatel/Voip/Call/` returns HTTP 401.
- [ ] Empty `ApiKey` and a wrong `ApiKey` also return HTTP 401.
- [ ] `GET` to the same path returns HTTP 405.
- [ ] Provider delivery log shows HTTP 200 after a real call.

## Inbound acceptance

- [ ] Call an ordinary mapped user, not Administrator.
- [ ] Proxy log shows `POST /api/navatel/Voip/Call` and `EndCall`.
- [ ] One `Navatel Webhook Event` per event, same `callID`.
- [ ] One `CRM Call Log`, direction Incoming, correct status.
- [ ] Popup appears only for that user.
- [ ] A second user does not see the popup or the Call Log (unless Sales Manager).
- [ ] CRM Lead/Deal timeline shows the call only to a permitted reader.

## Outbound acceptance

- [ ] Click-to-Dial from a mapped user connects from **that user's** extension.
- [ ] A signed-in user **without** a mapping cannot place a call.
- [ ] A second Sales User cannot open the first user's Call Log.
- [ ] Provider sends a webhook for that call.
- [ ] One outgoing `CRM Call Log` exists when the webhook arrives.
- [ ] If no webhook arrives, record the provider gap. Do not turn on CDR create.

## History

- [ ] Do not delete or mark historical unanswered calls as duplicates without evidence.

## Persistence

- [ ] Restart backend (and frontend if needed).
- [ ] Repeat one inbound call. Popup and Call Log still work.

## Rollback ready

- [ ] Previous tag or commit is known (`v1.1.0` / `769fe56`).
- [ ] Site backup exists and is not stored in this git repository.
