// Navatel browser phone. Plain browser JavaScript: no build step, no framework.
//
// ONE CONTROLLER PER BROWSER DOCUMENT. This file is loaded by
//   * Frappe Desk            (app_include_js)
//   * the Frappe CRM shell   (the page_renderer hook)
//   * /navatel_softphone     (that page includes the same two files)
// and it publishes exactly one object, window.NavatelBrowserPhone. Nothing else in the
// app may create a JsSIP UA: the standalone page is a view of this controller, and the
// call popup is a view of this controller. One document, one UA, one SIP registration.
//
// ACROSS TABS. Two tabs of the same account must not both register the same SIP
// identity. The controller therefore asks the browser for an exclusive Web Lock:
//   * the tab that is granted the lock is the PRIMARY and registers;
//   * every other tab is a FOLLOWER: it registers nothing, mirrors the call state over a
//     BroadcastChannel, and forwards «پاسخ / رد / قطع» back to the primary.
// When the primary tab closes, the next tab in line is granted the lock and takes over.
// Browsers without Web Locks fall back to a BroadcastChannel claim; see electRole().
//
// This controller is a phone endpoint, not a source of call history. History stays the
// Navatel webhook/CDR pipeline: one provider call, one CRM Call Log, one Timeline entry.
//
// Security rules this file must keep:
//   * the SIP password is fetched once, over POST, right before a registration starts;
//   * it lives in this closure and inside the JsSIP session only — never web storage,
//     never a cookie, never the page, never the console, never a log;
//   * JsSIP debug logging stays off: it prints full SIP messages, Authorization header
//     included, to the console;
//   * every message the operator sees is composed from a fixed server vocabulary plus
//     the caller number, and is written with textContent, so nothing can inject markup;
//   * nothing is guessed: an ambiguous caller, a missing SIP status code and an unknown
//     state each get an explicit wording instead of an empty or invented value.
(function () {
	"use strict";

	if (window.NavatelBrowserPhone) {
		// A second copy of this file (or a re-executed bundle) must never build a
		// second UA. The first controller stays authoritative and nothing happens here.
		return;
	}

	var METHODS = "smartprocess_navatel.integrations.navatel.webrtc_softphone";
	var CHANNEL_NAME = "navatel-browser-phone";
	var ROLE_LOCK = "navatel-browser-phone-primary";
	var AUDIO_ONLY = { audio: true, video: false };
	// A click that arrives while the registration is still in flight waits for it instead
	// of sending an INVITE the provider can only reject.
	var REGISTRATION_WAIT_MS = 6000;
	var DTMF_TONES = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#"];
	var ENDED_VISIBLE_MS = 6000;
	var ELECTION_MS = 700;

	// Rejecting an incoming call, verified against jssip-3.13.8:
	//   * ``terminate()`` on a session in STATUS_WAITING_FOR_ANSWER replies to the INVITE
	//     itself (``_request.reply(status_code, reason_phrase)``) and then emits
	//     ``_failed`` -> ``ended`` -> ``failed``;
	//   * only 300–699 is accepted there — any other code raises TypeError, and an
	//     already-terminated session raises InvalidStateError.
	// 486 «Busy Here» is the declined-call answer Navatel expects; the default JsSIP
	// would use is 480. Neither is guessed: both are inside the accepted range.
	var REJECT_STATUS_CODE = 486;
	var REJECT_REASON = "Busy Here";
	// How long the popup waits for JsSIP to confirm the rejection before it says so out
	// loud. A reply that never left must never look like a completed rejection.
	var REJECT_CONFIRM_MS = 3000;

	// A de-REGISTER is a request/response exchange, so the socket stays open until the
	// registrar answers. The grace is a bounded safety net, never the mechanism: the
	// `unregistered` event is what normally ends the wait.
	var UNREGISTER_GRACE_MS = 3000;
	// Fallback only. The server states its own check interval in every state answer.
	var DEFAULT_STATE_CHECK_MS = 30000;
	// The server's wake-up call after a mapping or settings save.
	var REALTIME_STATE_EVENT = "navatel_softphone_state";

	// A reconnect ramp, not a storm: capped interval, capped attempts, reset on success.
	var BACKOFF_MS = [2000, 4000, 8000, 16000, 30000];
	var MAX_ATTEMPTS = 6;

	// JsSIP reports a cause constant. These are the exact strings its cause table
	// publishes, each turned into one sentence an operator can act on.
	var CAUSE_LABELS = {
		"Connection Error": "ارتباط با سرور WSS برقرار نشد",
		"Request Timeout": "سرور SIP به‌موقع پاسخ نداد",
		"SIP Failure Code": "تماس پیش از دریافت پاسخ نهایی SIP ناموفق شد",
		"Internal Error": "خطای داخلی کتابخانهٔ SIP",
		Busy: "مقصد مشغول است",
		Rejected: "تماس از طرف مقابل رد شد",
		Redirected: "مقصد منتقل شده است",
		Unavailable: "مقصد در دسترس نیست",
		"Not Found": "مقصد یافت نشد؛ شماره یا مسیر ناواتل را بررسی کنید",
		"Address Incomplete": "شمارهٔ مقصد ناقص است",
		"Incompatible SDP": "تبادل رسانه بین دو طرف قابل توافق نبود",
		"Missing SDP": "پاسخ سرور فاقد SDP بود",
		"Authentication Error": "احراز هویت SIP رد شد",
		Terminated: "تماس پایان یافت",
		"WebRTC Error": "برقراری رسانهٔ صوتی ناموفق بود",
		Canceled: "تماس لغو شد",
		"No Answer": "پاسخی داده نشد",
		Expires: "زمان انتظار تماس پایان یافت",
		"No ACK": "تأیید نهایی تماس دریافت نشد",
		"Dialog Error": "خطای دیالوگ SIP",
		"User Denied Media Access": "دسترسی به میکروفون داده نشد",
		"Bad Media Description": "توصیف رسانه پذیرفته نشد",
		"RTP Timeout": "بستهٔ صوتی دریافت نشد"
	};

	// The page view needs its own container; the global overlay is only for the shells.
	var PAGE_MODE = !!byId("navatel-softphone-page");

	// ------------------------------------------------------------------ state

	// The whole live state of this document. The SIP password is never a field here: it
	// is fetched, handed to JsSIP, and the reference we hold is cleared immediately.
	var phone = {
		boot: null,
		role: "idle",
		identity: randomId(),
		channel: null,
		releaseRole: null,
		electionStarted: false,
		electionTimer: null,
		sawPrimary: false,
		eligible: false,
		ua: null,
		// The state token the current user agent was registered with. A different token
		// means the identity or the decision changed under a live registration.
		uaToken: "",
		session: null,
		sessionId: 0,
		phase: "idle",
		// Outgoing progress: "calling" -> "ringing" -> "connected". Empty when idle.
		outgoingState: "",
		lifecycle: "connecting",
		registration: "",
		reason: "",
		caller: null,
		startedAt: 0,
		muted: false,
		// Set while a rejection is in flight and kept until JsSIP confirms it, so the
		// popup can never claim a rejection that did not reach the caller.
		rejecting: false,
		// The session this document has itself rejected, and the session whose close has
		// already been applied. JsSIP emits ``ended`` before ``failed``, so both are
		// needed to decide which event owns the transition and which one only carries the
		// reason for it.
		rejected: null,
		closedSession: null,
		closedClean: false,
		rejectTimer: null,
		attempt: 0,
		reconnectTimer: null,
		endedTimer: null,
		// Set when the decision turned negative during a live call: the teardown is armed
		// and runs the moment the call ends, so a call is never cut by a settings change.
		renewalPending: false,
		stopping: false,
		watchTimer: null,
		lastFailure: "",
		lastFailureOrigin: "",
		destroyed: false,
		micUsed: false,
		audioBlocked: false,
		notifications: "unsupported",
		listeners: []
	};

	function randomId() {
		return Math.random().toString(36).slice(2) + String(Date.now());
	}

	function snapshot() {
		var boot = phone.boot || {};
		return {
			allowed: Boolean(boot.allowed),
			role: phone.role,
			lifecycle: phone.lifecycle,
			lifecycle_label: labelFor(phone.lifecycle),
			registration: phone.registration,
			registration_label: labelFor(phone.registration),
			reason: phone.reason,
			phase: phone.phase,
			outgoing_state: phone.outgoingState,
			session_id: phone.sessionId,
			// Does *this* document hold the SIP session? A mirrored popup must not offer
			// controls it cannot perform.
			session_owned: Boolean(phone.session),
			rejecting: phone.rejecting,
			caller: phone.caller,
			started_at: phone.startedAt,
			muted: phone.muted,
			mic_used: phone.micUsed,
			audio_blocked: phone.audioBlocked,
			renewal_pending: phone.renewalPending,
			last_failure: phone.lastFailure,
			notifications: phone.notifications,
			device_mode: boot.device_mode || "",
			sip_username: boot.sip_username || "",
			config: boot.config || {},
			standalone_route: boot.standalone_route || "",
			can_diagnose: Boolean(boot.can_diagnose)
		};
	}

	function labelFor(code) {
		var vocab = (phone.boot && phone.boot.lifecycle_states) || [];
		var rows = (phone.boot && phone.boot.session_states) || [];
		var found = "";
		vocab.concat(rows).forEach(function (row) {
			if (row && row.code === code && !found) {
				found = row.state;
			}
		});
		return found || code || "";
	}

	function publish() {
		var state = snapshot();
		renderOverlay(state);
		phone.listeners.slice().forEach(function (listener) {
			try {
				listener(state);
			} catch (error) {
				/* a broken view must never break the phone */
			}
		});
	}

	function setLifecycle(code) {
		if (phone.lifecycle !== code) {
			phone.lifecycle = code;
		}
	}

	function setFailure(text, originator) {
		phone.lastFailure = text || "";
		phone.lastFailureOrigin = originator || "";
	}

	// ------------------------------------------------------- eligibility watch

	// «روش استفاده از تلفن» decides who owns the extension, and a SIP registration lives
	// for as long as its tab does. A tab must therefore notice a change it cannot see by
	// itself: a user switched back to «تلفن IP» who leaves a stale browser registration
	// behind keeps the extension off the desk phone. Nothing below guesses who owns the
	// extension — it asks the server that owns the decision, again and again.

	function token() {
		return (phone.boot && phone.boot.state_token) || "";
	}

	function allowed() {
		return Boolean(phone.boot && phone.boot.allowed);
	}

	function checkInterval() {
		var seconds = Number(phone.boot && phone.boot.state_check_seconds);
		return (seconds > 0 ? seconds : DEFAULT_STATE_CHECK_MS / 1000) * 1000;
	}

	// The code behind a server lifecycle word, so a refusal the server words as «خطا»
	// becomes the same four-word vocabulary the rest of this file reports.
	function lifecycleCodeFor(word) {
		var rows = (phone.boot && phone.boot.lifecycle_states) || [];
		var found = "";
		rows.forEach(function (row) {
			if (row && row.state === word && !found) {
				found = row.code;
			}
		});
		return found;
	}

	// The server's own answer, asked again and never inherited — not from an earlier
	// answer, and not from another tab. This is what makes a mode change reach a tab that
	// already holds a registration, and it is why a takeover tab cannot resurrect one.
	function eligibleFromServer() {
		return apiGet(METHODS + ".get_my_softphone_state").then(function (state) {
			applyBoot(state, false);
			return allowed();
		});
	}

	// One pass over the current decision: what has to be running, and what has to stop.
	function reconcile() {
		if (phone.destroyed) {
			return;
		}
		if (!allowed()) {
			stopPhone();
			return;
		}
		phone.eligible = true;
		if (phone.renewalPending) {
			// A call is still running; the teardown is applied the moment it ends.
			return;
		}
		if (phone.ua && phone.uaToken !== token()) {
			// The identity, the password or the mode changed under a live registration.
			restart();
			return;
		}
		if (phone.ua || phone.registering || phone.stopping) {
			return;
		}
		if (phone.role === "primary") {
			register();
			return;
		}
		if (!phone.electionStarted) {
			bindPeerTracking();
			electRole();
		}
	}

	// A negative decision. Deferred while a call is live, so a settings change never cuts
	// a conversation; applied as soon as that call ends.
	function stopPhone() {
		if (phone.destroyed) {
			return;
		}
		phone.eligible = false;
		phone.attempt = MAX_ATTEMPTS;
		clearReconnect();
		if (phone.endedTimer) {
			window.clearTimeout(phone.endedTimer);
			phone.endedTimer = null;
		}
		if (phone.session && (phone.phase === "active" || phone.phase === "incoming")) {
			phone.renewalPending = true;
			publish();
			return;
		}
		applyStop();
	}

	function applyStop() {
		phone.renewalPending = false;
		phone.registration = "";
		phone.reason = (phone.boot && phone.boot.reason_label) || phone.reason;
		phone.micUsed = false;
		setLifecycle(lifecycleCodeFor(phone.boot && phone.boot.lifecycle) || "error");
		publish();
		broadcast({ t: "state", state: publicState() });
		stopRegistered();
	}

	// Drop the registration and keep this tab out of the registrar's way. The role lock
	// is deliberately kept: releasing it would let the next tab take the role and
	// register again, which for a refused decision is exactly the wrong outcome.
	function stopRegistered() {
		if (phone.stopping) {
			return Promise.resolve();
		}
		phone.stopping = true;
		return unregister(false).then(function () {
			phone.stopping = false;
			endCall();
			publish();
		});
	}

	// Still allowed, but the registration underneath is obsolete: replace it.
	function restart() {
		phone.attempt = 0;
		clearReconnect();
		return stopRegistered().then(function () {
			if (phone.role === "primary") {
				register();
			}
		});
	}

	// Send the de-REGISTER that removes this tab's own contact, then let the user agent
	// go. JsSIP builds it as `Contact: <uri>;expires=0` plus `Expires: 0`, which targets
	// exactly the binding this tab created and leaves any other device's contact alone.
	function unregister(immediate) {
		var ua = phone.ua;
		phone.ua = null;
		phone.uaToken = "";
		if (!ua) {
			return Promise.resolve();
		}
		if (immediate) {
			// The document is going away: send it now, there is no time for an answer.
			try {
				ua.unregister();
			} catch (error) {
				/* nothing left to unregister */
			}
			teardownUa(ua);
			return Promise.resolve();
		}
		return new Promise(function (resolve) {
			var settled = false;
			var net = null;
			function finish() {
				if (settled) {
					return;
				}
				settled = true;
				if (net) {
					window.clearTimeout(net);
				}
				teardownUa(ua);
				resolve();
			}
			// JsSIP fires `unregistered` once the registrar confirms the removal; the
			// timer is only a bounded net under a registrar that never answers.
			net = window.setTimeout(finish, UNREGISTER_GRACE_MS);
			try {
				ua.once("unregistered", finish);
				ua.unregister();
			} catch (error) {
				finish();
			}
		});
	}

	function watchState() {
		if (phone.watchTimer) {
			window.clearInterval(phone.watchTimer);
		}
		phone.watchTimer = window.setInterval(refreshState, checkInterval());
		document.addEventListener("visibilitychange", onVisible);
		window.addEventListener("focus", onVisible);
		window.addEventListener("online", onVisible);
		bindRealtime();
	}

	function onVisible() {
		if (document.visibilityState !== "hidden") {
			refreshState();
		}
	}

	function bindRealtime() {
		// A shortcut, never a requirement: the timer is the guarantee, so a Desk without a
		// socket — and a CRM shell that has none at all — still notices a change.
		try {
			var realtime = window.frappe && window.frappe.realtime;
			if (realtime && typeof realtime.on === "function") {
				realtime.on(REALTIME_STATE_EVENT, refreshState);
			}
		} catch (error) {
			/* a missing socket costs one check interval and nothing else */
		}
	}

	function refreshState() {
		return eligibleFromServer()
			.then(function () {
				reconcile();
			})
			.catch(function () {
				// A failed check changes nothing: a working phone keeps working and the
				// next check tries again. Only a real answer may stop the phone.
				return null;
			});
	}

	// ---------------------------------------------------------------- helpers

	function byId(id) {
		return document.getElementById(id);
	}

	function text(value, fallback) {
		var raw = value === null || value === undefined ? "" : String(value);
		var trimmed = raw.trim();
		return trimmed || fallback || "";
	}

	// A line that already carries the number («نام — ۰۹۱۲…») must not repeat it below.
	// The information popup of an IP-phone call hides it on exactly the same rule.
	function labelHoldsNumber(label, number) {
		if (!label || !number) {
			return false;
		}
		return label.indexOf(number) !== -1;
	}

	function tag(name, className) {
		var node = document.createElement(name);
		if (className) {
			node.className = className;
		}
		return node;
	}

	function button(id, label, className) {
		var node = tag("button", className);
		node.type = "button";
		node.id = id;
		node.textContent = label;
		return node;
	}

	function silenceSipDebug() {
		// JsSIP prints every SIP message to the console when debug is on, and a REGISTER
		// carries the digest response. The console must stay clean.
		try {
			if (window.JsSIP && window.JsSIP.debug && typeof window.JsSIP.debug.disable === "function") {
				window.JsSIP.debug.disable();
			}
		} catch (error) {
			/* a logging preference must never break the phone */
		}
	}

	function csrfToken() {
		if (window.frappe && window.frappe.csrf_token) {
			return window.frappe.csrf_token;
		}
		if (typeof window.csrf_token === "string") {
			return window.csrf_token;
		}
		var meta = document.querySelector('meta[name="csrf-token"]');
		return (meta && meta.getAttribute("content")) || "";
	}

	function apiUrl(method) {
		return "/api/method/" + method;
	}

	function apiGet(method, args) {
		var query = "";
		if (args) {
			query = "?" + Object.keys(args).map(function (key) {
				return encodeURIComponent(key) + "=" + encodeURIComponent(args[key]);
			}).join("&");
		}
		return fetch(apiUrl(method) + query, {
			method: "GET",
			credentials: "same-origin",
			headers: { Accept: "application/json" }
		}).then(readResponse);
	}

	function readResponse(response) {
		return response.json().catch(function () {
			return {};
		}).then(function (body) {
			if (!response.ok) {
				throw new Error(serverMessage(body) || ("HTTP " + response.status));
			}
			return body && Object.prototype.hasOwnProperty.call(body, "message") ? body.message : body;
		});
	}

	function serverMessage(body) {
		if (!body) {
			return "";
		}
		if (typeof body._server_messages === "string" && body._server_messages) {
			try {
				var messages = JSON.parse(body._server_messages);
				if (messages.length) {
					var first = typeof messages[0] === "string" ? JSON.parse(messages[0]) : messages[0];
					return text(first && (first.message || first.title), "");
				}
			} catch (error) {
				return "";
			}
		}
		return text(body.exception || body.message, "");
	}

	function postCredential(method, args) {
		// Desk and /navatel_softphone load frappe-web, which owns the session helper;
		// the CRM shell is a bare SPA and only carries window.csrf_token, so the same
		// POST is made with fetch there. Both paths are POST and both carry the token.
		if (window.frappe && typeof window.frappe.call === "function") {
			return window.frappe
				.call({ method: method, type: "POST", args: args || {} })
				.then(function (response) {
					return response && response.message;
				});
		}
		return fetch(apiUrl(method), {
			method: "POST",
			credentials: "same-origin",
			headers: {
				Accept: "application/json",
				"Content-Type": "application/json",
				"X-Frappe-CSRF-Token": csrfToken()
			},
			body: JSON.stringify(args || {})
		}).then(readResponse);
	}

	function describe(error) {
		if (!error) {
			return "دلیل نامشخص";
		}
		if (error.message) {
			return text(error.message, "دلیل نامشخص");
		}
		return text(String(error), "دلیل نامشخص");
	}

	// ------------------------------------------------------------ diagnostics

	function sipStatus(message) {
		// JsSIP puts the SIP response on `message`, never on `response`. Reading the
		// wrong field is what produced an empty «SIP Failure Code:» before.
		if (!message || typeof message !== "object" || !message.status_code) {
			return "";
		}
		var reason = text(message.reason_phrase, "");
		return reason ? "SIP " + message.status_code + " " + reason : "SIP " + message.status_code;
	}

	function describeFailure(data) {
		var cause = text(data && data.cause, "");
		// A cause this document produced itself must never be worded as if the other side
		// had ended the call: «Rejected» from JsSIP means *we* rejected the INVITE.
		var selfEnded = text(data && data.originator, "") === "local";
		if (selfEnded && cause === "Rejected") {
			return "تماس رد شد";
		}
		if (selfEnded && cause === "Canceled") {
			return "تماس لغو شد";
		}
		var status = sipStatus(data && data.message);
		var known = CAUSE_LABELS[cause] || "";
		if (status) {
			return (known ? known + " — " : "تماس توسط سرور رد شد — ") + status;
		}
		if (known) {
			return known;
		}
		if (cause) {
			return "تماس ناموفق بود — علت: " + cause;
		}
		var detail = data && typeof data.message === "string" ? text(data.message, "") : "";
		return detail ? "تماس ناموفق بود — " + detail : "دلیل نامشخص";
	}

	function isMediaFailure(text_) {
		return !!(text_ && (text_.indexOf("میکروفون") !== -1 || text_.indexOf("رسانه") !== -1));
	}

	// ---------------------------------------------------------------- overlay

	var audioResumeArmed = false;
	var overlay = null;

	var SVG_NS = "http://www.w3.org/2000/svg";
	var PHONE_PATH =
		"M7.7 3.6 L9.4 7 A1.6 1.6 0 0 1 9.1 8.9 L7.7 10.2 " +
		"A13.4 13.4 0 0 0 13.8 16.3 L15.1 14.9 A1.6 1.6 0 0 1 17 14.6 " +
		"L20.4 16.3 A1.6 1.6 0 0 1 21.3 17.8 L21.3 20.1 A2 2 0 0 1 19.1 22.1 " +
		"A17.6 17.6 0 0 1 3.5 5.8 A2 2 0 0 1 5.5 3.6 Z";
	var PHONE_OFF_PATH = PHONE_PATH + " M3 3 L21 21";
	var MIC_PATH =
		"M12 3a3 3 0 0 1 3 3v5a3 3 0 0 1-6 0V6a3 3 0 0 1 3-3Z " +
		"M5 11a7 7 0 0 0 14 0 M12 18v3";
	var LINK_PATH =
		"M10 13a5 5 0 0 0 7 0l2-2a5 5 0 0 0-7-7l-1 1 " +
		"M14 11a5 5 0 0 0-7 0l-2 2a5 5 0 0 0 7 7l1-1";

	function overlayNodes() {
		if (overlay || PAGE_MODE || !document.body) {
			return overlay;
		}
		ensureOverlayStyle();
		var root = tag("div", "nv-card navatel-overlay");
		root.id = "navatel-call-overlay";
		root.setAttribute("role", "alertdialog");
		root.setAttribute("aria-live", "assertive");
		root.setAttribute("dir", "rtl");
		root.hidden = true;

		var head = tag("div", "nv-head navatel-overlay__head");
		var heading = tag("div", "nv-heading");
		var title = tag("span", "nv-title navatel-overlay__title");
		title.textContent = "تماس ورودی";
		var chip = tag("span", "nv-chip navatel-overlay__chip");
		chip.hidden = true;
		heading.appendChild(title);
		heading.appendChild(chip);

		var close = tag("button", "nv-iconbtn navatel-overlay__close");
		close.type = "button";
		close.textContent = "×";
		close.setAttribute("aria-label", "بستن اعلان تماس");
		close.title = "بستن";
		close.hidden = true;
		close.addEventListener("click", dismissOverlay);
		head.appendChild(heading);
		head.appendChild(close);

		var body = tag("div", "nv-body");
		var callerRow = tag("div", "nv-caller");
		var avatar = tag("span", "nv-avatar");
		avatar.appendChild(svgIcon(PHONE_PATH));
		var callerText = tag("div", "nv-caller__text");
		var caller = tag("div", "nv-name navatel-overlay__caller");
		var number = tag("div", "nv-number navatel-overlay__number");
		callerText.appendChild(caller);
		callerText.appendChild(number);
		callerRow.appendChild(avatar);
		callerRow.appendChild(callerText);

		// «به: …» is the colleague this call reached, named by the same resolver that
		// names the caller — never a raw extension or SIP username.
		var recipient = tag("div", "nv-meta navatel-overlay__recipient");
		var note = tag("div", "nv-note navatel-overlay__note");
		var actions = tag("div", "nv-actions navatel-overlay__actions");
		// The controls live in their own container, and the duration in its own node, so a
		// re-render never has to touch a button that is being pressed. See overlayButtons.
		var buttons = tag("div", "navatel-overlay__buttons");
		var status = tag("span", "navatel-overlay__status");
		actions.appendChild(buttons);
		actions.appendChild(status);

		body.appendChild(callerRow);
		body.appendChild(recipient);
		body.appendChild(note);
		body.appendChild(actions);
		root.appendChild(head);
		root.appendChild(body);
		document.body.appendChild(root);

		overlay = {
			root: root,
			title: title,
			chip: chip,
			close: close,
			caller: caller,
			number: number,
			recipient: recipient,
			note: note,
			actions: actions,
			buttons: buttons,
			status: status,
			buttonIds: "",
			timer: null
		};
		return overlay;
	}

	function ensureOverlayStyle() {
		if (byId("navatel-overlay-style")) {
			return;
		}
		var style = document.createElement("style");
		style.id = "navatel-overlay-style";
		// The token block and .nv-* components are the same contract as the IP-phone notice
		// in navatel_call_actions.js. Keep the two blocks identical.
		style.textContent = [
			".nv-card{--nv-bg:var(--surface-modal,#fff);--nv-fg:var(--ink-gray-9,#1f2937);",
			"--nv-muted:var(--ink-gray-5,#6b7280);--nv-subtle:var(--ink-gray-4,#9ca3af);",
			"--nv-border:var(--outline-gray-2,#e3e8ef);--nv-hover:var(--surface-gray-2,#f4f6f8);",
			"--nv-success:var(--green-500,#16a34a);--nv-danger:var(--red-500,#dc2626);",
			"--nv-accent:var(--blue-500,#2490ef);",
			"--nv-shadow:0 16px 40px rgba(15,23,42,.16),0 2px 6px rgba(15,23,42,.06);",
			"box-sizing:border-box;background:var(--nv-bg);color:var(--nv-fg);",
			"border:1px solid var(--nv-border);border-radius:14px;box-shadow:var(--nv-shadow);",
			"font-family:inherit;direction:rtl;text-align:right;overflow:hidden}",
			// Dark mode: Frappe's own tokens win when they exist; the fallbacks make the card
			// readable in a shell that only sets the attribute and no tokens.
			'html[data-theme="dark"] .nv-card,html[data-theme-mode="dark"] .nv-card,html.dark .nv-card{',
			"--nv-bg:var(--surface-modal,#1f2937);--nv-fg:var(--ink-gray-9,#f3f4f6);",
			"--nv-border:var(--outline-gray-2,#3f4a5a);--nv-muted:var(--ink-gray-5,#9aa4b2);",
			"--nv-hover:var(--surface-gray-2,#2b3644);",
			"--nv-shadow:0 18px 44px rgba(0,0,0,.5),0 2px 8px rgba(0,0,0,.35)}",
			"@media (prefers-color-scheme: dark){",
			'html:not([data-theme="light"]):not([data-theme-mode="light"]) .nv-card{',
			"--nv-bg:var(--surface-modal,#1f2937);--nv-fg:var(--ink-gray-9,#f3f4f6);",
			"--nv-border:var(--outline-gray-2,#3f4a5a);--nv-muted:var(--ink-gray-5,#9aa4b2);",
			"--nv-hover:var(--surface-gray-2,#2b3644)}}",
			// The UA rule for [hidden] is display:none, but an author display:flex would win.
			".nv-card [hidden]{display:none!important}",
			".nv-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:12px 14px 0}",
			".nv-heading{display:flex;align-items:center;gap:8px;min-width:0}",
			".nv-title{font-size:13.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
			".nv-chip{font-size:10.5px;line-height:1;color:var(--nv-accent);",
			"background:color-mix(in srgb,var(--nv-accent) 12%,transparent);",
			"border-radius:999px;padding:4px 8px;white-space:nowrap}",
			".nv-iconbtn{width:26px;height:26px;padding:0;border-radius:50%;",
			"border:1px solid var(--nv-border);background:transparent;color:var(--nv-muted);",
			"font:inherit;font-size:16px;line-height:1;display:inline-flex;align-items:center;",
			"justify-content:center;cursor:pointer;flex:0 0 auto;",
			"transition:background .14s,border-color .14s,color .14s}",
			".nv-iconbtn:hover{background:var(--nv-hover);color:var(--nv-fg)}",
			".nv-iconbtn:focus-visible{outline:2px solid var(--nv-accent);outline-offset:2px}",
			".nv-body{padding:10px 14px 14px}",
			".nv-caller{display:flex;align-items:flex-start;gap:10px;min-width:0}",
			".nv-avatar{width:36px;height:36px;border-radius:50%;flex:0 0 auto;display:inline-flex;",
			"align-items:center;justify-content:center;",
			"background:color-mix(in srgb,var(--nv-accent) 12%,transparent);color:var(--nv-accent)}",
			".nv-avatar svg{width:18px;height:18px}",
			".nv-caller__text{min-width:0;flex:1 1 auto}",
			".nv-name{font-size:16px;font-weight:650;line-height:1.45;overflow-wrap:anywhere;",
			"display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}",
			".nv-number{margin-top:1px;direction:ltr;unicode-bidi:isolate;",
			"font-variant-numeric:tabular-nums;font-size:13px;color:var(--nv-muted);",
			"letter-spacing:.2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
			".nv-meta{margin-top:6px;font-size:11.5px;color:var(--nv-muted);min-height:1.2em;",
			"white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
			".nv-note{margin-top:4px;font-size:11.5px;color:var(--nv-muted);min-height:1.4em;line-height:1.4}",
			".nv-actions{margin-top:12px;display:flex;gap:8px;align-items:center;min-height:40px}",
			".nv-btn{min-height:38px;border-radius:10px;border:1px solid var(--nv-border);",
			"background:var(--nv-bg);color:var(--nv-fg);font:inherit;font-size:13px;font-weight:550;",
			"padding:0 14px;display:inline-flex;align-items:center;justify-content:center;gap:7px;",
			"cursor:pointer;text-decoration:none;transition:background .14s,border-color .14s,filter .14s}",
			".nv-btn svg{width:16px;height:16px;flex:0 0 auto}",
			".nv-btn:hover{background:var(--nv-hover)}",
			".nv-btn:focus-visible{outline:2px solid var(--nv-accent);outline-offset:2px}",
			".nv-btn:disabled{opacity:.55;cursor:not-allowed;filter:saturate(.6)}",
			".nv-btn--success{background:var(--nv-success);border-color:var(--nv-success);color:#fff}",
			".nv-btn--success:hover{background:var(--nv-success);filter:brightness(.94)}",
			".nv-btn--danger{background:var(--nv-danger);border-color:var(--nv-danger);color:#fff}",
			".nv-btn--danger:hover{background:var(--nv-danger);filter:brightness(.94)}",
			".nv-btn--quiet{background:transparent;color:var(--nv-muted)}",
			".nv-btn--quiet:hover{background:var(--nv-hover);color:var(--nv-fg)}",
			".nv-btn--grow{flex:1 1 0}",
			// Same place as the IP-phone notice, above the floating dialer.
			".navatel-overlay{position:fixed;inset-inline-end:16px;inset-block-end:84px;",
			"z-index:2300;width:340px;max-width:calc(100vw - 24px)}",
			".navatel-overlay__buttons{display:flex;gap:8px;flex:1 1 auto;min-width:0}",
			".navatel-overlay__buttons .nv-btn{flex:1 1 0}",
			".navatel-overlay__status{flex:0 0 auto;font-size:12px;color:var(--nv-muted);",
			"font-variant-numeric:tabular-nums;direction:ltr;letter-spacing:.5px}",
			".navatel-overlay__recipient:empty,.navatel-overlay__note:empty{visibility:hidden}",
			"@media (max-width:420px){.nv-card{inset-inline:12px;width:auto;max-width:none}}"
		].join("");
		document.head.appendChild(style);
	}

	function svgIcon(path) {
		var svg = document.createElementNS(SVG_NS, "svg");
		svg.setAttribute("viewBox", "0 0 24 24");
		svg.setAttribute("fill", "none");
		svg.setAttribute("aria-hidden", "true");
		svg.setAttribute("focusable", "false");
		var node = document.createElementNS(SVG_NS, "path");
		node.setAttribute("d", path);
		node.setAttribute("stroke", "currentColor");
		node.setAttribute("stroke-width", "1.7");
		node.setAttribute("stroke-linecap", "round");
		node.setAttribute("stroke-linejoin", "round");
		svg.appendChild(node);
		return svg;
	}

	function renderOverlay(state) {
		var ui = overlayNodes();
		if (!ui) {
			return;
		}
		var visible =
			state.phase === "incoming" || state.phase === "active" || state.phase === "ended";
		if (!visible) {
			ui.root.hidden = true;
			stopOverlayTimer();
			return;
		}
		ui.root.hidden = false;

		var caller = state.caller || {};
		// The caller line is the resolved label — a colleague by name, an outside party by
		// name and number — so a raw «98912…» is never the title of a call. The plain
		// number below it is dropped when the label already carries it.
		ui.caller.textContent = text(caller.label, text(caller.name, "ناشناس"));
		var shown = text(caller.display, text(caller.number, ""));
		ui.number.textContent = labelHoldsNumber(caller.label, shown) ? "" : shown;
		ui.recipient.textContent = text(caller.to, "") ? "به: " + text(caller.to, "") : "";
		ui.title.textContent = state.phase === "incoming" ? "تماس ورودی" : "تماس";

		ui.chip.hidden = false;
		if (state.phase === "ended") {
			ui.chip.textContent = "پایان یافت";
		} else if (state.phase === "active") {
			if (state.outgoing_state === "calling") {
				ui.chip.textContent = "در حال شماره‌گیری";
			} else if (state.outgoing_state === "ringing") {
				ui.chip.textContent = "در حال زنگ خوردن";
			} else {
				ui.chip.textContent = state.muted ? "بی‌صدا" : "در حال گفت‌وگو";
			}
		} else {
			ui.chip.textContent = "تلفن مرورگری";
		}

		// Closing is only offered where it is safe: a call this document does not own, or
		// a call that has already ended. An owned ringing call must be answered or rejected.
		ui.close.hidden = !(state.phase === "ended" || !state.session_owned);

		ui.note.textContent = overlayNote(state);
		overlayButtons(ui, state);
		renderOverlayStatus(ui, state);
	}

	// The controls, rebuilt only when the *set* of buttons changes.
	//
	// ``publish()`` runs on every answer the server sends — including the one triggered by
	// the focus event that fires the moment the operator switches to this tab to press a
	// button. Rebuilding the container on each of those answers destroys the very node the
	// pointer is on, so the click never completes and the button looks dead with no error
	// anywhere. An unchanged set is therefore left exactly as it is; only its labels are
	// updated in place.
	function overlayButtons(ui, state) {
		// Only the document that really holds the SIP session may offer a SIP control. A
		// mirrored popup in another tab cannot answer, reject, mute or hang up, so it
		// offers the one action that works there and a link to the tab that owns the call.
		var owned = Boolean(state.session_owned);
		var spec = [];
		if (state.phase === "incoming") {
			if (owned) {
				spec.push({
					id: "answer",
					label: "پاسخ",
					className: "nv-btn--success navatel-overlay__btn--primary",
					icon: PHONE_PATH,
					disabled: Boolean(state.rejecting),
					handler: function () {
						command("answer");
					}
				});
				spec.push({
					id: "reject",
					label: state.rejecting ? "در حال رد تماس…" : "رد تماس",
					className: "nv-btn--danger navatel-overlay__btn--danger",
					icon: PHONE_OFF_PATH,
					disabled: Boolean(state.rejecting),
					handler: function () {
						command("reject");
					}
				});
			} else {
				// The header × closes a popup this tab cannot act on; only the one real
				// action remains in the row.
				spec.push(openPhoneButton());
			}
		} else if (state.phase === "active") {
			if (owned) {
				if (state.outgoing_state !== "connected" && state.outgoing_state) {
					spec.push({
						id: "hangup",
						label: "قطع تماس",
						className: "nv-btn--danger navatel-overlay__btn--danger",
						icon: PHONE_OFF_PATH,
						handler: function () {
							command("hangup");
						}
					});
					return finishButtons(ui, spec);
				}
				spec.push({
					id: "mute",
					label: state.muted ? "باصدا" : "بی‌صدا",
					className: "nv-btn--quiet navatel-overlay__btn--quiet",
					icon: MIC_PATH,
					handler: function () {
						command("toggle-mute");
					}
				});
				spec.push({
					id: "hangup",
					label: "قطع تماس",
					className: "nv-btn--danger navatel-overlay__btn--danger",
					icon: PHONE_OFF_PATH,
					handler: function () {
						command("hangup");
					}
				});
			} else {
				spec.push(openPhoneButton());
			}
		} else {
			// Ended: the header × is the only control needed.
		}

		return finishButtons(ui, spec);
	}

	function finishButtons(ui, spec) {
		ui.actions.hidden = spec.length === 0;
		var signature = spec
			.map(function (item) {
				return item.id;
			})
			.join("|");
		if (signature !== ui.buttonIds) {
			ui.buttons.textContent = "";
			spec.forEach(function (item) {
				ui.buttons.appendChild(
					overlayButton(item.id, item.label, item.className, item.handler, item.icon)
				);
			});
			ui.buttonIds = signature;
			return;
		}
		spec.forEach(function (item, index) {
			var node = ui.buttons.children[index];
			if (!node) {
				return;
			}
			// The icon must survive a label change, so only the label node is rewritten.
			var labelNode = node.__label || node;
			if (labelNode.textContent !== item.label) {
				labelNode.textContent = item.label;
			}
			node.disabled = Boolean(item.disabled);
		});
	}

	function renderOverlayStatus(ui, state) {
		if (state.phase !== "active" || !state.started_at) {
			ui.status.textContent = "";
			stopOverlayTimer();
			return;
		}
		tickOverlayStatus(ui, state.started_at);
		if (!overlay.timer) {
			overlay.timer = window.setInterval(function () {
				if (phone.phase !== "active" || !phone.startedAt) {
					stopOverlayTimer();
					return;
				}
				tickOverlayStatus(ui, phone.startedAt);
			}, 1000);
		}
	}

	function tickOverlayStatus(ui, startedAt) {
		var seconds = Math.max(0, Math.floor((Date.now() - (startedAt || Date.now())) / 1000));
		ui.status.textContent = pad(Math.floor(seconds / 60)) + ":" + pad(seconds % 60);
	}

	// Hiding the card is all a mirrored tab may do: the call belongs to the tab that owns
	// the session, and that tab keeps showing it.
	function dismissOverlay() {
		if (phone.session) {
			return;
		}
		phone.phase = "idle";
		publish();
	}

	function openPhoneButton() {
		return {
			id: "open-phone",
			label: "باز کردن تلفن",
			className: "nv-btn--quiet navatel-overlay__btn--primary",
			icon: LINK_PATH,
			handler: function () {
				window.location.href = text(
					phone.boot && phone.boot.standalone_route,
					"/navatel_softphone"
				);
			}
		};
	}

	function overlayNote(state) {
		if (state.phase === "incoming" && !state.session_owned) {
			return "این تماس روی تب دیگری از همین مرورگر مدیریت می‌شود.";
		}
		if (state.phase === "active" && !state.session_owned) {
			return "این تماس روی تب دیگری از همین مرورگر فعال است.";
		}
		if (state.audio_blocked) {
			return "برای شنیدن صدا روی همین صفحه کلیک کنید — مرورگر پخش خودکار را مسدود کرده است";
		}
		if (state.renewal_pending) {
			return "تغییر «روش استفاده از تلفن» پس از پایان این تماس اعمال می‌شود";
		}
		if (state.rejecting) {
			return "در حال رد تماس…";
		}
		if (state.phase === "active" && !state.last_failure) {
			// A running call with nothing wrong and audible media: no note at all.
			return "";
		}
		return text(state.last_failure, "");
	}

	function overlayButton(id, label, extra, handler, iconPath) {
		var node = tag("button", "nv-btn navatel-overlay__btn " + extra);
		node.type = "button";
		node.id = id;
		if (iconPath) {
			node.appendChild(svgIcon(iconPath));
		}
		var labelNode = tag("span", "nv-btn__label");
		labelNode.textContent = label;
		node.appendChild(labelNode);
		node.__label = labelNode;
		node.addEventListener("click", handler);
		return node;
	}

	function stopOverlayTimer() {
		if (overlay && overlay.timer) {
			window.clearInterval(overlay.timer);
			overlay.timer = null;
		}
	}

	function pad(value) {
		return value < 10 ? "0" + value : String(value);
	}

	// ------------------------------------------------------- cross-tab roles

	function openChannel() {
		if (phone.channel || typeof window.BroadcastChannel !== "function") {
			return phone.channel;
		}
		try {
			phone.channel = new window.BroadcastChannel(CHANNEL_NAME);
			phone.channel.onmessage = function (event) {
				receive(event && event.data);
			};
		} catch (error) {
			phone.channel = null;
		}
		return phone.channel;
	}

	function broadcast(message) {
		if (!phone.channel) {
			return;
		}
		try {
			phone.channel.postMessage(message);
		} catch (error) {
			/* the channel is best effort; the local phone keeps working */
		}
	}

	function receive(message) {
		if (!message || !message.t) {
			return;
		}
		if (message.t === "hello") {
			if (phone.role === "primary") {
				broadcast({ t: "primary" });
				broadcast({ t: "state", state: publicState() });
				// A tab opened while a call is already running must see that call too:
				// otherwise the operator has a window that says nothing about the call the
				// browser is in the middle of, which reads like a lost call.
				if (phone.phase === "incoming" || phone.phase === "active") {
					publishCall("");
				}
			}
			return;
		}
		if (message.t === "primary" && phone.role !== "primary") {
			phone.sawPrimary = true;
			return;
		}
		if (phone.role === "primary") {
			if (message.t === "cmd") {
				runCommand(message.cmd, message.session_id);
			}
			return;
		}
		if (message.t === "state") {
			if (!phone.eligible || stale(message)) {
				// A tab that has been refused must not be told it is available: the tab
				// that sent this may still be looking at an answer from before the change.
				return;
			}
			var state = message.state || {};
			phone.lifecycle = state.lifecycle || phone.lifecycle;
			phone.registration = state.registration || phone.registration;
			phone.reason = state.reason || phone.reason;
			publish();
			return;
		}
		if (message.t === "call") {
			if (!phone.eligible || stale(message)) {
				return;
			}
			phone.phase = message.phase || phone.phase;
			phone.sessionId = message.session_id || phone.sessionId;
			phone.caller = message.caller || phone.caller;
			phone.startedAt = message.started_at || phone.startedAt;
			phone.muted = Boolean(message.muted);
			if (message.failure) {
				setFailure(message.failure, "remote");
			}
			publish();
		}
	}

	// A message about a decision that is no longer the local one is history, not state.
	function stale(message) {
		var sent = message.token || "";
		return Boolean(sent && token() && sent !== token());
	}

	function publicState() {
		var state = snapshot();
		return {
			lifecycle: state.lifecycle,
			registration: state.registration,
			reason: state.reason,
			token: token()
		};
	}

	function publishCall(failure) {
		broadcast({
			t: "call",
			phase: phone.phase,
			outgoing_state: phone.outgoingState,
			session_id: phone.sessionId,
			caller: phone.caller,
			started_at: phone.startedAt,
			muted: phone.muted,
			token: token(),
			failure: failure || ""
		});
	}

	function command(name) {
		if (phone.role === "primary") {
			runCommand(name, phone.sessionId);
			return;
		}
		// A follower shows the popup too; its buttons act on the primary's session.
		broadcast({ t: "cmd", cmd: name, session_id: phone.sessionId });
	}

	function electRole() {
		openChannel();
		if (!phone.eligible || phone.electionStarted) {
			// Electing twice would queue a second turn at the role lock.
			return;
		}
		phone.electionStarted = true;
		if (navigator.locks && typeof navigator.locks.request === "function") {
			// Until the lock is granted this tab is a follower, and it says so: it shows
			// the call popup from the primary's broadcasts and registers nothing itself.
			phone.role = "follower";
			publish();
			navigator.locks
				.request(ROLE_LOCK, { mode: "exclusive" }, function () {
					startPrimary();
					// The lock is held for as long as this promise is pending, so the next
					// tab waiting on it takes over the moment this document goes away.
					return new Promise(function (resolve) {
						phone.releaseRole = resolve;
					});
				})
				.catch(function () {
					// A browser that refuses the lock must not lose its phone.
					startPrimary();
				});
			return;
		}
		// No Web Locks: claim through the channel and let a deterministic id decide.
		broadcast({ t: "hello", id: phone.identity });
		phone.electionTimer = window.setTimeout(function () {
			if (phone.sawPrimary || phone.role === "primary") {
				startFollower();
				return;
			}
			var mine = phone.identity;
			var lowest = mine;
			(latestPeers() || []).concat([mine]).forEach(function (id) {
				if (id && id < lowest) {
					lowest = id;
				}
			});
			if (lowest === mine) {
				startPrimary();
			} else {
				startFollower();
			}
		}, ELECTION_MS);
	}

	var peers = {};
	var peerHandlerBound = false;

	function latestPeers() {
		return Object.keys(peers);
	}

	function bindPeerTracking() {
		openChannel();
		if (peerHandlerBound || !phone.channel) {
			return;
		}
		peerHandlerBound = true;
		var original = phone.channel.onmessage;
		phone.channel.onmessage = function (event) {
			var data = event && event.data;
			if (data && data.id) {
				peers[data.id] = Date.now();
			}
			if (original) {
				original(event);
			}
		};
	}

	function startPrimary() {
		if (phone.role === "primary" || phone.destroyed) {
			return;
		}
		phone.role = "primary";
		phone.reason = "";
		setLifecycle("connecting");
		publish();
		broadcast({ t: "primary" });
		register();
	}

	function startFollower() {
		if (phone.role === "follower" || phone.destroyed) {
			return;
		}
		phone.role = "follower";
		broadcast({ t: "hello" });
		publish();
	}

	// --------------------------------------------------------- registration

	function register() {
		if (phone.ua || phone.registering || phone.destroyed) {
			return;
		}
		if (!window.JsSIP) {
			setLifecycle("error");
			phone.reason = "کتابخانهٔ SIP مرورگر بارگذاری نشد.";
			publish();
			return;
		}
		if (!window.RTCPeerConnection) {
			setLifecycle("error");
			phone.reason = "این مرورگر WebRTC را پشتیبانی نمی‌کند.";
			publish();
			return;
		}
		phone.registering = true;
		setLifecycle("connecting");
		phone.reason = "";
		phone.registration = "registering";
		publish();

		// The decision is taken from the server, and taken again here: a tab that is
		// taking over the role may still be holding an answer from before a mode change.
		eligibleFromServer()
			.then(function (ok) {
				if (!ok) {
					// A refusal is a decision, not a transient failure: no retry, no
					// backoff, and the registration is dropped rather than held.
					phone.registering = false;
					applyStop();
					return null;
				}
				return fetchCredentials();
			})
			.catch(registrationFailed);
	}

	function fetchCredentials() {
		return postCredential(METHODS + ".get_my_softphone_credentials").then(function (
			credentials
		) {
			if (!credentials || !credentials.sip_password || !credentials.sip_username) {
				throw new Error("اعتبارنامهٔ SIP از سرور دریافت نشد.");
			}
			phone.registering = false;
			openSocket(credentials);
		}, registrationFailed);
	}

	function registrationFailed(error) {
		phone.registering = false;
		if (phone.destroyed) {
			return;
		}
		phone.registration = "registration_error";
		setLifecycle("error");
		setFailure(describe(error), "client");
		publish();
		scheduleReconnect();
	}

	function openSocket(credentials) {
		if (phone.destroyed) {
			// The document went away while the credential was in flight, so no user agent
			// is built and the value does not stay in the closure of a dead document.
			credentials.sip_password = "";
			return;
		}
		var config = {
			sockets: [new window.JsSIP.WebSocketInterface(credentials.wss_url)],
			uri: "sip:" + credentials.sip_username + "@" + credentials.sip_domain,
			password: credentials.sip_password,
			display_name: credentials.display_name || "",
			register: true,
			register_expires: credentials.register_expires,
			// An empty list is produced by the server when no STUN or TURN is configured.
			// Navatel supplied no relay, and none is invented here.
			pcConfig: credentials.pc_config || { iceServers: [] },
			// Session timers are a common interop problem with a new PBX. They can be
			// turned on deliberately once live audio is confirmed.
			session_timers: false,
			user_agent: "SmartProcess Navatel WebRTC"
		};

		var ua = new window.JsSIP.UA(config);

		// The UA keeps its own copy for re-registration. Dropping every other reference
		// keeps the plaintext out of anything else this file touches.
		config.password = "";
		credentials.sip_password = "";

		phone.ua = ua;
		// The registration is only valid for the decision it was built from.
		phone.uaToken = token();
		bindUaEvents(ua);
		ua.start();
	}

	function bindUaEvents(ua) {
		// Every handler belongs to the user agent it was bound to. Once that agent is
		// replaced or dropped, a late event from it must not overwrite the live state —
		// least of all a `disconnected` that would schedule a resurrection.
		function live() {
			return ua === phone.ua && !phone.destroyed;
		}
		ua.on("registered", function () {
			if (!live()) {
				return;
			}
			phone.attempt = 0;
			phone.registration = "registered";
			phone.reason = "";
			setLifecycle("available");
			publish();
			broadcast({ t: "state", state: publicState() });
		});
		ua.on("unregistered", function () {
			if (!live()) {
				return;
			}
			phone.registration = "ready";
			publish();
			broadcast({ t: "state", state: publicState() });
		});
		ua.on("registrationFailed", function (data) {
			if (!live()) {
				return;
			}
			var status = sipStatus(data && (data.response || data.message));
			phone.registration = "registration_error";
			setLifecycle("error");
			phone.reason = status
				? "سرور ثبت را نپذیرفت — " + status
				: "سرور ثبت را نپذیرفت — علت: " + text(data && data.cause, "دلیل نامشخص");
			setFailure(phone.reason, "registration");
			publish();
			broadcast({ t: "state", state: publicState() });
			scheduleReconnect();
		});
		ua.on("disconnected", function (data) {
			if (!live()) {
				return;
			}
			phone.registration = "registration_error";
			setLifecycle("disconnected");
			phone.reason = "ارتباط با سرور WSS قطع شد.";
			setFailure(text(data && data.error, phone.reason), "transport");
			publish();
			broadcast({ t: "state", state: publicState() });
			scheduleReconnect();
		});
		ua.on("newRTCSession", function (data) {
			if (!live()) {
				return;
			}
			if (data.originator === "remote") {
				incomingCall(data.session, data.request);
			} else {
				bindSession(data.session);
			}
		});
	}

	function scheduleReconnect() {
		if (phone.destroyed || phone.reconnectTimer) {
			return;
		}
		if (phone.attempt >= MAX_ATTEMPTS) {
			// Stop growing the interval and stop retrying: a stale registration storm is
			// worse than an honest «خطا». The operator can retry from the phone page.
			setLifecycle("error");
			publish();
			return;
		}
		var delay = BACKOFF_MS[Math.min(phone.attempt, BACKOFF_MS.length - 1)];
		phone.attempt += 1;
		setLifecycle("connecting");
		publish();
		phone.reconnectTimer = window.setTimeout(function () {
			phone.reconnectTimer = null;
			// register() re-reads the decision, so a retry after a mode change refuses
			// instead of resurrecting the registration.
			unregister(false).then(register);
		}, delay);
	}

	function teardownUa(explicit) {
		var ua = explicit || phone.ua;
		if (!ua) {
			return;
		}
		if (ua === phone.ua) {
			phone.ua = null;
			phone.uaToken = "";
		}
		try {
			ua.stop();
		} catch (error) {
			/* the socket is going away anyway */
		}
	}

	function disconnect() {
		phone.attempt = MAX_ATTEMPTS;
		clearReconnect();
		// The de-REGISTER is sent before the session is ended, so it still has a socket
		// to travel on: a manual disconnect must leave nothing on the registrar.
		unregister(false).then(endCall);
		phone.registration = "";
		setLifecycle("disconnected");
		phone.reason = "اتصال به‌صورت دستی قطع شد.";
		publish();
		broadcast({ t: "state", state: publicState() });
	}

	function clearReconnect() {
		if (phone.reconnectTimer) {
			window.clearTimeout(phone.reconnectTimer);
			phone.reconnectTimer = null;
		}
	}

	function reconnect() {
		phone.attempt = 0;
		clearReconnect();
		// A refusal can be the result of a setting someone just changed, so the manual
		// retry asks the server again instead of reusing the first answer.
		phone.boot = null;
		return unregister(false)
			.then(boot)
			.then(function () {
				reconcile();
			});
	}

	// --------------------------------------------------------------- sessions

	function incomingCall(session, request) {
		if (!phone.eligible) {
			// The extension is not this browser's any more, so it is not this browser's
			// call: it is declined instead of shown, and the owning device keeps it.
			declineSession(session, 480, "Temporarily Unavailable");
			return;
		}
		if (phone.session) {
			// One call at a time: a second incoming call is declined, not stacked.
			declineSession(session, REJECT_STATUS_CODE, REJECT_REASON);
			return;
		}
		var number = callerNumber(request);
		phone.sessionId += 1;
		phone.phase = "incoming";
		phone.caller = {
			number: number,
			display: number,
			name: "ناشناس",
			label: "",
			to: "",
			reference_doctype: "",
			reference_docname: ""
		};
		setFailure("", "");
		bindSession(session);
		publish();
		publishCall("");
		notifyIncoming(number);
		resolveCaller(number);
	}

	function callerNumber(request) {
		try {
			return text(request && request.from && request.from.uri && request.from.uri.user, "");
		} catch (error) {
			return "";
		}
	}

	function resolveCaller(number) {
		// The CRM name is a convenience, not a requirement: a failure here leaves
		// «ناشناس» and never blocks the call controls.
		apiGet(METHODS + ".describe_incoming_caller", { number: number || "" })
			.then(function (caller) {
				if (!caller || phone.phase !== "incoming") {
					return;
				}
				phone.caller = {
					number: text(caller.from_number, number || ""),
					display: text(caller.from_number_display, number || ""),
					name: text(caller.caller_name, "ناشناس"),
					// The same payload the server sends to the information popup of an
					// IP-phone call: one resolved wording for both popups.
					label: text(caller.party_label, ""),
					to: text(caller.internal_label, ""),
					reference_doctype: text(caller.reference_doctype, ""),
					reference_docname: text(caller.reference_docname, "")
				};
				publish();
				publishCall("");
			})
			.catch(function () {
				/* keeping the raw number is the honest fallback */
			});
	}

	function bindSession(session) {
		if (!session) {
			return;
		}
		// A new session is a new decision: nothing about the call before it may colour
		// this one, and no rejection is pending for it.
		phone.rejected = null;
		phone.closedSession = null;
		phone.closedClean = false;
		phone.rejecting = false;
		phone.session = session;
		attachRemoteAudio(session.connection);
		session.on("peerconnection", function (data) {
			attachRemoteAudio(data.peerconnection);
		});
		session.on("getusermediafailed", function () {
			phone.micUsed = false;
			setFailure("دسترسی به میکروفون داده نشد", "media");
			publish();
		});
		session.on("progress", function () {
			if (phone.session !== session) {
				return;
			}
			phone.outgoingState = "ringing";
			publish();
			publishCall("");
		});
		session.on("confirmed", function () {
			phone.micUsed = true;
			phone.phase = "active";
			phone.outgoingState = "connected";
			phone.startedAt = Date.now();
			setFailure("", "");
			publish();
			publishCall("");
		});
		session.on("failed", function (data) {
			phone.micUsed = false;
			if (phone.rejected !== session) {
				setFailure(describeFailure(data), text(data && data.originator, ""));
			}
			closeSession(session, describeFailure(data));
		});
		session.on("ended", function () {
			closeSession(session, "");
		});
		session.on("muted", function () {
			phone.muted = true;
			publish();
			publishCall("");
		});
		session.on("unmuted", function () {
			phone.muted = false;
			publish();
			publishCall("");
		});
	}

	function closeSession(session, failure) {
		if (phone.session !== session) {
			// JsSIP's ``_failed`` closes the session and emits ``ended``, then emits
			// ``failed`` — so the second event for a session that is already closed is
			// not a replay: it carries the reason the first one did not have. It may
			// therefore upgrade the card, but never for a call this document ended
			// itself, which is a completed action and not something to report.
			if (failure && !phone.closedClean && phone.closedSession === session) {
				phone.closedSession = null;
				setFailure(failure, "session");
				phone.phase = "ended";
				publish();
				publishCall(failure);
				scheduleEndedDismiss();
			}
			return;
		}
		clearRejectTimer();
		var rejected = phone.rejected === session;
		phone.rejected = null;
		phone.rejecting = false;
		var wasActive = phone.phase === "active";
		phone.session = null;
		phone.closedSession = session;
		phone.closedClean = rejected;
		phone.muted = false;
		phone.micUsed = false;
		phone.audioBlocked = false;
		phone.outgoingState = "";
		if (phone.audio) {
			phone.audio.srcObject = null;
		}
		// A call can fail while the phone itself stays registered, so the lifecycle is
		// never changed here: only a registration or transport problem does that.
		if (rejected) {
			// The operator's own rejection is a completed action, not a failure: the
			// caller stops ringing and the popup goes away without an error card.
			phone.phase = "idle";
		} else {
			phone.phase = failure ? "ended" : wasActive ? "ended" : "idle";
			if (failure && isMediaFailure(failure)) {
				phone.registration = phone.registration || "media_error";
			}
		}
		publish();
		publishCall(rejected ? "" : failure || "");
		if (phone.phase === "ended") {
			scheduleEndedDismiss();
		}
		if (phone.renewalPending) {
			// The decision turned negative while this call was live, and the call is the
			// last thing standing between the browser and the registrar.
			applyStop();
		}
	}

	function scheduleEndedDismiss() {
		if (phone.endedTimer) {
			window.clearTimeout(phone.endedTimer);
		}
		phone.endedTimer = window.setTimeout(function () {
			phone.endedTimer = null;
			if (phone.phase === "ended") {
				phone.phase = "idle";
				publish();
			}
		}, ENDED_VISIBLE_MS);
	}

	function endCall() {
		clearRejectTimer();
		phone.phase = "idle";
		phone.session = null;
		phone.muted = false;
		phone.rejecting = false;
		phone.rejected = null;
		phone.closedSession = null;
		phone.closedClean = false;
		publish();
	}

	function attachRemoteAudio(pc) {
		if (!pc || pc.__navatelAudioBound) {
			return;
		}
		pc.__navatelAudioBound = true;
		pc.addEventListener("track", function (event) {
			var stream = event.streams && event.streams[0];
			if (!stream) {
				return;
			}
			var audio = phone.audio || byId("navatel-remote-audio");
			if (!audio) {
				audio = tag("audio", null);
				audio.id = "navatel-remote-audio";
				audio.autoplay = true;
				audio.setAttribute("playsinline", "");
				document.body.appendChild(audio);
			}
			phone.audio = audio;
			audio.srcObject = stream;
			if (!audio.__navatelPlayBound) {
				audio.__navatelPlayBound = true;
				audio.addEventListener("playing", function () {
					if (phone.audioBlocked) {
						phone.audioBlocked = false;
						publish();
					}
				});
			}
			resumeAudio(audio);
		});
	}

	function resumeAudio(audio) {
		var play = audio.play();
		if (!play || typeof play.catch !== "function") {
			return;
		}
		play.catch(function () {
			// Autoplay can be refused until the operator interacts. The audio
			// element keeps the stream, so the next click starts playback.
			phone.audioBlocked = true;
			armAudioResume(audio);
			publish();
		});
	}

	function armAudioResume(audio) {
		if (audioResumeArmed) {
			return;
		}
		audioResumeArmed = true;
		document.addEventListener(
			"click",
			function () {
				audioResumeArmed = false;
				resumeAudio(audio);
			},
			{ once: true }
		);
	}

	// --------------------------------------------------------------- commands

	function runCommand(name, sessionId) {
		if (sessionId && phone.sessionId && sessionId !== phone.sessionId) {
			return;
		}
		if (name === "answer") {
			answerCall();
		} else if (name === "reject") {
			rejectCall();
		} else if (name === "hangup") {
			hangupCall();
		} else if (name === "toggle-mute") {
			toggleMute();
		}
	}

	function answerCall() {
		var session = phone.session;
		if (!session) {
			return;
		}
		if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
			setFailure("این مرورگر به میکروفون دسترسی نمی‌دهد (HTTPS لازم است)", "media");
			publish();
			return;
		}
		try {
			// JsSIP opens the microphone itself and reports a refusal as
			// `getusermediafailed` plus a `failed` event with a clear cause.
			session.answer({ mediaConstraints: AUDIO_ONLY });
			// The controls switch to the in-call set immediately; `confirmed` fills in
			// the duration, and a failure replaces this with the failure wording.
			phone.phase = "active";
			publish();
			publishCall("");
		} catch (error) {
			setFailure("پاسخ به تماس ناموفق بود — " + describe(error), "media");
			closeSession(session, phone.lastFailure);
		}
	}

	function rejectCall() {
		var session = phone.session;
		if (!session) {
			// This document does not own the call, so there is nothing here to reject.
			// The controls are only offered when a session is really local (see
			// renderOverlay), so this is a race rather than a normal path.
			setFailure("این تماس روی همین مرورگر فعال نیست.", "reject");
			publish();
			return;
		}
		if (phone.rejecting) {
			// A second click must not become a second reply: JsSIP raises
			// InvalidStateError on an already-terminated session.
			return;
		}
		// Remember that the *operator* rejected this session, so the events JsSIP is
		// about to emit are reported as a completed action and never as the caller
		// having rejected us.
		phone.rejected = session;
		phone.rejecting = true;
		if (!rejectSession(session, REJECT_STATUS_CODE, REJECT_REASON)) {
			// The reply was not sent, so the caller is still ringing. Keep the session,
			// keep the popup and keep the controls: the operator can try again.
			phone.rejected = null;
			phone.rejecting = false;
			publish();
			return;
		}
		publish();
		confirmRejection(session);
	}

	// The popup is deliberately NOT closed and the session is NOT dropped here. Only
	// JsSIP knows whether the reply left the browser, and it says so through `ended` and
	// `failed`. This timer covers the case where neither arrives, and reports it instead
	// of hiding a rejection that never happened.
	function confirmRejection(session) {
		clearRejectTimer();
		// JsSIP answers the question itself. ``terminate()`` on an incoming INVITE replies
		// to that INVITE and closes the session synchronously, which emits ``failed`` and
		// runs closeSession above; ``isEnded()`` is the same fact asked from the library's
		// own side. It is checked first so a rejection is never announced as unconfirmed
		// when JsSIP has already ended the session.
		if (sessionEnded(session) && phone.session === session) {
			closeSession(session, "");
			return;
		}
		phone.rejectTimer = window.setTimeout(function () {
			phone.rejectTimer = null;
			if (phone.session !== session) {
				return;
			}
			phone.rejecting = false;
			phone.rejected = null;
			setFailure("رد تماس تأیید نشد؛ دوباره تلاش کنید یا تماس را پاسخ دهید.", "reject");
			publish();
		}, REJECT_CONFIRM_MS);
	}

	function sessionEnded(session) {
		try {
			return typeof session.isEnded === "function" && session.isEnded();
		} catch (error) {
			return false;
		}
	}

	function clearRejectTimer() {
		if (phone.rejectTimer) {
			window.clearTimeout(phone.rejectTimer);
			phone.rejectTimer = null;
		}
	}

	// Replies to an incoming INVITE with ``statusCode``. Returns whether JsSIP accepted
	// the call, and never swallows a failure: JsSIP raises TypeError for a status code
	// outside 300–699 and InvalidStateError when the session is already gone, and both
	// mean the caller was NOT told anything.
	function rejectSession(session, statusCode, reason) {
		if (!session) {
			return false;
		}
		try {
			session.terminate({ status_code: statusCode, reason_phrase: reason });
			return true;
		} catch (error) {
			setFailure("رد تماس انجام نشد — " + describe(error), "reject");
			return false;
		}
	}

	// Declines a session this document should not own. There is no popup for it, so there
	// is nothing to report on, and a failure here changes nothing the operator can see.
	function declineSession(session, statusCode, reason) {
		if (!session) {
			return;
		}
		try {
			session.terminate({ status_code: statusCode, reason_phrase: reason });
		} catch (error) {
			/* the session is already gone, or it was never ours to answer */
		}
	}

	function hangupCall() {
		var session = phone.session;
		if (!session) {
			phone.phase = "idle";
			publish();
			return;
		}
		try {
			session.terminate();
		} catch (error) {
			closeSession(session, "");
		}
	}

	function toggleMute() {
		var session = phone.session;
		if (!session) {
			return;
		}
		try {
			if (phone.muted) {
				session.unmute();
			} else {
				session.mute();
			}
		} catch (error) {
			setFailure("تغییر وضعیت صدا ناموفق بود — " + describe(error), "media");
			publish();
		}
	}

	function sendTone(tone) {
		var session = phone.session;
		if (!session || typeof session.sendDTMF !== "function") {
			return false;
		}
		try {
			// JsSIP sends DTMF as SIP INFO, the method Navatel documents.
			session.sendDTMF(tone, { duration: 100, interToneGap: 500 });
			return true;
		} catch (error) {
			return false;
		}
	}

	// The call button may be pressed before the SIP registration has finished. Waiting a
	// few seconds is the honest behaviour; sending an INVITE first would only earn a
	// rejection the operator cannot act on.
	function whenRegistered() {
		if (phone.registration === "registered") {
			return Promise.resolve();
		}
		if (phone.registration !== "registering" && phone.registration !== "ready") {
			return Promise.reject(
				new Error("تلفن مرورگری ثبت نشده است؛ «تنظیمات تلفن من» را بررسی کنید.")
			);
		}
		return new Promise(function (resolve, reject) {
			var started = Date.now();
			var timer = window.setInterval(function () {
				if (phone.registration === "registered") {
					window.clearInterval(timer);
					resolve();
					return;
				}
				if (Date.now() - started > REGISTRATION_WAIT_MS) {
					window.clearInterval(timer);
					reject(new Error("ثبت تلفن مرورگری کامل نشد؛ چند لحظه بعد دوباره تلاش کنید."));
				}
			}, 200);
		});
	}

	function dial(number) {
		// The destination is shaped by the server with the shared dial format, so no
		// Iran-specific rule is hardcoded here and the SIP URI matches Click-to-Dial.
		return whenRegistered().then(function () {
			return apiGet(METHODS + ".get_dial_target", { number: number || "" }).then(function (target) {
				if (!target || !target.sip_uri) {
					throw new Error("شمارهٔ مقصد قابل تشخیص نبود.");
				}
				if (!phone.eligible) {
					throw new Error(text(phone.reason, "تلفن مرورگری برای این کاربر فعال نیست."));
				}
				if (phone.role !== "primary" || !phone.ua) {
					throw new Error("تلفن مرورگری در این تب ثبت نشده است.");
				}
				if (phone.session) {
					throw new Error("یک تماس دیگر در جریان است.");
				}
				var session = phone.ua.call(target.sip_uri, { mediaConstraints: AUDIO_ONLY });
				phone.sessionId += 1;
				phone.phase = "active";
				phone.outgoingState = "calling";
				phone.startedAt = 0;
				phone.caller = {
					number: text(target.dial_target, ""),
					display: text(target.dial_target, ""),
					name: text(target.dial_target, ""),
					reference_doctype: "",
					reference_docname: ""
				};
				bindSession(session);
				publish();
				publishCall("");
				return target;
			});
		});
	}

	// ---------------------------------------------------------- notifications

	function notificationState() {
		if (typeof window.Notification !== "function") {
			return "unsupported";
		}
		return window.Notification.permission;
	}

	function enableNotifications() {
		// Requested only from an explicit click, and never re-requested afterwards:
		// once the operator has answered the browser, the answer is final.
		if (typeof window.Notification !== "function") {
			phone.notifications = "unsupported";
			publish();
			return Promise.resolve("unsupported");
		}
		if (window.Notification.permission !== "default") {
			phone.notifications = window.Notification.permission;
			publish();
			return Promise.resolve(phone.notifications);
		}
		return window.Notification.requestPermission().then(function (result) {
			phone.notifications = result;
			publish();
			return result;
		});
	}

	function notifyIncoming(number) {
		// Secondary alert only: the in-app popup stays the primary surface, and this
		// fires only when the tab is not visible. The body carries the number alone —
		// a customer name must not sit on a lock screen.
		if (phone.notifications !== "granted" || !document.hidden) {
			return;
		}
		try {
			var shown = text(number, "");
			var notification = new window.Notification("تماس ورودی نواتل", {
				body: shown,
				tag: "navatel-incoming-call",
				renotify: true
			});
			notification.onclick = function () {
				try {
					window.focus();
					notification.close();
				} catch (error) {
					/* nothing useful can be shown while the page is going away */
				}
			};
		} catch (error) {
			/* a refused notification must never break the call */
		}
	}

	// ---------------------------------------------------------- page view

	function mountPageView() {
		if (!PAGE_MODE) {
			return;
		}
		var el = {
			status: byId("navatel-status"),
			registration: byId("navatel-registration"),
			reason: byId("navatel-reason"),
			message: byId("navatel-message"),
			connect: byId("navatel-connect"),
			disconnect: byId("navatel-disconnect"),
			destination: byId("navatel-destination"),
			dial: byId("navatel-dial"),
			mute: byId("navatel-mute"),
			hangup: byId("navatel-hangup"),
			answer: byId("navatel-answer"),
			reject: byId("navatel-reject"),
			incoming: byId("navatel-incoming"),
			incomingFrom: byId("navatel-incoming-from"),
			inCall: byId("navatel-incall"),
			callWith: byId("navatel-call-with"),
			duration: byId("navatel-duration"),
			dtmf: byId("navatel-dtmf"),
			config: byId("navatel-config"),
			diagnostics: byId("navatel-diagnostics"),
			notifications: byId("navatel-enable-notifications")
		};

		on(el.connect, function () {
			reconnect();
		});
		on(el.disconnect, function () {
			disconnect();
		});
		on(el.dial, function () {
			var target = el.destination ? el.destination.value : "";
			dial(target).then(function () {
				show(el, "درخواست تماس ارسال شد.", true);
			}).catch(function (error) {
				show(el, "تماس انجام نشد: " + describe(error), false);
			});
		});
		on(el.answer, function () {
			command("answer");
		});
		on(el.reject, function () {
			command("reject");
		});
		on(el.hangup, function () {
			command("hangup");
		});
		on(el.mute, function () {
			command("toggle-mute");
		});
		on(el.notifications, function () {
			enableNotifications().then(function (result) {
				show(el, "وضعیت اعلان مرورگر: " + result, result === "granted");
			});
		});
		buildTonePad(el);

		phone.listeners.push(function (state) {
			renderPage(el, state);
		});
		renderPage(el, snapshot());
	}

	function on(element, handler) {
		if (element) {
			element.addEventListener("click", handler);
		}
	}

	function show(el, message, ok) {
		if (!el || !el.message) {
			return;
		}
		el.message.textContent = message || "";
		el.message.style.color = ok === false ? "#b91c1c" : "#15803d";
	}

	function buildTonePad(el) {
		var container = el.dtmf;
		if (!container) {
			return;
		}
		DTMF_TONES.forEach(function (tone) {
			var node = button(null, tone, "navatel-tone");
			node.addEventListener("click", function () {
				if (!sendTone(tone)) {
					show(el, "تماس فعالی برای ارسال DTMF وجود ندارد.", false);
				}
			});
			container.appendChild(node);
		});
	}

	function renderPage(el, state) {
		if (el.status) {
			el.status.textContent = state.lifecycle_label || state.lifecycle;
		}
		if (el.registration) {
			el.registration.textContent = state.registration_label || "—";
		}
		if (el.reason) {
			el.reason.textContent = state.reason || "";
		}
		if (el.connect) {
			el.connect.disabled = !state.allowed;
		}
		if (el.disconnect) {
			el.disconnect.disabled = state.role !== "primary";
		}
		if (el.dial) {
			el.dial.disabled = state.role !== "primary" || state.lifecycle !== "available" || state.phase === "incoming";
		}
		var incoming = state.phase === "incoming";
		if (el.incoming) {
			el.incoming.hidden = !incoming;
		}
		if (el.answer) {
			// Only the document that really holds the session may answer or reject it.
			el.answer.disabled = !state.session_owned;
		}
		if (el.reject) {
			el.reject.disabled = !state.session_owned;
		}
		if (el.incomingFrom && incoming) {
			el.incomingFrom.textContent = text(
				(state.caller && state.caller.label) || "",
				(state.caller && state.caller.display) || (state.caller && state.caller.number) || ""
			);
		}
		var live = state.phase === "active";
		if (el.inCall) {
			el.inCall.hidden = !live;
		}
		if (el.callWith) {
			el.callWith.textContent = live
				? text(
						(state.caller && state.caller.label) || "",
						(state.caller && state.caller.name) || "تماس"
					)
				: "";
		}
		if (el.mute) {
			el.mute.textContent = state.muted ? "باصدا" : "بی‌صدا";
		}
		if (el.duration) {
			el.duration.textContent = live && state.started_at ? durationText(state.started_at) : "00:00";
		}
		syncPageTicker(el, live ? state.started_at : 0);
		renderConfigRows(el.config, state);
		renderDiagnostics(el.diagnostics, state);
		if (state.audio_blocked) {
			show(el, "برای شنیدن صدا روی همین صفحه کلیک کنید — مرورگر پخش خودکار را مسدود کرده است", false);
		}
		if (state.renewal_pending) {
			show(el, "تغییر «روش استفاده از تلفن» پس از پایان این تماس اعمال می‌شود", true);
		}
	}

	var pageTicker = null;

	function syncPageTicker(el, startedAt) {
		if (pageTicker) {
			window.clearInterval(pageTicker);
			pageTicker = null;
		}
		if (!startedAt || !el.duration) {
			return;
		}
		pageTicker = window.setInterval(function () {
			el.duration.textContent = durationText(startedAt);
		}, 1000);
	}

	function durationText(startedAt) {
		var seconds = Math.max(0, Math.floor((Date.now() - startedAt) / 1000));
		return pad(Math.floor(seconds / 60)) + ":" + pad(seconds % 60);
	}

	function renderConfigRows(container, state) {
		if (!container) {
			return;
		}
		var config = state.config || {};
		var rows = [
			["وضعیت اتصال", state.lifecycle_label || "—"],
			["نقش این تب", state.role === "primary" ? "تب اصلی (ثبت‌کننده)" : state.role === "follower" ? "تب پیرو (بدون ثبت)" : "—"],
			["نام کاربری SIP", state.sip_username || "—"],
			["روش استفاده از تلفن", state.device_mode || "—"],
			["مدت اعتبار ثبت (ثانیه)", config.register_expires || "—"]
		];
		if (state.can_diagnose) {
			rows = rows.concat([
				["آدرس WSS", config.wss_url || "—"],
				["دامنهٔ SIP", config.sip_domain || "—"],
				["صفحه‌کلید انتقال", config.transport || "—"],
				["کدک ترجیحی (اعلامی)", config.preferred_codec || "—"],
				["حالت DTMF", config.dtmf_mode || "—"],
				[
					"سرورهای ICE (STUN/TURN)",
					config.ice_server_count
						? String(config.ice_server_count)
						: "تنظیم نشده — فقط کاندیدهای مستقیم امتحان می‌شوند"
				]
			]);
		}
		container.textContent = "";
		rows.forEach(function (pair) {
			var item = document.createElement("li");
			item.textContent = pair[0] + ": " + pair[1];
			container.appendChild(item);
		});
	}

	function renderDiagnostics(container, state) {
		if (!container || !state.can_diagnose) {
			return;
		}
		var lines = [
			"نقش: " + state.role,
			"چرخه: " + state.lifecycle,
			"ثبت: " + (state.registration || "—"),
			"میکروفون استفاده شد: " + (state.mic_used ? "بله" : "خیر"),
			"اعلان مرورگر: " + state.notifications,
			"آخرین خطا: " + (state.last_failure || "—")
		];
		container.textContent = lines.join("\n");
	}

	// ------------------------------------------------------------------ init

	function boot() {
		if (phone.boot) {
			// A document that already answered once must not ask twice.
			return Promise.resolve(phone.boot);
		}
		var rendered = PAGE_MODE ? ssrState() : null;
		if (rendered) {
			// The page arrived with the server's own answer, so there is no second
			// question and no flash of an empty status.
			return Promise.resolve(applyBoot(rendered, true));
		}
		return apiGet(METHODS + ".get_my_softphone_state").then(function (state) {
			return applyBoot(state, true);
		});
	}

	function ssrState() {
		var node = byId("navatel-softphone-boot");
		if (!node) {
			return null;
		}
		try {
			var parsed = JSON.parse(node.textContent || "{}");
			return parsed && parsed.reason !== undefined ? parsed : null;
		} catch (error) {
			return null;
		}
	}

	function applyBoot(state, initial) {
		phone.boot = state || {};
		phone.eligible = Boolean(state && state.allowed);
		phone.notifications = notificationState();
		if (initial) {
			// The first answer decides the words; every later answer only corrects the
			// facts, because the browser is the side that observes a live registration.
			phone.lifecycle = phone.eligible ? "connecting" : "error";
			phone.reason = (state && state.reason_label) || "";
		} else if (!phone.eligible) {
			phone.reason = (state && state.reason_label) || phone.reason;
		}
		publish();
		return phone.boot;
	}

	function shutdown() {
		phone.destroyed = true;
		phone.eligible = false;
		clearReconnect();
		clearRejectTimer();
		if (phone.watchTimer) {
			window.clearInterval(phone.watchTimer);
			phone.watchTimer = null;
		}
		document.removeEventListener("visibilitychange", onVisible);
		window.removeEventListener("focus", onVisible);
		window.removeEventListener("online", onVisible);
		if (phone.endedTimer) {
			window.clearTimeout(phone.endedTimer);
		}
		if (phone.channel) {
			try {
				phone.channel.close();
			} catch (error) {
				/* the document is going away */
			}
		}
		// The document is being destroyed, so the de-REGISTER is sent now rather than
		// awaited: it is written to the socket synchronously, before it is closed.
		unregister(true);
		if (phone.releaseRole) {
			var release = phone.releaseRole;
			phone.releaseRole = null;
			release();
		}
	}

	function start() {
		silenceSipDebug();
		mountPageView();
		// The watch runs even for a refused tab: a user who switches «روش استفاده از
		// تلفن» back to «کامپیوتر / WebRTC» gets their browser phone without a reload.
		watchState();
		boot()
			.then(function () {
				reconcile();
				publish();
			})
			.catch(function (error) {
				phone.reason = describe(error);
				phone.lifecycle = "error";
				publish();
			});

		window.addEventListener("pagehide", shutdown);
		window.addEventListener("beforeunload", shutdown);
	}

	window.NavatelBrowserPhone = {
		state: snapshot,
		role: function () {
			return phone.role;
		},
		eligible: function () {
			return phone.eligible;
		},
		dial: dial,
		answer: function () {
			command("answer");
		},
		reject: function () {
			command("reject");
		},
		hangup: function () {
			command("hangup");
		},
		toggleMute: function () {
			command("toggle-mute");
		},
		sendTone: sendTone,
		connect: reconnect,
		disconnect: disconnect,
		enableNotifications: enableNotifications,
		subscribe: function (listener) {
			if (typeof listener !== "function") {
				return function () {};
			}
			phone.listeners.push(listener);
			listener(snapshot());
			return function () {
				phone.listeners = phone.listeners.filter(function (item) {
					return item !== listener;
				});
			};
		}
	};

	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", start);
	} else {
		start();
	}
})();
