// Behavioural test for the call surfaces in ``public/js/navatel_call_actions.js``.
//
// Two defects live here that reading the file does not reveal.
//
// 1. Frappe's realtime client accepts a listener only after ``frappe.realtime.init()`` has
//    built its socket (its ``on`` is ``if (this.socket) this.socket.on(...)``), and Desk
//    calls ``init()`` a few milliseconds *after* the app's own scripts run. A listener
//    bound before that was dropped in silence, so the popup never appeared again for the
//    life of the page.
//
// 2. The display settings were read once per document and never re-read. «نمایش اعلان تماس
//    در» is a site setting an operator changes while tabs are open, so a tab kept the scope
//    it started with: «فقط CRM» still drew the popup in Desk, and two shells disagreed.
//
// The real file is therefore run here, unmodified, against a fake browser that repeats
// Desk's order and delivers real events to whatever the file subscribed to. The scope
// matrix is asserted through those events, never by calling ``surfaceAllowed`` directly.
//
//   node smartprocess_navatel/tests/js/notice_lifecycle.mjs [path-to-another-copy]
//
// The optional argument points the harness at another copy of the file, which is how the
// repaired behaviour is shown to be what fails before the repair.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SOURCE_PATH =
	process.argv[2] || path.resolve(HERE, "..", "..", "public", "js", "navatel_call_actions.js");
const SOURCE = fs.readFileSync(SOURCE_PATH, "utf8");

const NOTICE_EVENT = "navatel_phone_notice";
// The wake-up the server publishes when Navatel Settings is saved. The cache's whole
// invalidation contract is this one event.
const SETTINGS_EVENT = "navatel_settings_changed";
const NOTICE_ID = "navatel-phone-notice";
const SOCKET_SCRIPT = "/socket.io/socket.io.js";

const SCOPES = {
	both: "navatel_both",
	crm: "navatel_crm",
	erpnext: "navatel_erpnext",
	off: "navatel_off",
};

// The setting's own contract, as the DocType describes it: which shell may draw the
// informational notice, per stored scope.
const EXPECTED = {
	[SCOPES.both]: { desk: true, crm: true },
	[SCOPES.crm]: { desk: false, crm: true },
	[SCOPES.erpnext]: { desk: true, crm: false },
	[SCOPES.off]: { desk: false, crm: false },
};

// ---------------------------------------------------------------- a very small DOM

function makeElement(tag) {
	const node = {
		tagName: String(tag).toUpperCase(),
		children: [],
		listeners: {},
		attributes: {},
		style: {},
		textContent: "",
		hidden: false,
		id: "",
		className: "",
		href: "",
		type: "",
		src: "",
		parentNode: null,
		isConnected: false,
		appendChild(child) {
			child.parentNode = node;
			child.isConnected = true;
			node.children.push(child);
			node.onAppend?.(child);
			return child;
		},
		removeChild(child) {
			node.children = node.children.filter((item) => item !== child);
			child.parentNode = null;
			child.isConnected = false;
			return child;
		},
		setAttribute(name, value) {
			node.attributes[name] = String(value);
		},
		getAttribute(name) {
			return Object.prototype.hasOwnProperty.call(node.attributes, name)
				? node.attributes[name]
				: null;
		},
		addEventListener(event, handler) {
			(node.listeners[event] ||= []).push(handler);
		},
		fire(event, payload) {
			for (const handler of node.listeners[event] || []) handler(payload);
		},
		// What a user does to a button. The file only ever writes text and listeners, so
		// firing the stored handlers is the whole of it.
		click() {
			node.fire("click", { target: node });
		},
		// Depth-first walk, which is how the file's own lookups are answered below.
		query(selector) {
			const found = [];
			const visit = (current) => {
				if (current.matches?.(selector)) found.push(current);
				for (const child of current.children) visit(child);
			};
			visit(node);
			return found;
		},
		matches(selector) {
			if (selector.startsWith("#")) return node.id === selector.slice(1);
			if (selector.startsWith(".")) return node.className.split(/\s+/).includes(selector.slice(1));
			return node.tagName === selector.toUpperCase();
		},
	};
	return node;
}

