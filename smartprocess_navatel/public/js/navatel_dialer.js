// Navatel dialer: the dial pad, in Frappe CRM and in Desk.
//
// This file is a *view*. It owns no SIP session, no REST call and no permission decision:
//
//   * a call goes to window.NavatelCall.dial(...), the one «تماس» action, which asks the
//     server (the app's own call endpoint) and gets back either «the browser dials» or
//     «Navatel Click-to-Dial» — decided from the signed-in user's own «روش استفاده از تلفن»;
//   * search results and the name under a number being typed come from the app's phonebook
//     endpoints, so the dialer names a caller exactly the way the incoming-call popup and
//     the Call Log name them. There is one resolver in the app and this file is not a
//     second one;
//   * the call state is read from the single browser phone through NavatelCall.onCallState
//     and from the informational IP-phone channel through NavatelCall.onIpPhoneEvent.
//
// The panel is a singleton: a second copy of this file never builds a second dialer, and
// the launcher is mounted once per document.
//
// Placement and direction
// -----------------------
// The launcher sits at the physical *left* edge, and the panel opens just above it. This
// app runs RTL, where a logical «inline-start» is the right edge, so the placement is
// written with physical properties. A left-docked column — Desk's own sidebar — is
// measured and stepped over instead of being covered.
//
// Inside the panel the two directions are separated on purpose: the panel is RTL so the
// Persian titles read naturally, while the keypad grid and the number field are LTR. That
// is what keeps the keys in reading order (1 2 3 / 4 5 6 / 7 8 9 / * 0 #) no matter which
// way the surrounding application is laid out.
//
// Keyboard: 0-9 * # type, Backspace erases, Enter calls, «-» hangs up, Escape closes. The
// same actions are buttons, so the panel is fully usable without a keyboard.
//
// Closing is never a hang-up: this panel is a view over one call, and its disappearing
// must not end a call. The browser phone keeps its own popup with its own hangup, so
// control is never lost by closing this one.
(function () {
	"use strict";

	if (window.NavatelDialer) {
		return;
	}

	var SVG_NS = "http://www.w3.org/2000/svg";

	var STYLE_ID = "navatel-dialer-style";
	var LAUNCHER_ID = "navatel-dialer-launcher";

	var SEARCH_DEBOUNCE_MS = 250;
	var LOOKUP_DEBOUNCE_MS = 250;
	var SEARCH_LIMIT = 8;
	var ENDED_LINGER_MS = 8000;

	// Where the launcher sits, and how far the panel floats above it. «Bottom-left» is a
	// physical place, so these numbers are applied to physical edges.
	var LAUNCHER_SIDE = 18;
	var LAUNCHER_BOTTOM = 18;
	var LAUNCHER_SIZE = 52;
	var LANE_GAP = 12;
	var PANEL_WIDTH = 330;
	var MIN_SIDE = 12;

	// A column docked to the left edge — Desk's sidebar, or a theme's navigation rail —
	// would end up underneath a fixed button, so the launcher is placed beside it instead.
	// The column is measured, never assumed: moving, hiding or removing it is simply
	// observed on the next measurement and breaks nothing here.
	var LEFT_COLUMN_SELECTORS = [
		".body-sidebar-container",
		".desk-sidebar",
		".sidebar-container",
		".layout-side-section"
	];
	var MAX_LEFT_COLUMN = 360;

	// A soft-line telephone handset, drawn as an outline so it reads at any size and takes
	// the colour of whatever holds it. It is built as SVG elements, never as markup text:
	// this file writes no HTML anywhere.
	var PHONE_PATH =
		"M7.7 3.6 L9.4 7 A1.6 1.6 0 0 1 9.1 8.9 L7.7 10.2 " +
		"A13.4 13.4 0 0 0 13.8 16.3 L15.1 14.9 A1.6 1.6 0 0 1 17 14.6 " +
		"L20.4 16.3 A1.6 1.6 0 0 1 21.3 17.8 L21.3 20.1 A2 2 0 0 1 19.1 22.1 " +
		"A17.6 17.6 0 0 1 3.5 5.8 A2 2 0 0 1 5.5 3.6 Z";

	// The two sentences a connected call is reported with, one per transport. The duration
	// is appended to whichever is in use.
	var BROWSER_TALKING = "در حال گفت‌وگو — ";
	var DESK_TALKING = "در حال گفت‌وگو از تلفن IP — ";

	var DIALING_BROWSER = "در حال برقراری تماس از تلفن مرورگری…";
	var DIALING_DESK = "در حال شماره‌گیری…";
	var INCOMING_HERE = "تماس ورودی — از پنجرهٔ تماس پاسخ دهید.";

	// The keypad, in reading order. The letters are what an operator expects to see under
	// each digit; they are display only, and the digit itself is what gets dialled.
	var KEYS = [
		["1", ""],
		["2", "ABC"],
		["3", "DEF"],
		["4", "GHI"],
		["5", "JKL"],
		["6", "MNO"],
		["7", "PQRS"],
		["8", "TUV"],
		["9", "WXYZ"],
		["*", ""],
		["0", "+"],
		["#", ""]
	];

	// `pointerdown` is what a click really is on a modern browser; the mouse event is only
	// a fallback for one that has no pointer events at all.
	var POINTER_EVENT = window.PointerEvent ? "pointerdown" : "mousedown";

	var ui = null;
	var opened = false;
	var bound = false;
	var wired = false;
	var searchTimer = null;
	var lookupTimer = null;
	var lingerTimer = null;
	var tickerTimer = null;
	// A dial request is in flight: the call button must not be pressed twice.
	var dialing = false;
	var unsubscribeState = null;
	var unsubscribeIp = null;
	var requestSeq = 0;
	var ipCall = null;
	var softphoneCall = null;

	// ---------------------------------------------------------------- small helpers

	function text(value, fallback) {
		var raw = value === null || value === undefined ? "" : String(value);
		var trimmed = raw.trim();
		return trimmed || fallback || "";
	}

	function action() {
		return window.NavatelCall;
	}

	function engineReady() {
		var call = action();
		return Boolean(call && typeof call.dial === "function");
	}

	function launcherNode() {
		return document.getElementById(LAUNCHER_ID);
	}

	function el(tag, className, content) {
		var node = document.createElement(tag);
		if (className) {
			node.className = className;
		}
		if (content !== undefined && content !== null) {
			// Server and record values are always written as text, never as markup.
			node.textContent = content;
		}
		return node;
	}

	function button(label, className, handler) {
		var node = el("button", className, label);
		node.type = "button";
		node.addEventListener("click", handler);
		return node;
	}

	function icon(kind) {
		var svg = document.createElementNS(SVG_NS, "svg");
		svg.setAttribute("viewBox", "0 0 24 24");
		svg.setAttribute("width", "24");
		svg.setAttribute("height", "24");
		svg.setAttribute("fill", "none");
		svg.setAttribute("aria-hidden", "true");
		svg.setAttribute("focusable", "false");

		var path = document.createElementNS(SVG_NS, "path");
		path.setAttribute("d", kind);
		path.setAttribute("stroke", "currentColor");
		path.setAttribute("stroke-width", "1.7");
		path.setAttribute("stroke-linecap", "round");
		path.setAttribute("stroke-linejoin", "round");
		svg.appendChild(path);
		return svg;
	}

	// ---------------------------------------------------------------- styles

	// Every rule is namespaced under «navatel-dial». Nothing here reaches a selector the
	// application owns, and no direction is set on any element outside this panel.
	function ensureStyle() {
		if (document.getElementById(STYLE_ID)) {
			return;
		}
		var style = document.createElement("style");
		style.id = STYLE_ID;
		style.textContent = [
			// ---- the panel
			".navatel-dial{position:fixed;z-index:2300;box-sizing:border-box;",
			"width:320px;max-width:calc(100vw - 24px);max-height:calc(100vh - 110px);overflow:auto;",
			"direction:rtl;text-align:right;color:#1f2937;font-family:inherit;",
			"background:rgba(255,255,255,.94);",
			"-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);",
			"border:1px solid rgba(40,124,184,.16);border-radius:14px;padding:12px;",
			"box-shadow:0 12px 32px rgba(15,23,42,.10),0 1px 2px rgba(15,23,42,.05);",
			"transform-origin:bottom left;animation:navatel-dial-in .14s ease-out}",
			"@keyframes navatel-dial-in{from{opacity:0;transform:translateY(6px) scale(.98)}",
			"to{opacity:1;transform:none}}",
			".navatel-dial[hidden]{display:none}",

			// ---- the launcher: soft glass, light blue, a soft-line handset
			".navatel-dial__launcher{position:fixed;z-index:2200;box-sizing:border-box;",
			"width:52px;height:52px;padding:0;border-radius:50%;",
			"display:flex;align-items:center;justify-content:center;",
			"background:#DCEFFF;border:1px solid rgba(40,124,184,.18);color:#287CB8;",
			"cursor:pointer;line-height:0;",
			"-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);",
			"box-shadow:0 6px 18px rgba(40,124,184,.16),0 1px 2px rgba(15,23,42,.05);",
			"transition:background .16s ease,box-shadow .16s ease,transform .16s ease}",
			".navatel-dial__launcher:hover{background:#C5E4FF;",
			"box-shadow:0 8px 22px rgba(40,124,184,.22),0 1px 2px rgba(15,23,42,.05);",
			"transform:translateY(-1px)}",
			".navatel-dial__launcher:active{transform:translateY(0) scale(.97)}",
			".navatel-dial__launcher:focus-visible{outline:2px solid #287CB8;outline-offset:2px}",
			".navatel-dial__launcher.is-live{color:#1d6ba3;",
			"box-shadow:0 0 0 6px rgba(40,124,184,.10),0 6px 18px rgba(40,124,184,.20)}",
			".navatel-dial__launcher svg{display:block}",

			// ---- head: a small close control, and the engine chip
			".navatel-dial__head{display:flex;align-items:center;justify-content:space-between;gap:8px;min-height:26px}",
			".navatel-dial__close{box-sizing:border-box;width:26px;height:26px;padding:0;border-radius:50%;",
			"display:flex;align-items:center;justify-content:center;cursor:pointer;",
			"border:1px solid rgba(40,124,184,.20);background:#f4f9fe;color:#4b6478;",
			"font-family:inherit;font-size:15px;line-height:1;",
			"transition:background .12s ease,border-color .12s ease,color .12s ease}",
			".navatel-dial__close:hover{background:#e4f1fd;border-color:#a8d3f2;color:#1d6ba3}",
			".navatel-dial__close:focus-visible{outline:2px solid #287CB8;outline-offset:2px}",
			".navatel-dial__chip{font-size:11px;color:#287CB8;background:#DCEFFF;border-radius:999px;",
			"padding:3px 9px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:170px}",

			// ---- the number, always left-to-right, like every dialler
			".navatel-dial__input{direction:ltr;text-align:left;unicode-bidi:plaintext;",
			"width:100%;box-sizing:border-box;margin-block-start:8px;padding:9px 11px;",
			"font-size:16px;letter-spacing:.5px;border:1px solid #dbe3ec;border-radius:10px;",
			"font-family:ui-monospace,Consolas,monospace;background:#fbfcfe}",
			".navatel-dial__input:focus{outline:none;border-color:#7FBEEA;background:#fff;",
			"box-shadow:0 0 0 3px rgba(40,124,184,.10)}",
			// One fixed line: the name under the number can arrive, change or clear while the
			// operator types, and the panel must never grow or shrink because of it.
			".navatel-dial__match{height:18px;line-height:18px;margin-block-start:5px;font-size:12px;",
			"color:#5b6675;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}",
			".navatel-dial__match--internal{color:#0f766e}",
			".navatel-dial__match--warn{color:#b45309}",
			".navatel-dial__match--stale{color:#a8b1bd}",
			".navatel-dial__status{margin-block-start:6px;padding:7px 9px;border-radius:10px;",
			"font-size:12.5px;background:#eef4fb;color:#1e3a5f;min-height:1.1em}",
			".navatel-dial__status--live{background:#e8f6ee;color:#14532d}",
			".navatel-dial__status--bad{background:#fdecea;color:#991b1b}",
			".navatel-dial__status--muted{background:#f3f4f6;color:#4b5563}",

			// ---- the keypad: its own left-to-right grid, so 1 2 3 stays 1 2 3
			".navatel-dial__keys{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;",
			"margin-block-start:8px;direction:ltr}",
			".navatel-dial__key{cursor:pointer;border:1px solid #e3e9f0;background:#f8fafc;",
			"border-radius:10px;padding:6px 0;font-family:inherit;font-size:15px;line-height:1.1;",
			"color:#22303f;display:flex;flex-direction:column;align-items:center;gap:1px;",
			"transition:background .12s ease,border-color .12s ease,transform .12s ease}",
			".navatel-dial__key:hover{background:#eef6fd;border-color:#a8d3f2}",
			".navatel-dial__key:active{transform:scale(.97)}",
			".navatel-dial__key-sub{font-size:9px;color:#93a1b1;letter-spacing:.6px}",

			// ---- the actions: the primary button keeps the large slot on either state
			".navatel-dial__actions{display:flex;gap:8px;margin-block-start:8px;direction:rtl}",
			".navatel-dial__actions>button{flex:1 1 0}",
			".navatel-dial__actions>button.navatel-dial__primary{flex:2 1 0}",
			".navatel-dial__call{cursor:pointer;border:1px solid #16a34a;background:#16a34a;",
			"color:#fff;border-radius:10px;padding:8px 0;font-family:inherit;font-size:14px;",
			"font-weight:700;box-shadow:0 6px 16px rgba(22,163,74,.20);",
			"transition:background .12s ease,box-shadow .12s ease}",
			".navatel-dial__call:hover{background:#15803d}",
			".navatel-dial__call:disabled{cursor:not-allowed;background:#cbd5e1;border-color:#cbd5e1;",
			"box-shadow:none}",
			".navatel-dial__stop{cursor:pointer;border:1px solid #dc2626;background:#fff;color:#dc2626;",
			"border-radius:10px;padding:8px 0;font-family:inherit;font-size:14px;font-weight:700;",
			"transition:background .12s ease}",
			".navatel-dial__stop:hover{background:#fdecea}",
			".navatel-dial__plain{cursor:pointer;border:1px solid #dbe3ec;background:#f8fafc;",
			"border-radius:10px;padding:8px 0;font-family:inherit;font-size:13px;color:#22303f;",
			"transition:background .12s ease,border-color .12s ease}",
			".navatel-dial__plain:hover{background:#eef6fd;border-color:#a8d3f2}",

			// ---- the phonebook
			".navatel-dial__section{margin-block-start:10px;font-size:11px;font-weight:700;color:#93a1b1}",
			".navatel-dial__search input{direction:rtl;text-align:right;width:100%;box-sizing:border-box;",
			"margin-block-start:5px;padding:8px 11px;font-size:13px;border:1px solid #dbe3ec;",
			"border-radius:10px;font-family:inherit;background:#fbfcfe}",
			".navatel-dial__search input:focus{outline:none;border-color:#7FBEEA;background:#fff;",
			"box-shadow:0 0 0 3px rgba(40,124,184,.10)}",
			".navatel-dial__list{margin-block-start:6px;max-height:132px;overflow:auto}",
			".navatel-dial__item{display:block;width:100%;text-align:right;cursor:pointer;",
			"border:1px solid #e6ebf1;background:#fff;border-radius:10px;padding:6px 8px;",
			"margin-block-end:4px;font-family:inherit;font-size:12.5px;color:#22303f}",
			".navatel-dial__item:hover{background:#f6fafd;border-color:#a8d3f2}",
			".navatel-dial__item-meta{display:block;font-size:11px;color:#7c8899;",
			"direction:ltr;text-align:right}",
			".navatel-dial__note{margin-block-start:8px;font-size:11px;color:#93a1b1;line-height:1.6}",

			// ---- motion is decoration; it is the first thing to go
			"@media (prefers-reduced-motion: reduce){.navatel-dial{animation:none}",
			".navatel-dial__launcher,.navatel-dial__key,.navatel-dial__call,.navatel-dial__stop,",
			".navatel-dial__plain,.navatel-dial__close{transition:none}}"
		].join("");
		document.head.appendChild(style);
	}

	// ---------------------------------------------------------------- the panel

	function build() {
		ensureStyle();

		var root = el("div", "navatel-dial");
		root.setAttribute("role", "dialog");
		root.setAttribute("aria-label", "صفحهٔ شماره‌گیری");
		root.setAttribute("dir", "rtl");
		root.hidden = true;

		var head = el("div", "navatel-dial__head");
		var closeButton = button("×", "navatel-dial__close", close);
		closeButton.setAttribute("aria-label", "بستن شماره‌گیر");
		closeButton.title = "بستن";
		head.appendChild(closeButton);
		var chip = el("span", "navatel-dial__chip", "—");
		chip.setAttribute("dir", "ltr");
		head.appendChild(chip);

		// The number itself is LTR even though everything around it is RTL: a phone number
		// is read left to right in both layouts.
		var input = el("input", "navatel-dial__input");
		input.type = "text";
		input.setAttribute("dir", "ltr");
		input.setAttribute("inputmode", "tel");
		input.setAttribute("autocomplete", "off");
		input.setAttribute("aria-label", "شمارهٔ مقصد");
		input.placeholder = "شماره یا نام";
		input.addEventListener("input", onTyped);

		var match = el("div", "navatel-dial__match");

		var status = el("div", "navatel-dial__status");
		status.setAttribute("role", "status");
		status.setAttribute("aria-live", "polite");
		status.hidden = true;

		// The keypad carries its own direction, so its reading order is the same on an RTL
		// page and on an LTR one.
		var keys = el("div", "navatel-dial__keys");
		keys.setAttribute("dir", "ltr");
		KEYS.forEach(function (pair) {
			var key = el("button", "navatel-dial__key");
			key.type = "button";
			key.appendChild(el("span", "", pair[0]));
			if (pair[1]) {
				key.appendChild(el("span", "navatel-dial__key-sub", pair[1]));
			}
			key.setAttribute("aria-label", pair[0]);
			key.addEventListener("click", function () {
				appendKey(pair[0]);
			});
			keys.appendChild(key);
		});

		var actions = el("div", "navatel-dial__actions");
		var cancelButton = button("پایان تماس", "navatel-dial__stop navatel-dial__primary", hangup);
		var callButton = button("تماس", "navatel-dial__call navatel-dial__primary", place);
		var backspace = button("حذف", "navatel-dial__plain", eraseLast);
		backspace.setAttribute("aria-label", "حذف آخرین رقم");
		cancelButton.hidden = true;
		// Both call and hang-up live in the same slot, so ending a call never moves the
		// buttons the operator is aiming at.
		actions.appendChild(cancelButton);
		actions.appendChild(callButton);
		actions.appendChild(backspace);

		var search = el("div", "navatel-dial__search");
		search.appendChild(el("div", "navatel-dial__section", "دفترچه تلفن"));
		var searchInput = el("input");
		searchInput.type = "search";
		searchInput.setAttribute("autocomplete", "off");
		searchInput.setAttribute("aria-label", "جست‌وجو در دفترچه تلفن");
		searchInput.placeholder = "جست‌وجوی مخاطب یا شماره";
		searchInput.addEventListener("input", onSearched);
		search.appendChild(searchInput);
		var list = el("div", "navatel-dial__list");
		search.appendChild(list);

		root.appendChild(head);
		root.appendChild(input);
		root.appendChild(match);
		root.appendChild(status);
		root.appendChild(keys);
		root.appendChild(actions);
		root.appendChild(search);
		document.body.appendChild(root);

		ui = {
			root: root,
			chip: chip,
			input: input,
			match: match,
			status: status,
			keys: keys,
			callButton: callButton,
			stopButton: cancelButton,
			searchInput: searchInput,
			list: list
		};
		return ui;
	}

	function panel() {
		return ui || build();
	}

	// ---------------------------------------------------------------- placement

	// The right edge of whatever column is docked to the left of the page, or the ordinary
	// margin when there is none.
	function leftOffset() {
		var side = LAUNCHER_SIDE;
		for (var index = 0; index < LEFT_COLUMN_SELECTORS.length; index += 1) {
			var node = document.querySelector(LEFT_COLUMN_SELECTORS[index]);
			if (!node) {
				continue;
			}
			var rect = node.getBoundingClientRect();
			if (rect.width <= 0 || rect.height <= 0 || rect.left > 4) {
				// Hidden, or docked somewhere that is not the left edge.
				continue;
			}
			side = Math.max(side, Math.min(rect.right + LANE_GAP, MAX_LEFT_COLUMN));
		}
		return side;
	}

	// Both widgets are placed by hand rather than by a stylesheet, so the same numbers are
	// used for the button and for the panel that floats above it — and so a narrow window
	// can pull the panel back inside the viewport instead of letting it hang off the edge.
	function applyPlacement() {
		var side = leftOffset();

		var launcher = launcherNode();
		if (launcher) {
			launcher.style.left = side + "px";
			launcher.style.right = "auto";
			launcher.style.bottom = LAUNCHER_BOTTOM + "px";
		}

		if (!ui) {
			return;
		}
		var viewport = window.innerWidth || document.documentElement.clientWidth || 0;
		var width = ui.root.offsetWidth || PANEL_WIDTH;
		var furthest = Math.max(MIN_SIDE, viewport - width - MIN_SIDE);
		ui.root.style.left = Math.min(side, furthest) + "px";
		ui.root.style.right = "auto";
		ui.root.style.bottom = LAUNCHER_BOTTOM + LAUNCHER_SIZE + LANE_GAP + "px";
	}

	function onResize() {
		applyPlacement();
	}

	// ---------------------------------------------------------------- launcher

	// One launcher per document. It is a floating button rather than a toolbar item because
	// the CRM shell and Desk share no toolbar this app may extend without editing them.
	function mountLauncher() {
		if (!engineReady() || launcherNode()) {
			return;
		}
		ensureStyle();
		var node = el("button", "navatel-dial__launcher");
		node.id = LAUNCHER_ID;
		node.type = "button";
		node.setAttribute("aria-label", "صفحهٔ شماره‌گیری");
		node.title = "صفحهٔ شماره‌گیری";
		node.appendChild(icon(PHONE_PATH));
		node.addEventListener("click", toggle);
		document.body.appendChild(node);
		applyPlacement();
	}

	function syncLauncher() {
		var launcher = launcherNode();
		if (launcher) {
			launcher.classList.toggle("is-live", Boolean(softphoneCall || ipCall));
		}
	}

	// ---------------------------------------------------------------- open / close

	function open() {
		if (!engineReady()) {
			return;
		}
		var view = panel();
		opened = true;
		// A pending auto-close from the call that just ended must not shut the panel the
		// operator has opened to make the next one.
		clearLinger();
		view.root.hidden = false;
		// Measured after the panel is shown: a hidden element has no width to clamp.
		applyPlacement();
		refreshEngineChip();
		view.searchInput.value = "";
		renderList([]);
		showStatus("", "");
		setCallButtons(Boolean(softphoneCall || ipCall));
		renderActiveCall();
		if (text(view.input.value, "")) {
			onTyped();
		} else {
			renderMatch("");
		}
		bindFeeds();
		syncLauncher();
	}

	function close() {
		opened = false;
		clearTimer("search");
		clearTimer("lookup");
		clearLinger();
		clearTicker();
		if (ui) {
			ui.root.hidden = true;
		}
		// The call-state feed stays bound on purpose. A call outlives this panel, so the
		// panel must still learn that it ended while it was closed — otherwise reopening
		// would show a call that is already over. Nothing here ends a call.
	}

	function toggle() {
		if (opened) {
			close();
		} else {
			open();
		}
	}

	function closeIfIdle() {
		// Closing while a call is running would hide the only honest report of it.
		if (opened && !softphoneCall && !ipCall) {
			close();
		}
	}

	// ---------------------------------------------------------------- keypad

	function appendKey(digit) {
		var view = panel();
		view.input.value = (view.input.value || "") + digit;
		onTyped();
	}

	function eraseLast() {
		var view = panel();
		view.input.value = (view.input.value || "").slice(0, -1);
		onTyped();
	}

	function clearTimer(which) {
		if (which === "search" && searchTimer) {
			window.clearTimeout(searchTimer);
			searchTimer = null;
		}
		if (which === "lookup" && lookupTimer) {
			window.clearTimeout(lookupTimer);
			lookupTimer = null;
		}
	}

	function clearLinger() {
		if (lingerTimer) {
			window.clearTimeout(lingerTimer);
			lingerTimer = null;
		}
	}

	function onTyped() {
		var value = text(panel().input.value, "");
		clearTimer("lookup");
		// A newer keystroke owns the answer now: an in-flight lookup for the old number
		// must not paint over it when it lands.
		requestSeq += 1;
		if (!value) {
			renderMatch("");
			return;
		}
		// Keep the last known name on screen (dimmed) until the new answer arrives. Clearing
		// it here made the panel blink and change height on every digit.
		markMatchPending();
		lookupTimer = window.setTimeout(function () {
			identify(value);
		}, LOOKUP_DEBOUNCE_MS);
	}

	// ---------------------------------------------------------------- typing match

	// The name under the number is the server's answer, from the same resolver the popup
	// uses. The browser matches nothing itself, so it cannot disagree with the popup.
	function identify(number) {
		var call = action();
		if (!call || typeof call.identify !== "function") {
			return;
		}
		var seq = ++requestSeq;
		call.identify(number)
			.then(function (answer) {
				if (seq !== requestSeq || !ui) {
					return;
				}
				renderMatch(text(answer && answer.label, ""), answer);
			})
			.catch(function () {
				if (seq !== requestSeq || !ui) {
					return;
				}
				// A number nobody knows is the ordinary case, not an error to show.
				renderMatch("");
			});
	}

	// Dim the previous answer while a new lookup is pending. The line keeps its text and
	// its height, so nothing moves between keystrokes.
	function markMatchPending() {
		if (!ui || !ui.match.textContent) {
			return;
		}
		ui.match.classList.add("navatel-dial__match--stale");
	}

	function renderMatch(label, answer) {
		if (!ui) {
			return;
		}
		ui.match.className = "navatel-dial__match";
		if (!label) {
			ui.match.textContent = "";
			return;
		}
		if (answer && answer.ambiguous) {
			ui.match.classList.add("navatel-dial__match--warn");
			ui.match.textContent = "چند مخاطب با این شماره ثبت شده است";
			return;
		}
		if (answer && answer.internal) {
			ui.match.classList.add("navatel-dial__match--internal");
			ui.match.textContent = "داخلی: " + label;
			return;
		}
		ui.match.textContent = label;
	}

	// ---------------------------------------------------------------- phonebook search

	function onSearched() {
		clearTimer("search");
		var query = text(panel().searchInput.value, "");
		if (!query) {
			renderList([]);
			return;
		}
		searchTimer = window.setTimeout(function () {
			runSearch(query);
		}, SEARCH_DEBOUNCE_MS);
	}

	function runSearch(query) {
		var call = action();
		if (!call || typeof call.search !== "function") {
			return;
		}
		call.search(query, SEARCH_LIMIT)
			.then(function (answer) {
				if (!ui || text(ui.searchInput.value, "") !== query) {
					return;
				}
				renderList((answer && answer.results) || [], Boolean(answer && answer.truncated));
			})
			.catch(function () {
				renderList([]);
			});
	}

	function renderList(results, truncated) {
		if (!ui) {
			return;
		}
		ui.list.textContent = "";
		results.forEach(function (row) {
			var label = text(row.label, "");
			var number = text(row.number, "");
			if (!number) {
				return;
			}
			var item = el("button", "navatel-dial__item");
			item.type = "button";
			item.appendChild(el("span", "", label || "بدون نام"));
			var meta = el("span", "navatel-dial__item-meta", text(row.number_display, number));
			if (row.internal) {
				meta.textContent = meta.textContent + " — داخلی";
			}
			item.appendChild(meta);
			item.addEventListener("click", function () {
				var field = panel().input;
				field.value = number;
				onTyped();
				field.focus();
			});
			ui.list.appendChild(item);
		});
		if (truncated) {
			ui.list.appendChild(
				el("div", "navatel-dial__note", "نتایج بیشتر است؛ عبارت دقیق‌تری وارد کنید.")
			);
		}
	}

	// ---------------------------------------------------------------- the call

	function place() {
		if (dialing) {
			// The server or the browser phone is still answering the first press.
			return;
		}
		if (softphoneCall || ipCall) {
			showStatus("یک تماس در جریان است.", "bad");
			return;
		}
		var destination = text(panel().input.value, "");
		if (!destination) {
			showStatus("شمارهٔ مقصد را وارد کنید.", "bad");
			return;
		}
		var call = action();
		if (!call || typeof call.dial !== "function") {
			showStatus("ابزار تماس نواتل در این صفحه بارگذاری نشده است.", "bad");
			return;
		}
		// The engine answers with the server's own decision, so the panel reports it. Its
		// own messages are captured into the panel instead of a second toast: one call,
		// one place to read about it.
		dialing = true;
		if (ui) {
			ui.callButton.disabled = true;
		}
		showStatus("در حال اتصال…", "");
		call.dial({ phone: destination }, { toast: statusToast() }).then(function (answer) {
			dialing = false;
			if (!answer) {
				// The failure reason was already written into the panel by the engine.
				setCallButtons(Boolean(ipCall));
				return;
			}
			if (answer.mode === "webrtc") {
				softphoneCall = { label: BROWSER_TALKING, started_at: 0, pending: DIALING_BROWSER };
				setCallButtons(true);
				renderActiveCall();
				return;
			}
			if (answer.ok) {
				ipCall = {
					label: DESK_TALKING,
					started_at: 0,
					pending:
						text(answer.message, "درخواست تماس ارسال شد.") +
						" — کنترل تماس روی تلفن IP انجام می‌شود.",
					pending_kind: "muted"
				};
				setCallButtons(true);
				renderActiveCall();
				return;
			}
			setCallButtons(false);
			showStatus(text(answer.message, "تماس آغاز نشد."), "bad");
		}, function (error) {
			dialing = false;
			setCallButtons(Boolean(ipCall));
			showStatus("تماس آغاز نشد: " + text(error && error.message, "خطای نامشخص"), "bad");
		});
	}

	function hangup() {
		if (softphoneCall) {
			var phone = window.NavatelBrowserPhone;
			if (phone && typeof phone.hangup === "function") {
				phone.hangup();
				showStatus("در حال پایان دادن به تماس…", "");
				return;
			}
		}
		if (ipCall) {
			// The desk phone owns an IP-phone call: this panel has no control channel for
			// it, and pretending otherwise is what the app refuses to do everywhere else.
			ipCall = null;
			setCallButtons(false);
			showStatus("تماس روی تلفن IP شما ادامه دارد؛ برای پایان، گوشی را بگذارید.", "muted");
			return;
		}
		showStatus("تماسی برای پایان دادن وجود ندارد.", "");
	}

	function setCallButtons(calling) {
		syncLauncher();
		if (!ui) {
			return;
		}
		ui.callButton.hidden = Boolean(calling);
		ui.stopButton.hidden = !calling;
		ui.callButton.disabled = Boolean(calling);
	}

	// The engine's own messages, written into the panel. No toast is raised, because the
	// panel is where the operator is looking while dialling.
	function statusToast() {
		return {
			success: function (message) {
				showStatus(text(message, ""), "");
			},
			error: function (message) {
				showStatus(text(message, ""), "bad");
			}
		};
	}

	function showStatus(message, kind) {
		if (!ui) {
			return;
		}
		if (!message) {
			ui.status.hidden = true;
			ui.status.textContent = "";
			return;
		}
		ui.status.hidden = false;
		ui.status.className = "navatel-dial__status" + (kind ? " navatel-dial__status--" + kind : "");
		ui.status.textContent = message;
	}

	function refreshEngineChip() {
		var call = action();
		if (!ui) {
			return;
		}
		if (!call || typeof call.settings !== "function") {
			ui.chip.textContent = "—";
			return;
		}
		call.settings().then(function (settings) {
			if (!ui) {
				return;
			}
			// The server answers with the label of «روش استفاده از تلفن», written by the
			// app itself, so the panel shows the same words the settings page does.
			ui.chip.textContent = text(settings && settings.device_mode, "—");
		});
	}

	// ---------------------------------------------------------------- call state

	// Bound once per document and never unbound while the page lives, so the panel's idea
	// of the call is true even while the panel itself is closed.
	function bindFeeds() {
		var call = action();
		if (!call) {
			return;
		}
		if (typeof call.onCallState === "function" && !unsubscribeState) {
			unsubscribeState = call.onCallState(onCallState);
		}
		if (typeof call.onIpPhoneEvent === "function" && !unsubscribeIp) {
			unsubscribeIp = call.onIpPhoneEvent(onIpPhoneEvent);
		}
	}

	function unbindFeeds() {
		if (typeof unsubscribeState === "function") {
			unsubscribeState();
		}
		if (typeof unsubscribeIp === "function") {
			unsubscribeIp();
		}
		unsubscribeState = null;
		unsubscribeIp = null;
	}

	// What the panel should say about the call it is holding right now — used when it is
	// opened in the middle of one, so a reopened panel never looks idle.
	function renderActiveCall() {
		var call = softphoneCall || ipCall;
		if (!call) {
			return;
		}
		if (call.started_at) {
			showTalking(call);
			startTicker();
			return;
		}
		showStatus(text(call.pending, "در حال شماره‌گیری…"), call.pending_kind || "");
	}

	// The browser phone reports phases, not sentences: «در حال شماره‌گیری» is the phase
	// «active» before the session is confirmed, and the duration only starts once it is.
	function onCallState(state) {
		if (!state) {
			return;
		}
		if (state.phase === "incoming") {
			showStatus(INCOMING_HERE, "");
			return;
		}
		if (state.phase === "active") {
			if (!softphoneCall) {
				// A call this panel did not start is still this browser's call.
				softphoneCall = { label: BROWSER_TALKING, started_at: 0 };
			}
			softphoneCall.started_at = state.started_at || 0;
			softphoneCall.pending =
				state.outgoing_state === "ringing"
					? "در حال زنگ خوردن…"
					: state.outgoing_state === "calling"
						? "در حال شماره‌گیری…"
						: DIALING_BROWSER;
			dialing = false;
			setCallButtons(true);
			renderActiveCall();
			return;
		}
		if (state.phase === "ended" || state.phase === "idle") {
			if (!softphoneCall) {
				return;
			}
			var failed = text(state.last_failure, "");
			softphoneCall = null;
			dialing = false;
			clearTicker();
			setCallButtons(Boolean(ipCall));
			showStatus(failed ? "تماس برقرار نشد: " + failed : "تماس پایان یافت.", failed ? "bad" : "");
			linger(closeIfIdle);
		}
	}

	function showTalking(call) {
		showStatus(call.label + duration(call.started_at), "live");
	}

	// The duration is re-read from the clock once a second rather than from the state feed,
	// so a phone that stops broadcasting still shows an honest, moving timer. One ticker
	// serves both transports: only one of them can hold a call at a time.
	function startTicker() {
		if (tickerTimer || !ui) {
			return;
		}
		tickerTimer = window.setInterval(function () {
			var call = softphoneCall || ipCall;
			if (!call || !call.started_at) {
				clearTicker();
				return;
			}
			showTalking(call);
		}, 1000);
	}

	function clearTicker() {
		if (tickerTimer) {
			window.clearInterval(tickerTimer);
			tickerTimer = null;
		}
	}

	// The IP-phone progress the server reports on the realtime channel: the same events
	// the popup shows, so the dialer and the popup can never tell two different stories.
	function onIpPhoneEvent(data) {
		if (!ipCall || !data) {
			return;
		}
		var kind = text(data.event_type, "").toLowerCase();
		if (kind === "ringing") {
			showStatus("تلفن IP شما زنگ می‌خورد…", "");
			return;
		}
		if (kind === "answer") {
			ipCall.label = DESK_TALKING;
			ipCall.started_at = ipCall.started_at || Date.now();
			showTalking(ipCall);
			startTicker();
			return;
		}
		if (kind === "hangup") {
			ipCall = null;
			setCallButtons(false);
			clearTicker();
			showStatus("تماس پایان یافت.", "");
			linger(closeIfIdle);
		}
	}

	function duration(startedAt) {
		var seconds = Math.max(0, Math.floor((Date.now() - (startedAt || Date.now())) / 1000));
		var minutes = Math.floor(seconds / 60);
		var rest = seconds % 60;
		return (minutes < 10 ? "0" : "") + minutes + ":" + (rest < 10 ? "0" : "") + rest;
	}

	function linger(callback) {
		clearLinger();
		lingerTimer = window.setTimeout(function () {
			lingerTimer = null;
			callback();
		}, ENDED_LINGER_MS);
	}

	// ---------------------------------------------------------------- closing by click

	// A press anywhere outside the panel closes it. A press *on* the launcher is left for
	// the launcher's own click to turn into a toggle — treating it as «outside» here would
	// close the panel and let the very same click reopen it.
	function onPointerDown(event) {
		if (!opened) {
			return;
		}
		var target = event.target;
		if (target && target.nodeType !== 1) {
			target = target.parentNode;
		}
		if (!target) {
			return;
		}
		if (ui && ui.root.contains(target)) {
			return;
		}
		var launcher = launcherNode();
		if (launcher && launcher.contains(target)) {
			return;
		}
		close();
	}

	// ---------------------------------------------------------------- keyboard

	function onKeyDown(event) {
		if (!opened || !ui) {
			return;
		}
		var key = event.key;
		var typingElsewhere =
			event.target &&
			(event.target.tagName === "INPUT" || event.target.tagName === "TEXTAREA") &&
			event.target !== ui.input;

		if (key === "Escape") {
			event.preventDefault();
			close();
			return;
		}
		if (typingElsewhere) {
			// The search box is for typing, not for dialling.
			return;
		}
		if (key === "-") {
			event.preventDefault();
			hangup();
			return;
		}
		if (key === "Backspace") {
			event.preventDefault();
			eraseLast();
			return;
		}
		if (key === "Enter") {
			event.preventDefault();
			place();
			return;
		}
		if (/^[0-9*#]$/.test(key)) {
			// The field already has focus, so its own input event does the work. Forcing
			// the digit here as well would write it twice.
			if (event.target !== ui.input) {
				event.preventDefault();
				appendKey(key);
			}
		}
	}

	// ---------------------------------------------------------------- public surface

	window.NavatelDialer = {
		open: open,
		close: close,
		toggle: toggle,
		isOpen: function () {
			return opened;
		},
		// Re-read «نمایش دکمهٔ شناور شماره‌گیر» and add or remove the widget accordingly.
		// Called once on load; exposed so a settings change can be applied without waiting
		// for a new page, and so a test can drive both states.
		refresh: applyScope,
		// Removing the panel must leave nothing behind: a listener that outlives the view
		// would keep answering clicks and key presses for a widget that no longer exists.
		destroy: function () {
			removeSurface();
			bound = false;
		}
	};

	// Is the floating dialer allowed in this shell? The rule is the app's, not this file's:
	// ``NavatelCall.surfaceAllowed`` holds it, so the notice and the dialer cannot disagree.
	// A shell that never loaded the action file, or an answer that never arrived, keeps
	// today's behaviour — the launcher is shown — because a display preference must not be
	// able to remove a working surface by accident.
	function allowed() {
		var call = action();
		if (!call || typeof call.settings !== "function" || typeof call.surfaceAllowed !== "function") {
			return Promise.resolve(true);
		}
		return call.settings().then(
			function (settings) {
				var scope = settings && settings.dialer_scope;
				if (!scope) {
					return true;
				}
				return call.surfaceAllowed(scope);
			},
			function () {
				return true;
			}
		);
	}

	function applyScope() {
		return allowed().then(function (ok) {
			if (!ok) {
				removeSurface();
				return false;
			}
			wire();
			return true;
		});
	}

	// Every document-wide listener is added here, and only once, so «is the widget wired»
	// and «are the listeners attached» can never say two different things.
	function wire() {
		if (wired) {
			return;
		}
		wired = true;
		mountLauncher();
		// The outside-press check runs first, before any handler of the element that was
		// pressed, so a component that stops propagation cannot leave the panel open.
		document.addEventListener(POINTER_EVENT, onPointerDown, true);
		// The keyboard is deliberately left on the ordinary phase: this panel has no
		// document-wide shortcut, it answers keys only while it is open.
		document.addEventListener("keydown", onKeyDown);
		window.addEventListener("resize", onResize);
		bindFeeds();
		syncLauncher();
	}

	// The exact inverse of ``wire``. This never ends a call: a call belongs to the browser
	// phone or to the desk phone, and this widget is only a view over it.
	function removeSurface() {
		document.removeEventListener("keydown", onKeyDown);
		document.removeEventListener(POINTER_EVENT, onPointerDown, true);
		window.removeEventListener("resize", onResize);
		unbindFeeds();
		clearTimer("search");
		clearTimer("lookup");
		clearLinger();
		clearTicker();
		var launcher = launcherNode();
		if (launcher) {
			launcher.remove();
		}
		if (ui) {
			ui.root.remove();
			ui = null;
		}
		opened = false;
		wired = false;
	}

	function start() {
		if (bound) {
			return;
		}
		bound = true;
		applyScope();
	}

	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", start);
	} else {
		start();
	}
})();
