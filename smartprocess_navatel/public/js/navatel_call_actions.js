// Navatel call actions: the informational IP-phone notice, and the one «تماس» action.
//
// Loaded by every shell the app supports — Frappe Desk (app_include_js), the Frappe CRM
// shell (the page_renderer hook) and /navatel_softphone — and it publishes exactly two
// globals:
//
//   window.NavatelCall          one call action, for every call button in the app
//   window.NavatelPhoneNotice   the informational popup for an incoming IP-phone call
//
// It owns no SIP session. The browser phone (navatel_softphone.js) is the only place a
// JsSIP user agent exists, and in «تلفن IP» mode the browser must not register at all.
// So this popup is information only: the desk phone rings, and the call is answered and
// ended there. No Answer/Reject control is ever shown here.
//
// The call action never decides the transport itself. It asks the server
// (``api.call_party``), which reads the signed-in user's own «روش استفاده از تلفن» and
// answers either «dial from the browser» or «Click-to-Dial over the Navatel REST API».
// One decision, one place, no surface re-implementing provider logic.
//
// Security rules this file must keep:
//   * every server value is written with textContent, never as HTML;
//   * no SIP credential is fetched, held or shown — this file never asks for one;
//   * a number is only ever dialled after the server has resolved it, and the server
//     accepts a choice only when it matches one of that party's own numbers;
//   * nothing business-related is written to the console or to browser storage.
(function () {
	"use strict";

	if (window.NavatelCall) {
		// A second copy of this file must never build a second socket or popup.
		return;
	}

	var API = "smartprocess_navatel.integrations.navatel.api";
	var NOTICE_EVENT = "navatel_phone_notice";
	// The wake-up the server publishes whenever «Navatel Settings» is saved. It carries no
	// data and is the whole invalidation contract of the cached settings below.
	var SETTINGS_EVENT = "navatel_settings_changed";
	var NOTICE_CLOSE_AFTER_MS = 6000;
	var TOAST_MS = 6000;

	// The socket.io client the site itself serves, so no vendored copy is needed.
	var REALTIME_SCRIPT = "/socket.io/socket.io.js";
	// How a start that failed outright is retried, and how long to wait between attempts.
	var REALTIME_ATTEMPTS = 3;
	var REALTIME_RETRY_MS = 5000;
	// How long Desk's own realtime client is given to build its socket, and how often it
	// is looked at meanwhile. Desk builds it milliseconds after this file has run, so the
	// wait is normally one tick; the bound only stops a site whose realtime is switched
	// off from polling for ever.
	var SOCKET_WAIT_ATTEMPTS = 20;
	var SOCKET_WAIT_MS = 250;

	// Route targets. CRM owns its own routes; everything else is a Desk form, which the
	// same browser session can open from any shell.
	var CRM_ROUTES = {
		"CRM Lead": "/crm/leads/",
		"CRM Deal": "/crm/deals/",
		"CRM Organization": "/crm/organizations/",
		Contact: "/crm/contacts/"
	};

	var realtimePromise = null;
	var realtimeClient = null;
	var notice = null;
	var picker = null;
	var uiSettingsPromise = null;
	var settingsSnapshot = null;
	// Set when the last answer may no longer be true, so the next decision re-reads it.
	var settingsStale = false;
	var ipPhoneListeners = [];

	// ---------------------------------------------------------------- this shell

	var CRM_SHELL_PATH = "/crm";

	// Which surface is this document? The CRM shell writes the marker itself — the app's
	// own page renderer injects it — so nothing is guessed from a URL CRM could change.
	// Every other document that loads this file is Desk, or a shell with neither.
	function shell() {
		if (window.NavatelShell) {
			return window.NavatelShell;
		}
		var path = window.location.pathname || "";
		if (path === CRM_SHELL_PATH || path.indexOf(CRM_SHELL_PATH + "/") === 0) {
			return "crm";
		}
		return window.frappe && window.frappe.ui ? "desk" : "other";
	}

	// ---------------------------------------------------------------- ui settings

	// The stable codes the server stores for «نمایش و اعلان تماس». The Persian wording lives
	// in the settings DocType and in the app's translation file; the browser only ever names
	// the codes, so a change of wording can never change what a saved row means.
	var SURFACE_BOTH = "navatel_both";
	var SURFACE_CRM = "navatel_crm";
	var SURFACE_ERPNEXT = "navatel_erpnext";
	var SURFACE_OFF = "navatel_off";

	// Read from the server and cached, because a call event must never wait for a network
	// round trip. The cache is not frozen for the life of the page, though: «نمایش و اعلان
	// تماس» is a site setting an operator changes while tabs are open, and a tab that kept
	// the scope it loaded with is exactly how a setting and its behaviour came apart —
	// «فقط CRM» still drawing the popup in Desk, and two shells of one site disagreeing.
	//
	// So there is one invalidation contract, and it is not a timer:
	//   * the server's own wake-up — one empty message on every settings save — re-reads
	//     at once, which keeps the answer warm for the call that follows;
	//   * returning to the tab after being away, regaining focus, or coming back online
	//     only marks the answer stale, so a wake-up that could not be delivered (a socket
	//     that was reconnecting at that exact moment) is covered without a request of its
	//     own. Nothing is polled, and an event on its own never re-reads.
	//
	// A failure is not fatal: the fallback is the documented default, which keeps the
	// surfaces an operator expects. What is never done is inventing a scope, or guessing
	// one from the user's device mode.
	function uiSettings() {
		if (!uiSettingsPromise || settingsStale) {
			settingsStale = false;
			uiSettingsPromise = api(API + ".call_ui_settings")
				.then(function (answer) {
					settingsSnapshot = answer || {};
					return settingsSnapshot;
				})
				.catch(function () {
					// The documented default, which keeps the surfaces an operator expects.
					settingsSnapshot = {
						popup_scope: SURFACE_BOTH,
						dialer_scope: SURFACE_BOTH,
						dial_actions_enabled: true
					};
					return settingsSnapshot;
				});
		}
		return uiSettingsPromise;
	}

	// «Navatel Settings» was saved, so the cached answer may no longer be true. The message
	// carries no data; the answer is one re-read, and only when a save happened.
	function onSettingsChanged() {
		settingsStale = false;
		uiSettingsPromise = null;
		uiSettings();
	}

	// The safety net for a wake-up that never arrived. A hidden tab is not marked: it has
	// no call surface on screen, and marking it would re-read for nothing.
	function markSettingsStale() {
		if (document.visibilityState === "hidden") {
			return;
		}
		settingsStale = true;
	}

	// The last answer the server gave, if it has arrived. Synchronous on purpose: a CRM
	// Form Script builds its action list in one pass, and a button the site has turned off
	// must not be offered at all. A snapshot that has not arrived yet answers an empty
	// object, which reads as «allowed» — today's behaviour, and the server refuses the
	// call either way, with the real reason.
	function cachedSettings() {
		return settingsSnapshot;
	}

	// One rule for «where may this surface appear», used by the notice and the dialer alike,
	// so the two can never disagree about what a scope means. It is the browser's copy of
	// ``mapping.surface_allows``: a page that is neither CRM nor Desk is «other» and is not
	// covered by «در CRM و ERPNext».
	function surfaceAllowedHere(scope) {
		if (scope === SURFACE_OFF) {
			return false;
		}
		if (scope === SURFACE_BOTH) {
			return true;
		}
		var current = shell();
		if (current === "crm") {
			return scope === SURFACE_CRM;
		}
		if (current === "desk") {
			return scope === SURFACE_ERPNEXT;
		}
		return false;
	}

	function popupAllowedHere(settings) {
		return surfaceAllowedHere(text(settings && settings.popup_scope, SURFACE_BOTH));
	}

	// ---------------------------------------------------------------- api helpers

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

	function readResponse(response) {
		return response
			.json()
			.catch(function () {
				return {};
			})
			.then(function (body) {
				if (!response.ok) {
					throw new Error(serverMessage(body) || "HTTP " + response.status);
				}
				return body && Object.prototype.hasOwnProperty.call(body, "message") ? body.message : body;
			});
	}

	// POST with the session and the CSRF token. Desk has frappe.call; the CRM shell is a
	// bare SPA, so the same request is made with fetch there.
	function api(method, args) {
		var url = "/api/method/" + method;
		if (window.frappe && typeof window.frappe.call === "function") {
			return window.frappe.call({ method: method, type: "POST", args: args || {} }).then(function (response) {
				return response && response.message;
			});
		}
		return fetch(url, {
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

	function text(value, fallback) {
		var raw = value === null || value === undefined ? "" : String(value);
		var trimmed = raw.trim();
		return trimmed || fallback || "";
	}

	// ---------------------------------------------------------------- realtime

	// Desk already runs Frappe's realtime client, so it is reused and no second socket is
	// opened. The CRM shell is a bare SPA with neither that client nor a global socket,
	// and Frappe's own socket.io server serves the matching client script — so the
	// browser loads it from the site itself instead of a vendored copy.
	//
	// Either way the connection is same-origin. The front end that served this page is
	// the one that proxies /socket.io, so it is the only address guaranteed to reach this
	// site: no other host, and no bare socket.io port, is ever used. That is what keeps
	// one file correct on the public domain and on a local address with an explicit port
	// alike — ``localhost:9000`` is never right, because nothing is listening there.
	function realtime() {
		if (realtimeClient) {
			return Promise.resolve(realtimeClient);
		}
		if (realtimePromise) {
			return realtimePromise;
		}
		realtimePromise = openRealtime().then(
			function (client) {
				realtimeClient = client;
				return client;
			},
			function () {
				// A shell without a socket simply gets no informational popup; the
				// notification row in the CRM panel still arrives.
				return null;
			}
		);
		return realtimePromise;
	}

	function openRealtime() {
		var existing = window.frappe && window.frappe.realtime;
		if (existing && typeof existing.on === "function") {
			// Desk's own client, but only once it really holds a socket. Frappe's ``on``
			// is ``if (this.socket) this.socket.on(...)``: with no socket yet it reports
			// nothing and attaches nothing, and Desk builds that socket a few
			// milliseconds after this file has run. Binding blind therefore succeeds in
			// silence, does nothing, and costs the popup for the whole page — which is
			// exactly what happened in Desk. The socket is waited for instead.
			return whenSocketReady(existing).then(function () {
				return existing;
			});
		}
		return loadScript(REALTIME_SCRIPT).then(function () {
			if (typeof window.io !== "function") {
				throw new Error("socket.io client unavailable");
			}
			// The site's name is the socket namespace, and the realtime server refuses any
			// other one. Desk exposes it as ``frappe.boot.sitename``; the CRM shell prints
			// every boot key as a bare global (``window.sitename``) and defines no
			// ``window.frappe`` at all, so the older lookups returned "" there and the
			// socket joined namespace ``/`` — rejected as "Invalid namespace", and the popup
			// never arrived. Never derive it from the address bar: public host and site
			// name differ.
			var sitename =
				(window.frappe && window.frappe.boot && window.frappe.boot.sitename) ||
				window.site_name ||
				window.sitename ||
				"";
			if (!sitename) {
				// Fail loudly instead of holding a socket that can never receive a popup.
				// ``bindNotice`` retries the whole attempt a few times.
				throw new Error("site name unavailable for the realtime namespace");
			}
			// The page's own origin, and nothing else: the same host and scheme that
			// served this document, with nginx in front of /socket.io as well. A socket
			// pointed anywhere else (a bare socket.io port, another host) is a connection
			// the browser cannot make and the popup never arrives.
			var socket = window.io(pageOrigin() + "/" + sitename, {
				withCredentials: true,
				// This socket carries the incoming-call popup for as long as the tab
				// lives, so it keeps trying: a tab that loses the network for a minute
				// must not lose the next call for the rest of the day.
				reconnectionAttempts: Infinity
			});
			// Only the surface this file needs: the rest of frappe.realtime is not
			// re-implemented here.
			return {
				on: function (event, handler) {
					socket.on(event, handler);
				}
			};
		});
	}

	// A client that is ready to be listened to: its socket exists, so ``on`` really
	// attaches. Waited for briefly and with a bound, and a wait that runs out is reported
	// as a failure — never as a success — so the caller starts over instead of recording
	// a listener it never got.
	function whenSocketReady(client) {
		if (client.socket) {
			return Promise.resolve(client);
		}
		return new Promise(function (resolve, reject) {
			var attempts = 0;
			var check = function () {
				if (client.socket) {
					resolve(client);
					return;
				}
				attempts += 1;
				if (attempts >= SOCKET_WAIT_ATTEMPTS) {
					reject(new Error("the realtime client has no socket yet"));
					return;
				}
				window.setTimeout(check, SOCKET_WAIT_MS);
			};
			check();
		});
	}

	// This document's own origin, or nothing. A served page always has one; a document
	// opened from disk has none and could not reach a site anyway, so it is refused
	// instead of guessed at.
	function pageOrigin() {
		var origin = window.location && window.location.origin;
		if (!origin || origin === "null") {
			throw new Error("page has no origin to connect back to");
		}
		return origin;
	}

	function loadScript(src) {
		return new Promise(function (resolve, reject) {
			var existing = document.querySelector('script[src="' + src + '"]');
			if (existing && existing.getAttribute("data-loaded") === "1") {
				resolve();
				return;
			}
			if (existing && existing.getAttribute("data-failed") !== "1") {
				existing.addEventListener("load", resolve);
				existing.addEventListener("error", reject);
				return;
			}
			if (existing && existing.parentNode) {
				// A tag that failed once is dropped, so that a retry really retries
				// instead of waiting for a load event that will never come again.
				existing.parentNode.removeChild(existing);
			}
			var node = document.createElement("script");
			node.src = src;
			node.async = true;
			node.addEventListener("load", function () {
				node.setAttribute("data-loaded", "1");
				resolve();
			});
			node.addEventListener("error", function () {
				node.setAttribute("data-failed", "1");
				reject(new Error("could not load " + src));
			});
			document.head.appendChild(node);
		});
	}

	// ---------------------------------------------------------------- record links

	function recordUrl(doctype, docname) {
		if (!doctype || !docname) {
			return "";
		}
		var crm = CRM_ROUTES[doctype];
		if (crm) {
			return crm + encodeURIComponent(docname);
		}
		return "/app/" + doctype.toLowerCase().replace(/[^a-z0-9]+/g, "-") + "/" + encodeURIComponent(docname);
	}

	// ---------------------------------------------------------------- toasts

	function announce(message, ok, helpers) {
		var text_ = text(message, "");
		if (!text_) {
			return;
		}
		var toast = (helpers && helpers.toast) || window.toast;
		if (toast && toast.error) {
			if (ok === false) {
				toast.error(text_);
			} else {
				toast.success(text_);
			}
			return;
		}
		if (window.frappe && typeof window.frappe.show_alert === "function") {
			window.frappe.show_alert({
				message: text_,
				indicator: ok === false ? "red" : "green"
			});
			return;
		}
		transientCard(text_, ok);
	}

	// The last resort, for a shell with no toast of its own. Text nodes only.
	function transientCard(message, ok) {
		ensureStyle("navatel-toast-style", [
			".navatel-toast{position:fixed;inset-inline-end:16px;inset-block-start:16px;z-index:2400;",
			"max-width:360px;background:#fff;border:1px solid #d1d8dd;border-radius:10px;",
			"box-shadow:0 10px 26px rgba(0,0,0,.14);padding:10px 14px;font-family:inherit;",
			"direction:rtl;text-align:right;font-size:13px;color:#1f2937}"
		]);
		var node = document.createElement("div");
		node.className = "navatel-toast";
		node.setAttribute("role", "status");
		node.textContent = message;
		if (ok === false) {
			node.style.color = "#b91c1c";
		}
		document.body.appendChild(node);
		window.setTimeout(function () {
			if (node.parentNode) {
				node.parentNode.removeChild(node);
			}
		}, TOAST_MS);
	}

	// ---------------------------------------------------------------- the «تماس» action

	// options: { reference_doctype, reference_docname, phone?, toast? }
	function dial(options, helpers) {
		var settings = options || {};
		var hasRecord = Boolean(settings.reference_doctype && settings.reference_docname);
		var typed = text(settings.phone, "");
		if (!hasRecord && !typed) {
			// A record to resolve a number from, or a number typed into the dialer. One of
			// the two is always required, and neither is invented here.
			announce("برای تماس، یک رکورد یا یک شمارهٔ مقصد لازم است.", false, helpers);
			return Promise.resolve(null);
		}
		return api(API + ".call_party", {
			reference_doctype: settings.reference_doctype || "",
			reference_docname: settings.reference_docname || "",
			phone: settings.phone || ""
		})
			.then(function (answer) {
				if (answer && answer.needs_selection) {
					return chooseNumber(answer.numbers).then(function (chosen) {
						if (!chosen) {
							return null;
						}
						settings.phone = chosen;
						return dial(settings, helpers);
					});
				}
				return placeCall(answer, helpers);
			})
			.catch(function (error) {
				announce(describe(error), false, helpers);
				return null;
			});
	}

	function placeCall(answer, helpers) {
		// The server chose the transport from this user's own device mode, so exactly one
		// of these two branches is ever taken.
		if (answer && answer.mode === "webrtc") {
			var phone = window.NavatelBrowserPhone;
			if (!phone || typeof phone.dial !== "function") {
				announce("تلفن مرورگری در این صفحه بارگذاری نشده است.", false, helpers);
				return null;
			}
			if (answer.browser_ready === false) {
				announce(
					"تلفن مرورگری برای شما فعال نیست. «روش استفاده از تلفن» را بررسی کنید یا از «تنظیمات تلفن من» استفاده کنید.",
					false,
					helpers
				);
				return null;
			}
			return phone
				.dial(answer.destination)
				.then(function () {
					announce("تماس از تلفن مرورگری آغاز شد.", true, helpers);
					return answer;
				})
				.catch(function (error) {
					announce(describe(error), false, helpers);
					return null;
				});
		}
		announce((answer && answer.message) || "درخواست تماس ارسال شد.", true, helpers);
		return answer;
	}

	function describe(error) {
		if (!error) {
			return "دلیل نامشخص";
		}
		if (error.messages && error.messages.length) {
			return text(error.messages[0], "دلیل نامشخص");
		}
		return text(error.message, "دلیل نامشخص");
	}

	// ---------------------------------------------------------------- number selector

	// The numbers come from the server, already normalised and already permission
	// filtered, so the operator only ever chooses between numbers they may see.
	function chooseNumber(numbers) {
		if (!numbers || !numbers.length) {
			return Promise.resolve("");
		}
		if (numbers.length === 1) {
			return Promise.resolve(text(numbers[0].number, ""));
		}
		return new Promise(function (resolve) {
			closeNumberPicker();
			ensureStyle("navatel-picker-style", [
				".navatel-picker{position:fixed;inset:0;z-index:2500;background:rgba(15,23,42,.35);",
				"display:flex;align-items:center;justify-content:center;font-family:inherit;direction:rtl}",
				".navatel-picker__card{background:#fff;border-radius:12px;padding:16px 18px;min-width:280px;",
				"max-width:92vw;box-shadow:0 18px 44px rgba(0,0,0,.24);text-align:right}",
				".navatel-picker__title{font-size:14px;font-weight:600;margin-bottom:10px}",
				".navatel-picker__btn{display:block;width:100%;margin-bottom:8px;cursor:pointer;",
				"border:1px solid #d1d8dd;background:#f8f9fa;border-radius:8px;padding:8px 12px;",
				"font-size:13px;font-family:inherit;text-align:right}",
				".navatel-picker__btn:hover{background:#eef4fb;border-color:#2490ef}",
				".navatel-picker__meta{font-size:11px;color:#6b7280;display:block;margin-top:2px}"
			]);
			var root = document.createElement("div");
			root.className = "navatel-picker";
			root.setAttribute("role", "dialog");
			root.setAttribute("aria-modal", "true");

			var card = document.createElement("div");
			card.className = "navatel-picker__card";
			var title = document.createElement("div");
			title.className = "navatel-picker__title";
			title.textContent = "شمارهٔ مورد نظر را انتخاب کنید";
			card.appendChild(title);

			numbers.forEach(function (row) {
				var node = document.createElement("button");
				node.type = "button";
				node.className = "navatel-picker__btn";
				var main = document.createElement("span");
				main.textContent = text(row.display, text(row.number, ""));
				node.appendChild(main);
				var meta = document.createElement("span");
				meta.className = "navatel-picker__meta";
				meta.textContent = text(row.label, "") || text(row.number, "");
				node.appendChild(meta);
				node.addEventListener("click", function () {
					var chosen = text(row.number, "");
					closeNumberPicker();
					resolve(chosen);
				});
				card.appendChild(node);
			});

			var cancel = document.createElement("button");
			cancel.type = "button";
			cancel.className = "navatel-picker__btn";
			cancel.textContent = "انصراف";
			cancel.addEventListener("click", function () {
				closeNumberPicker();
				resolve("");
			});
			card.appendChild(cancel);

			root.appendChild(card);
			root.addEventListener("click", function (event) {
				if (event.target === root) {
					closeNumberPicker();
					resolve("");
				}
			});
			document.body.appendChild(root);
			picker = { root: root, resolve: resolve };
		});
	}

	function closeNumberPicker() {
		if (picker) {
			if (picker.root && picker.root.parentNode) {
				picker.root.parentNode.removeChild(picker.root);
			}
			picker = null;
		}
	}

	// ---------------------------------------------------------------- IP-phone notice

	function ensureStyle(id, rules) {
		if (document.getElementById(id)) {
			return;
		}
		var style = document.createElement("style");
		style.id = id;
		style.textContent = Array.isArray(rules) ? rules.join("") : rules;
		document.head.appendChild(style);
	}

	// Does the display string already contain the number? Then it is not repeated.
	function labelHoldsNumber(label, number) {
		if (!label || !number) {
			return false;
		}
		return label.indexOf(number) !== -1;
	}

	var NOTICE_TITLES = {
		ringing: "تماس ورودی",
		answer: "پاسخ داده شد",
		hangup: "تماس پایان یافت"
	};

	function ensureNoticeStyle() {
		ensureStyle("navatel-notice-style", [
			// Shared with the WebRTC overlay (navatel_softphone.js). Same id, so whichever
			// surface loads first installs it once and both use identical tokens.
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
			".nv-meta--warn{color:var(--nv-danger)}",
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
			// Sit above the floating dialer launcher (bottom 18 + 52 + 12) so the two
			// surfaces never cover each other. Physical left, like the launcher.
			".navatel-notice{position:fixed;inset-inline-end:16px;inset-block-end:84px;",
			"z-index:2200;width:340px;max-width:calc(100vw - 24px)}",
			"@media (max-width:420px){.nv-card{inset-inline:12px;width:auto;max-width:none}}"
		]);
	}

	var SVG_NS = "http://www.w3.org/2000/svg";
	var PHONE_PATH =
		"M7.7 3.6 L9.4 7 A1.6 1.6 0 0 1 9.1 8.9 L7.7 10.2 " +
		"A13.4 13.4 0 0 0 13.8 16.3 L15.1 14.9 A1.6 1.6 0 0 1 17 14.6 " +
		"L20.4 16.3 A1.6 1.6 0 0 1 21.3 17.8 L21.3 20.1 A2 2 0 0 1 19.1 22.1 " +
		"A17.6 17.6 0 0 1 3.5 5.8 A2 2 0 0 1 5.5 3.6 Z";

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

	function uiElement(name, className, content) {
		var node = document.createElement(name);
		if (className) {
			node.className = className;
		}
		if (content !== undefined && content !== null) {
			node.textContent = content;
		}
		return node;
	}

	function noticeNodes() {
		if (notice) {
			return notice;
		}
		ensureNoticeStyle();

		var root = uiElement("div", "nv-card navatel-notice");
		root.id = "navatel-phone-notice";
		root.setAttribute("role", "status");
		root.setAttribute("aria-live", "polite");
		root.setAttribute("dir", "rtl");
		root.hidden = true;

		var head = uiElement("div", "nv-head navatel-notice__head");
		var heading = uiElement("div", "nv-heading");
		var title = uiElement("span", "nv-title navatel-notice__title", "تماس ورودی");
		var mode = uiElement("span", "nv-chip navatel-notice__mode", "تلفن IP");
		heading.appendChild(title);
		heading.appendChild(mode);

		var close = uiElement("button", "nv-iconbtn navatel-notice__close", "×");
		close.type = "button";
		close.setAttribute("aria-label", "بستن اعلان تماس");
		close.title = "بستن";
		close.addEventListener("click", dismissNotice);
		head.appendChild(heading);
		head.appendChild(close);

		var body = uiElement("div", "nv-body");
		var callerRow = uiElement("div", "nv-caller");
		var avatar = uiElement("span", "nv-avatar");
		avatar.appendChild(svgIcon(PHONE_PATH));
		var callerText = uiElement("div", "nv-caller__text");
		var caller = uiElement("div", "nv-name navatel-notice__caller");
		var number = uiElement("div", "nv-number navatel-notice__number");
		callerText.appendChild(caller);
		callerText.appendChild(number);
		callerRow.appendChild(avatar);
		callerRow.appendChild(callerText);

		var meta = uiElement("div", "nv-meta navatel-notice__meta");
		var note = uiElement("div", "nv-note navatel-notice__note");
		var actions = uiElement("div", "nv-actions navatel-notice__actions");

		body.appendChild(callerRow);
		body.appendChild(meta);
		body.appendChild(note);
		body.appendChild(actions);
		root.appendChild(head);
		root.appendChild(body);
		document.body.appendChild(root);

		notice = {
			root: root,
			title: title,
			mode: mode,
			close: close,
			caller: caller,
			number: number,
			meta: meta,
			note: note,
			actions: actions,
			closeTimer: null
		};
		return notice;
	}

	function dismissNotice() {
		if (!notice) {
			return;
		}
		if (notice.closeTimer) {
			window.clearTimeout(notice.closeTimer);
			notice.closeTimer = null;
		}
		notice.root.hidden = true;
	}

	function noticeLink(url, label) {
		var node = uiElement("a", "nv-btn nv-btn--quiet nv-btn--grow navatel-notice__btn");
		node.href = url;
		node.appendChild(svgIcon(PHONE_PATH));
		node.appendChild(uiElement("span", "nv-btn__label", label));
		return node;
	}

	function renderNotice(data) {
		var ui = noticeNodes();
		var kind = text(data.event_type, "ringing").toLowerCase();
		ui.root.hidden = false;
		ui.title.textContent = NOTICE_TITLES[kind] || "تماس ورودی";
		ui.mode.textContent = kind === "hangup" ? "پایان یافت" : "تلفن IP";

		var label = text(data.party_label, text(data.party_name, ""));
		ui.caller.textContent = label || "شماره ناشناس";
		var shown = text(data.party_number, "");
		ui.number.textContent = labelHoldsNumber(label, shown) ? "" : shown;

		// One short meta line: who the call reached, or that it is internal. The technical
		// sentence lives in its own line below and is never mixed into this one.
		var meta = [];
		if (text(data.internal_label, "")) {
			meta.push("به: " + text(data.internal_label, ""));
		}
		if (data.party_internal) {
			meta.push("تماس داخلی");
		}
		if (data.party_ambiguous) {
			meta.push("چند مخاطب با این شماره ثبت شده است");
		}
		ui.meta.textContent = meta.join(" · ");
		ui.meta.className =
			"nv-meta navatel-notice__meta" + (data.party_ambiguous ? " nv-meta--warn" : "");

		ui.note.textContent = kind === "hangup" ? "" : "کنترل تماس روی تلفن IP انجام می‌شود";

		ui.actions.textContent = "";
		var url = recordUrl(data.reference_doctype, data.reference_docname);
		if (url) {
			var isCrm = Object.prototype.hasOwnProperty.call(CRM_ROUTES, text(data.reference_doctype, ""));
			ui.actions.appendChild(
				noticeLink(url, isCrm ? "مشاهدهٔ مخاطب" : "مشاهدهٔ طرف حساب")
			);
			ui.actions.hidden = false;
		} else {
			// No action row at all: an empty row is dead height, and the close control is
			// already in the header.
			ui.actions.hidden = true;
		}
	}

	function onNotice(data) {
		if (!data || data.mode !== "ip_phone") {
			return;
		}
		// A surface that is following a call it does not control — the dialer showing an
		// outgoing IP-phone call, for instance — hears every event, in every shell: that
		// is that surface's own call, not a popup. Only the popup obeys the scope below.
		ipPhoneListeners.slice().forEach(function (listener) {
			try {
				listener(data);
			} catch (error) {
				// One broken listener must never stop the others, or the popup.
			}
		});
		uiSettings().then(function (settings) {
			if (!popupAllowedHere(settings)) {
				return;
			}
			renderIpNotice(data);
		});
	}

	// The popup itself, drawn only where «نمایش اعلان تماس در» allows it.
	function renderIpNotice(data) {
		if (data.event_type === "hangup") {
			renderNotice(data);
			var ui = noticeNodes();
			if (ui.closeTimer) {
				window.clearTimeout(ui.closeTimer);
			}
			ui.closeTimer = window.setTimeout(dismissNotice, NOTICE_CLOSE_AFTER_MS);
			return;
		}
		renderNotice(data);
	}

	// The notice listener and the settings wake-up, attached exactly once per document
	// however many attempts it takes: a second notice listener would draw the popup twice
	// for one call, and a second wake-up would re-read the settings twice on every save.
	// The flag records listeners that a ready client really accepted — never merely an
	// attempt that was made, because an attempt Frappe's client quietly drops must stay
	// retryable.
	var noticeBound = false;
	var noticeAttempts = 0;

	function attachListeners(client) {
		if (noticeBound) {
			return;
		}
		noticeBound = true;
		client.on(NOTICE_EVENT, onNotice);
		client.on(SETTINGS_EVENT, onSettingsChanged);
	}

	function bindNotice() {
		realtime().then(function (client) {
			if (client) {
				attachListeners(client);
				return;
			}
			// The socket could not be started at all. The client script or the network may
			// only have been briefly unavailable, so the attempt is repeated a few times
			// before this page gives up on the informational popup. The notification row
			// in the CRM panel is a separate channel and still arrives either way.
			noticeAttempts += 1;
			if (noticeAttempts > REALTIME_ATTEMPTS) {
				return;
			}
			// Let the next attempt open a client of its own instead of reusing the
			// cached failure.
			realtimePromise = null;
			window.setTimeout(bindNotice, REALTIME_RETRY_MS);
		});
	}

	// ---------------------------------------------------------------- public surface

	window.NavatelCall = {
		// One call action for every call button in the app: a record call, a call-back
		// and a number typed into the dialer all arrive here and take the same route.
		dial: dial,
		// The numbers of one party, for a surface that wants its own selector.
		numbers: function (reference_doctype, reference_docname) {
			return api(API + ".party_numbers", {
				reference_doctype: reference_doctype,
				reference_docname: reference_docname
			});
		},
		// The phonebook, and «who is this number?». Both are the server's own answer under
		// the caller's own permissions; this file adds no matching of its own.
		search: function (query, limit) {
			return api(API + ".search_phonebook", { query: query || "", limit: limit || 0 });
		},
		identify: function (number) {
			return api(API + ".lookup_number", { number: number || "" });
		},
		// «نمایش اعلان تماس در» and the rest, cached and re-read when the server says the
		// settings were saved, so a scope changed while a tab is open reaches that tab.
		settings: uiSettings,
		// The same answer, synchronously, for a caller that must decide in one pass: the
		// CRM Form Scripts build their action list that way.
		cachedSettings: cachedSettings,
		shell: shell,
		// One shared rule for «may this surface appear in this shell?». A surface asks it
		// rather than comparing scopes itself, so there is only one copy of the rule.
		surfaceAllowed: surfaceAllowedHere,
		// The state of the call this browser is holding, if it holds one. Returns an
		// unsubscribe function, and does nothing at all when the browser phone is absent
		// — which is exactly the case in «تلفن IP» mode.
		onCallState: function (listener) {
			var phone = window.NavatelBrowserPhone;
			if (!phone || typeof phone.subscribe !== "function") {
				return function () {};
			}
			return phone.subscribe(listener);
		},
		// The informational IP-phone events, so a surface can follow a call it does not
		// control without opening a second socket.
		onIpPhoneEvent: function (listener) {
			if (typeof listener !== "function") {
				return function () {};
			}
			ipPhoneListeners.push(listener);
			return function () {
				ipPhoneListeners = ipPhoneListeners.filter(function (item) {
					return item !== listener;
				});
			};
		},
		recordUrl: recordUrl,
		announce: announce,
		// The IP-phone notice, exposed so a Form Script can render it from the socket it
		// already has instead of waiting for this file's own channel. It is the same
		// popup, so it obeys the same «نمایش اعلان تماس در» scope.
		notice: onNotice,
		mode: function () {
			return "unknown";
		}
	};

	window.NavatelPhoneNotice = onNotice;

	// The informational channel is bound on every page, in every shell, whatever the
	// device mode is: in «تلفن IP» mode the browser never registers, and this popup is
	// the only thing it shows about a call.
	function start() {
		bindNotice();
		// The safety net for the settings cache, registered once per document and next to
		// the binding it protects.
		document.addEventListener("visibilitychange", markSettingsStale);
		window.addEventListener("focus", markSettingsStale);
		window.addEventListener("online", markSettingsStale);
	}

	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", start);
	} else {
		start();
	}
})();