// A document that really loads a <script> the page appends, because the CRM shell has no
// Frappe realtime client and reaches its socket only through that script.
function makeDocument(onScriptLoad) {
	const documentElement = makeElement("html");
	const head = documentElement.appendChild(makeElement("head"));
	const body = documentElement.appendChild(makeElement("body"));
	const documentListeners = {};

	head.onAppend = (child) => {
		if (child.tagName === "SCRIPT" && String(child.src).includes("socket.io")) {
			// Only once, like the browser: a script tag that is already in the document is
			// not evaluated a second time.
			if (head.query("script").filter((item) => item.src === child.src).length > 1) return;
			setTimeout(() => {
				onScriptLoad();
				child.fire("load");
			}, 0);
		}
	};

	const document = {
		readyState: "loading",
		visibilityState: "visible",
		head,
		body,
		documentElement,
		createElement: (tag) => makeElement(tag),
		// The popup draws its small handset icon as an SVG element.
		createElementNS: (_namespace, tag) => makeElement(tag),
		// The file looks for its own <script> and for a <meta> csrf token; in neither shell
		// does it need one from here.
		querySelector: () => null,
		getElementById: (id) => documentElement.query("#" + id)[0] || null,
		addEventListener: (event, handler) => {
			(documentListeners[event] ||= []).push(handler);
		},
		fire: (event, payload) => {
			for (const handler of documentListeners[event] || []) handler(payload);
		},
		fireReady: () => {
			document.readyState = "interactive";
			document.fire("DOMContentLoaded", {});
		},
	};
	return document;
}

// ---------------------------------------------------------------- the fake browser

// ``window.setTimeout`` belongs to the page under test, so a wait it leaves pending must
// not hold this process open; the harness sleeps with its own, referenced timer.
function pageTimer(handle) {
	return { unref: () => handle.unref() };
}

function sleep(ms) {
	return new Promise((resolve) => setTimeout(resolve, ms));
}

