// Layout regression test for the dialer panel (``public/js/navatel_dialer.js``).
//
// The two defects this guards against are visual, so they are measured in a real
// browser, not in the fake DOM used by the other harnesses:
//
//   1. The panel carried a title, a footer «بستن» button and a keyboard hint, which made it
//      unnecessarily tall. The close control is now one small round «×» in the header.
//   2. Every keystroke cleared the name under the number, then a debounced lookup filled it
//      again. The line changed height, so the whole panel jumped while typing.
//
// The file is loaded unmodified into a blank RTL page with a stub ``NavatelCall``; the
// panel's own CSS is what is measured. No site, no login and no Docker are involved.
//
//   NODE_PATH="$HOME/smartprocess-dev/.js-tools/node_modules" \
//   node smartprocess_navatel/tests/js/dialer_layout.mjs [path-to-another-copy]

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SOURCE_PATH =
	process.argv[2] || path.resolve(HERE, "..", "..", "public", "js", "navatel_dialer.js");
const SOURCE = fs.readFileSync(SOURCE_PATH, "utf8");
void pathToFileURL(SOURCE_PATH).href;

const PAGE = `<!doctype html>
<html dir="rtl" lang="fa"><head><meta charset="utf-8"><title>dialer</title></head>
<body></body></html>`;

// The dialer is a view; this stub is the whole contract it expects from the action layer.
const STUB = `
window.NavatelCall = {
  settings: () => Promise.resolve({ device_mode: "تلفن IP", dialer_scope: "navatel_both" }),
  surfaceAllowed: () => Promise.resolve(true),
  identify: () => new Promise((resolve) => setTimeout(
    () => resolve({ label: "امیر اسعد", internal: true }), 120)),
  search: () => Promise.resolve({
    results: [{ label: "امیر اسعد", number: "09121234567", number_display: "0912 123 4567" }],
    truncated: false,
  }),
  onCallState: () => () => {},
  onIpPhoneEvent: () => () => {},
  dial: () => Promise.resolve({ ok: true, mode: "ip", message: "sent" }),
};
`;

let failures = 0;
function check(name, fn) {
	try {
		fn();
		console.log(`ok   ${name}`);
	} catch (error) {
		failures += 1;
		console.log(`FAIL ${name}\n     ${error.message}`);
	}
}

async function panelHeight(page) {
	return page.evaluate(() => {
		const root = document.querySelector(".navatel-dial");
		return Math.round(root.getBoundingClientRect().height);
	});
}

const browser = await chromium.launch({
	headless: true,
	args: ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
});
const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, locale: "fa-IR" });
await context.addInitScript({ content: STUB });
const page = await context.newPage();
const consoleErrors = [];
page.on("pageerror", (error) => consoleErrors.push(String(error)));
await page.setContent(PAGE, { waitUntil: "domcontentloaded" });
await page.addScriptTag({ content: SOURCE });
await page.waitForSelector("#navatel-dialer-launcher");
await page.evaluate(() => window.NavatelDialer.open());
await page.waitForSelector(".navatel-dial:not([hidden])");
await page.waitForFunction(
	() => document.querySelector(".navatel-dial__chip")?.textContent === "تلفن IP",
);
// The panel has a 140ms entrance animation; measure after it so the recorded height is the
// resting layout, not a scaled frame of the animation.
await page.waitForTimeout(250);

const structure = await page.evaluate(() => {
	const close = document.querySelector(".navatel-dial__close");
	const style = close ? getComputedStyle(close) : null;
	const root = document.querySelector(".navatel-dial");
	return {
		title: Boolean(document.querySelector(".navatel-dial__title")),
		foot: Boolean(document.querySelector(".navatel-dial__foot")),
		hint: root ? root.innerText.includes("Enter تماس") : true,
		closeText: close ? close.textContent : null,
		closeRadius: style ? style.borderRadius : null,
		closeBox: close ? Math.round(close.getBoundingClientRect().width) : 0,
		dir: root ? getComputedStyle(root).direction : null,
		matchHeight: Math.round(document.querySelector(".navatel-dial__match").getBoundingClientRect().height),
	};
});

check("no «شماره‌گیر» title", () => assert.equal(structure.title, false));
check("no footer / large close button", () => assert.equal(structure.foot, false));
check("no keyboard hint line", () => assert.equal(structure.hint, false));
check("close control is a single ×", () => assert.equal(structure.closeText.trim(), "×"));
check("close control is round", () => {
	assert.match(structure.closeRadius, /50%|13px/);
	assert.ok(structure.closeBox >= 24 && structure.closeBox <= 28, `width ${structure.closeBox}`);
});
check("panel is RTL", () => assert.equal(structure.dir, "rtl"));
check("name line has a fixed 18px height", () => assert.equal(structure.matchHeight, 18));

const heights = [];
heights.push({ at: "opened", value: await panelHeight(page) });

await page.fill(".navatel-dial__input", "0912");
heights.push({ at: "typing", value: await panelHeight(page) });
await page.waitForTimeout(400);
heights.push({ at: "identified", value: await panelHeight(page) });

await page.fill(".navatel-dial__input", "0912123");
heights.push({ at: "typing again", value: await panelHeight(page) });
await page.waitForTimeout(400);
heights.push({ at: "identified again", value: await panelHeight(page) });

const values = heights.map((item) => item.value);
check("panel height is stable while typing", () => {
	const min = Math.min(...values);
	const max = Math.max(...values);
	assert.ok(max - min <= 1, JSON.stringify(heights));
});

const matchText = await page.textContent(".navatel-dial__match");
check("identified name is shown", () => assert.match(matchText, /داخلی: امیر اسعد/));

check("panel is shorter than the old 560px layout", () => {
	assert.ok(values[0] < 560, `height ${values[0]}px`);
});

await page.click(".navatel-dial__close");
const hiddenAfterClose = await page.evaluate(
	() => document.querySelector(".navatel-dial").hidden,
);
check("close button hides the panel", () => assert.equal(hiddenAfterClose, true));

await page.setViewportSize({ width: 390, height: 844 });
await page.evaluate(() => window.NavatelDialer.open());
await page.waitForTimeout(250);
const mobile = await page.evaluate(() => {
	const root = document.querySelector(".navatel-dial").getBoundingClientRect();
	return {
		fitsRight: root.right <= window.innerWidth + 1,
		fitsLeft: root.left >= -1,
		overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
	};
});
check("mobile: panel fits the viewport", () => assert.equal(mobile.fitsLeft && mobile.fitsRight, true));
check("mobile: no horizontal overflow", () => assert.equal(mobile.overflow, false));

check("no page errors", () => assert.deepEqual(consoleErrors, []));

await browser.close();
console.log(failures ? `\n${failures} failing check(s)` : "\nall dialer layout checks passed");
process.exit(failures ? 1 : 0);