function makeBrowser({
	shell = "desk",
	realtime = null,
	withSocketIo = false,
	settings,
	// The real CRM shell defines no ``window.frappe``: it prints every boot key as a bare
	// global. ``withFrappe: false`` reproduces that page exactly.
	withFrappe = true,
	sitename = "site.test",
} = {}) {
	const server = {
		settings: Object.assign(
			{ popup_scope: SCOPES.both, dialer_scope: SCOPES.both, dial_actions_enabled: true },
			settings
		),
	};
	let settingsRequests = 0;
	const sockets = [];
	const toasts = [];

	const document = makeDocument(() => {
		// What the site's own client script defines when it is evaluated.
		window.io = (url, options) => {
			const socket = { url, options, listeners: {} };
			socket.on = (event, handler) => {
				(socket.listeners[event] ||= []).push(handler);
			};
			sockets.push(socket);
			return socket;
		};
	});

	const windowListeners = {};
	const window = {
		location: { pathname: shell === "crm" ? "/crm" : "/desk", origin: "http://site.test" },
		frappe: {
			boot: { sitename },
			csrf_token: "test-csrf",
			ui: {},
			call: (options) => {
				const method = String((options && options.method) || "");
				if (method.endsWith(".call_ui_settings")) {
					settingsRequests += 1;
					// A snapshot per answer, so a browser that kept an old one cannot be
					// confused with a browser that re-read.
					return Promise.resolve({ message: JSON.parse(JSON.stringify(server.settings)) });
				}
				return Promise.resolve({ message: {} });
			},
		},
		toast: {
			success: (message) => toasts.push(["success", message]),
			error: (message) => toasts.push(["error", message]),
		},
		setTimeout: (fn, ms) => pageTimer(setTimeout(fn, ms)),
		clearTimeout: (handle) => clearTimeout(handle),
		addEventListener: (event, handler) => {
			(windowListeners[event] ||= []).push(handler);
		},
		removeEventListener: (event, handler) => {
			windowListeners[event] = (windowListeners[event] || []).filter((item) => item !== handler);
		},
	};

	if (!withFrappe) {
		// The real CRM shell: boot keys are globals, and there is no ``frappe`` object.
		delete window.frappe;
		window.sitename = sitename;
	}
	if (shell === "crm") window.NavatelShell = "crm";
	if (realtime && window.frappe) window.frappe.realtime = realtime;
	if (withSocketIo) window.io = undefined; // defined by the script, exactly as in a browser

	const context = vm.createContext({
		window,
		document,
		console,
		// A shell with no ``frappe.call`` uses ``fetch``; the site answers the same way.
		fetch: (url) => {
			const method = String(url || "");
			const isSettings = method.includes(".call_ui_settings");
			if (isSettings) settingsRequests += 1;
			const message = isSettings ? JSON.parse(JSON.stringify(server.settings)) : {};
			return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({ message }) });
		},
		setTimeout: (fn, ms) => pageTimer(setTimeout(fn, ms)),
		clearTimeout: (handle) => clearTimeout(handle),
	});

	const browser = {
		window,
		document,
		server,
		sockets,
		toasts,
		ioCalls: () => sockets.length,
		settingsRequests: () => settingsRequests,
		noticeNode: () => document.getElementById(NOTICE_ID),
		noticeNodes: () => document.body.query("#" + NOTICE_ID),
		visible: () => {
			const node = document.getElementById(NOTICE_ID);
			return Boolean(node) && node.hidden === false;
		},
		// A fresh copy of the file, exactly as the browser would load it.
		load: () => vm.runInContext(SOURCE, context, { filename: SOURCE_PATH }),
		closeButton: () =>
			(browser.noticeNode()?.query("button") || []).find(
				(node) =>
					node.textContent.includes("بستن") ||
					String(node.getAttribute("aria-label") || "").includes("بستن")
			),
		// Deliver one real event to whatever the file subscribed to, whichever socket it
		// ended up using: Frappe's own client in Desk, the site's client in the CRM shell.
		deliver: (event, payload) => {
			let delivered = 0;
			for (const handler of (realtime && realtime.handlers[event]) || []) {
				handler(JSON.parse(JSON.stringify(payload ?? {})));
				delivered += 1;
			}
			for (const socket of sockets) {
				for (const handler of socket.listeners[event] || []) {
					handler(JSON.parse(JSON.stringify(payload ?? {})));
					delivered += 1;
				}
			}
			return delivered;
		},
		// How many listeners the file holds on whichever socket it uses.
		listenersFor: (event) => {
			let count = 0;
			for (const handler of (realtime && realtime.handlers[event]) || []) count += 1;
			for (const socket of sockets) count += (socket.listeners[event] || []).length;
			return count;
		},
		// The signals the page uses to notice that a wake-up it never received may have
		// left it behind.
		hideTab: () => {
			document.visibilityState = "hidden";
			document.fire("visibilitychange", {});
		},
		showTab: () => {
			document.visibilityState = "visible";
			document.fire("visibilitychange", {});
		},
		focusWindow: () => {
			for (const handler of windowListeners.focus || []) handler({});
		},
		backOnline: () => {
			for (const handler of windowListeners.online || []) handler({});
		},
	};
	return browser;
}

// A Frappe ``RealTimeClient`` as Desk builds it: ``on`` works only once a socket exists,
// and says nothing at all when it does not.
function makeFrappeClient() {
	const client = { handlers: {} };
	client.on = (event, handler) => {
		if (client.socket) {
			(client.handlers[event] ||= []).push(handler);
			return true;
		}
		// The silent drop the repair exists for: no return value, no error, no listener.
		return undefined;
	};
	return client;
}

function attachSocket(client) {
	client.socket = { connected: true };
	return client.socket;
}

function ring(callId, eventType = "ringing") {
	return {
		mode: "ip_phone",
		event_type: eventType,
		call_id: String(callId),
		party_label: "مخاطب " + callId,
		party_number: "0912000000" + callId,
	};
}

// Desk's real order, reproduced: the app's scripts run first, and ``frappe.realtime.init``
// builds the socket a few milliseconds later. Every Desk scenario goes through here, so
// every one of them fails if the notice is ever bound before the socket exists again.
async function deskPage({ withSocket = true, settings } = {}) {
	const client = makeFrappeClient();
	const browser = makeBrowser({ shell: "desk", realtime: client, withSocketIo: true, settings });
	browser.load();
	browser.document.fireReady();
	await sleep(5);
	if (withSocket) attachSocket(client);
	await sleep(400);
	return { client, browser };
}

// The CRM shell: a bare SPA that reaches its socket through the site's own client script.
async function crmPage({ settings, withFrappe = true, sitename = "site.test" } = {}) {
	const browser = makeBrowser({ shell: "crm", withSocketIo: true, settings, withFrappe, sitename });
	browser.load();
	browser.document.fireReady();
	await sleep(60);
	return browser;
}

async function settle(ms = 40) {
	await sleep(ms);
}

// A notice that is already on screen belongs to a call that was allowed when it arrived.
// A scope change gates the notices that follow; it does not yank a ringing call's notice
// away mid-call. So a scenario that wants to see the next call behave differently must
// first see the previous one end the way it really ends: the operator closes it.
function dismiss(browser) {
	const button = browser.closeButton();
	assert.ok(button, "the popup has no close button, so it cannot be dismissed");
	button.click();
	assert.equal(browser.visible(), false, "the popup did not close");
}

// ---------------------------------------------------------------- the scenarios

const scenarios = [];
const scenario = (name, body) => scenarios.push({ name, body });

// -------------------------------------------------- the socket is waited for

scenario("Desk: the listener waits for Desk's socket instead of being dropped", async () => {
	const client = makeFrappeClient();
	const browser = makeBrowser({ shell: "desk", realtime: client, withSocketIo: true });
	browser.load();
	browser.document.fireReady();

	await settle(20);
	assert.equal(
		client.handlers[NOTICE_EVENT],
		undefined,
		"bound blind, before Desk had a socket — this is the first original defect"
	);

	attachSocket(client);
	await settle(400);
	assert.equal(
		client.handlers[NOTICE_EVENT]?.length,
		1,
		"the notice listener was not attached to Desk's realtime client"
	);
});

// -------------------------------------------------- the scope matrix, by event

for (const [label, scope] of Object.entries(SCOPES)) {
	for (const shell of ["desk", "crm"]) {
		const allowed = EXPECTED[scope][shell];
		scenario(`${label} in ${shell}: a ringing call ${allowed ? "draws" : "does not draw"} the popup`, async () => {
			const browser =
				shell === "desk"
					? (await deskPage({ settings: { popup_scope: scope } })).browser
					: await crmPage({ settings: { popup_scope: scope } });

			const delivered = browser.deliver(NOTICE_EVENT, ring(1));
			await settle();
			assert.ok(delivered > 0, "the caller subscribed to nothing, so no event could arrive");

			assert.equal(
				browser.visible(),
				allowed,
				`scope ${scope} must ${allowed ? "" : "not "}draw the popup in ${shell}`
			);
		});
	}
}

// -------------------------------------------------- the setting changes under an open tab

scenario("Desk: narrowing the scope to CRM takes effect without a refresh", async () => {
	const { browser } = await deskPage({ settings: { popup_scope: SCOPES.both } });

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	assert.equal(browser.visible(), true, "the popup did not appear under «در CRM و ERPNext»");
	dismiss(browser);

	// The operator saves «فقط CRM». The server publishes the app's settings wake-up.
	browser.server.settings.popup_scope = SCOPES.crm;
	browser.deliver(SETTINGS_EVENT, {});
	await settle();

	browser.deliver(NOTICE_EVENT, ring(2));
	await settle();
	assert.equal(
		browser.visible(),
		false,
		"the tab kept the scope it started with — this is the second original defect"
	);
});

scenario("Desk: widening the scope back takes effect without a refresh", async () => {
	const { browser } = await deskPage({ settings: { popup_scope: SCOPES.crm } });

	const delivered = browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	assert.ok(delivered > 0, "the caller subscribed to nothing");
	assert.equal(browser.visible(), false, "the popup appeared in Desk under «فقط CRM»");

	browser.server.settings.popup_scope = SCOPES.erpnext;
	browser.deliver(SETTINGS_EVENT, {});
	await settle();

	browser.deliver(NOTICE_EVENT, ring(2));
	await settle();
	assert.equal(browser.visible(), true, "the tab did not adopt «فقط ERPNext»");
});

scenario("Desk: turning the scope off and on again keeps the listener alive", async () => {
	const { browser } = await deskPage({ settings: { popup_scope: SCOPES.both } });

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	assert.equal(browser.visible(), true);
	dismiss(browser);

	// Off: the notices that follow stop appearing.
	browser.server.settings.popup_scope = SCOPES.off;
	browser.deliver(SETTINGS_EVENT, {});
	await settle();
	browser.deliver(NOTICE_EVENT, ring(2));
	await settle();
	assert.equal(browser.visible(), false, "«غیرفعال» still drew the popup");

	// Back on: a scope change must never cost the listener it took a page load to bind.
	browser.server.settings.popup_scope = SCOPES.both;
	browser.deliver(SETTINGS_EVENT, {});
	await settle();
	browser.deliver(NOTICE_EVENT, ring(3));
	await settle();
	assert.equal(browser.visible(), true, "the popup never came back");
});

scenario("CRM: the scope change reaches the CRM shell as well", async () => {
	const browser = await crmPage({ settings: { popup_scope: SCOPES.both } });

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	assert.equal(browser.visible(), true);
	dismiss(browser);

	browser.server.settings.popup_scope = SCOPES.erpnext;
	browser.deliver(SETTINGS_EVENT, {});
	await settle();

	browser.deliver(NOTICE_EVENT, ring(2));
	await settle();
	assert.equal(browser.visible(), false, "the CRM shell kept the scope it started with");
});

// The real CRM shell publishes the boot keys as bare globals and defines no
// ``window.frappe``. Reading only ``site_name``/``frappe.boot`` produced an empty site
// name, so the socket joined namespace ``/``, the realtime server rejected it as
// "Invalid namespace", and the popup never arrived.
scenario("CRM without a frappe global: the socket joins the site's namespace", async () => {
	const browser = await crmPage({ withFrappe: false });

	assert.equal(browser.ioCalls(), 1, "the CRM shell built no socket");
	assert.equal(
		browser.sockets[0].url,
		"http://site.test/site.test",
		"the socket joined a namespace the realtime server rejects"
	);

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	assert.equal(browser.visible(), true, "no popup in the CRM shell");
});

scenario("A page with no site name fails loudly instead of joining namespace /", async () => {
	const browser = await crmPage({ withFrappe: false, sitename: "" });

	await settle(150);
	assert.equal(browser.ioCalls(), 0, "a nameless namespace was attempted");
});

scenario("Both shells agree: one stored scope, one behaviour", async () => {
	for (const scope of Object.values(SCOPES)) {
		const desk = (await deskPage({ settings: { popup_scope: scope } })).browser;
		const crm = await crmPage({ settings: { popup_scope: scope } });

		desk.deliver(NOTICE_EVENT, ring(1));
		crm.deliver(NOTICE_EVENT, ring(1));
		await settle();

		assert.equal(
			desk.visible(),
			EXPECTED[scope].desk,
			`Desk disagrees with ${scope}`
		);
		assert.equal(crm.visible(), EXPECTED[scope].crm, `CRM disagrees with ${scope}`);
	}
});

// -------------------------------------------------- the cache is cheap and bounded

scenario("A settings change costs one request, and N events cost none", async () => {
	const { browser } = await deskPage();

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	const afterFirstEvent = browser.settingsRequests();

	// Ten more calls under an unchanged setting: the cache answers all of them.
	for (let callId = 2; callId <= 11; callId += 1) {
		browser.deliver(NOTICE_EVENT, ring(callId));
	}
	await settle();
	assert.equal(
		browser.settingsRequests(),
		afterFirstEvent,
		"the settings were re-read for an event, which the cache exists to avoid"
	);

	// One save, one re-read, however many events follow it.
	browser.server.settings.popup_scope = SCOPES.erpnext;
	browser.deliver(SETTINGS_EVENT, {});
	await settle();
	const afterWakeUp = browser.settingsRequests();
	assert.equal(afterWakeUp, afterFirstEvent + 1, "the wake-up did not re-read exactly once");

	for (let callId = 12; callId <= 16; callId += 1) {
		browser.deliver(NOTICE_EVENT, ring(callId));
	}
	await settle();
	assert.equal(browser.settingsRequests(), afterWakeUp, "the events re-read the settings again");
});

scenario("A settings change never opens a second socket or a second listener", async () => {
	const { browser } = await deskPage();

	for (const scope of Object.values(SCOPES)) {
		browser.server.settings.popup_scope = scope;
		browser.deliver(SETTINGS_EVENT, {});
	}
	await settle();

	assert.equal(browser.ioCalls(), 0, "a second socket.io client was built in Desk");
	assert.equal(browser.listenersFor(NOTICE_EVENT), 1, "the notice was attached more than once");
	assert.equal(browser.listenersFor(SETTINGS_EVENT), 1, "the wake-up was attached more than once");
});

scenario("A wake-up that never arrived is caught when the tab is returned to", async () => {
	const { browser } = await deskPage({ settings: { popup_scope: SCOPES.both } });

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	assert.equal(browser.visible(), true);
	dismiss(browser);

	// The operator saves «فقط ERPNext» while this tab is hidden, and the socket was
	// reconnecting at that moment, so the wake-up was never delivered.
	browser.hideTab();
	browser.server.settings.popup_scope = SCOPES.erpnext;
	await settle();

	// Marked on the way back in, so the next decision re-reads instead of trusting an
	// answer that may no longer be true.
	browser.showTab();
	await settle();
	const before = browser.settingsRequests();
	browser.deliver(NOTICE_EVENT, ring(2));
	await settle();
	assert.ok(
		browser.settingsRequests() > before,
		"the tab trusted a stale answer after being returned to"
	);
	assert.equal(browser.visible(), true, "«فقط ERPNext» must still draw in Desk");

	// A hidden tab is not marked: there is no call surface on screen to get wrong.
	browser.hideTab();
	dismiss(browser);
	const afterShow = browser.settingsRequests();
	browser.deliver(NOTICE_EVENT, ring(3));
	await settle();
	assert.equal(browser.settingsRequests(), afterShow, "a hidden tab re-read for nothing");
});

scenario("The safety net also answers focus and coming back online", async () => {
	for (const signal of ["focusWindow", "backOnline"]) {
		const { browser } = await deskPage({ settings: { popup_scope: SCOPES.both } });

		browser.deliver(NOTICE_EVENT, ring(1));
		await settle();
		assert.equal(browser.visible(), true);
		dismiss(browser);

		// No wake-up this time: only the signal. The scope must still be re-read.
		browser.server.settings.popup_scope = SCOPES.off;
		browser[signal]();
		await settle();

		const before = browser.settingsRequests();
		browser.deliver(NOTICE_EVENT, ring(2));
		await settle();
		assert.ok(
			browser.settingsRequests() > before,
			`${signal} did not mark the cached answer stale`
		);
		assert.equal(browser.visible(), false, `${signal} did not adopt «غیرفعال»`);
	}
});

// -------------------------------------------------- ordinary popup behaviour is intact

scenario("Desk: one call draws exactly one popup", async () => {
	const { client, browser } = await deskPage();

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();

	assert.equal(browser.noticeNodes().length, 1, "more than one popup node exists");
	assert.equal(client.handlers[NOTICE_EVENT].length, 1, "one call would be drawn twice");
	assert.ok(
		browser.noticeNode().query("div").some((item) => item.textContent === "مخاطب 1"),
		"the caller of the ringing call is not shown"
	);
});

scenario("Desk: three consecutive calls each get their own popup", async () => {
	const { client, browser } = await deskPage();

	const seen = [];
	for (const callId of [1, 2, 3]) {
		browser.deliver(NOTICE_EVENT, ring(callId));
		await settle();
		assert.equal(browser.visible(), true, `call ${callId} did not raise the popup`);
		assert.ok(
			browser.noticeNode().query("div").some((item) => item.textContent === "مخاطب " + callId),
			`call ${callId} did not replace the previous caller`
		);
		assert.equal(browser.noticeNodes().length, 1, "a second popup node was appended");
		seen.push(browser.noticeNode());
	}
	assert.equal(seen[0], seen[2], "the popup node was replaced instead of reused");
	assert.equal(client.handlers[NOTICE_EVENT].length, 1, "the listener was attached twice");
});

scenario("Desk: closing the popup does not cost the next call", async () => {
	const { client, browser } = await deskPage();

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	assert.equal(browser.visible(), true);

	browser.closeButton().click();
	assert.equal(browser.visible(), false, "the close button did not hide the popup");
	assert.equal(client.handlers[NOTICE_EVENT].length, 1, "closing removed the listener");

	browser.deliver(NOTICE_EVENT, ring(2));
	await settle();
	assert.equal(browser.visible(), true, "the next call never appeared");
});

scenario("Desk: a hangup shows the end of the call and keeps the listener", async () => {
	const { client, browser } = await deskPage();

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	browser.deliver(NOTICE_EVENT, ring(1, "hangup"));
	await settle();

	assert.ok(
		browser.noticeNode().query("span").some((item) => item.textContent === "تماس پایان یافت"),
		"the hangup state is not shown"
	);
	assert.equal(browser.visible(), true, "the popup hid before its timer ran");
	assert.equal(client.handlers[NOTICE_EVENT].length, 1, "the hangup removed the listener");
});

scenario("Desk: a reconnect keeps the listener and the adopted scope", async () => {
	const { client, browser } = await deskPage({ settings: { popup_scope: SCOPES.both } });

	// A socket that dropped and came back is the same socket object, and its listeners
	// were never removed; what must survive is both the listener and the scope.
	client.socket.connected = false;
	client.socket.connected = true;
	browser.server.settings.popup_scope = SCOPES.erpnext;
	browser.deliver(SETTINGS_EVENT, {});
	await settle();

	browser.deliver(NOTICE_EVENT, ring(1));
	await settle();
	assert.equal(browser.visible(), true, "the call after a reconnect was not shown");
	assert.equal(client.handlers[NOTICE_EVENT].length, 1, "the reconnect duplicated the listener");
});

scenario("Desk: a second copy of the file builds nothing new", async () => {
	const client = makeFrappeClient();
	const browser = makeBrowser({ shell: "desk", realtime: client, withSocketIo: true });
	browser.load();
	browser.load(); // the app_include_js bundle loaded twice, or an asset reloaded
	browser.document.fireReady();
	await sleep(5);
	attachSocket(client);
	await settle(400);

	assert.equal(client.handlers[NOTICE_EVENT].length, 1, "a second listener was attached");
	assert.equal(client.handlers[SETTINGS_EVENT].length, 1, "the wake-up was attached twice");
	assert.equal(browser.ioCalls(), 0);
});

scenario("Desk without a socket: nothing attaches, and nothing throws", async () => {
	// A site with realtime switched off never builds the socket. The popup is lost, which
	// is expected — but the file must record no listener it never got, and must not throw
	// while waiting.
	const { client, browser } = await deskPage({ withSocket: false });
	await settle(600);

	assert.equal(client.handlers[NOTICE_EVENT], undefined, "a listener was recorded anyway");
	// The CRM panel's notification row, and a caller that reaches the popup directly, still
	// work: this is the same entry point both of them use.
	browser.window.NavatelPhoneNotice(ring(9));
	await settle();
	assert.equal(browser.visible(), true, "the direct notice path stopped working");
});

scenario("The scope decides each shell independently", () => {
	const desk = makeBrowser({ shell: "desk" });
	desk.load();
	assert.equal(desk.window.NavatelCall.shell(), "desk");
	assert.equal(desk.window.NavatelCall.surfaceAllowed(SCOPES.both), true);
	assert.equal(desk.window.NavatelCall.surfaceAllowed(SCOPES.erpnext), true);
	assert.equal(desk.window.NavatelCall.surfaceAllowed(SCOPES.crm), false);
	assert.equal(desk.window.NavatelCall.surfaceAllowed(SCOPES.off), false);

	const crm = makeBrowser({ shell: "crm" });
	crm.load();
	assert.equal(crm.window.NavatelCall.shell(), "crm");
	assert.equal(crm.window.NavatelCall.surfaceAllowed(SCOPES.both), true);
	assert.equal(crm.window.NavatelCall.surfaceAllowed(SCOPES.crm), true);
	assert.equal(crm.window.NavatelCall.surfaceAllowed(SCOPES.erpnext), false);
	assert.equal(crm.window.NavatelCall.surfaceAllowed(SCOPES.off), false);
});

// ---------------------------------------------------------------- the runner

let failed = 0;
for (const { name, body } of scenarios) {
	try {
		await body();
		console.log("ok   " + name);
	} catch (error) {
		failed += 1;
		console.log("FAIL " + name);
		console.log("     " + String((error && error.message) || error).split("\n")[0]);
	}
}

console.log("");
console.log(`${scenarios.length - failed}/${scenarios.length} scenarios passed`);
process.exit(failed ? 1 : 0);
