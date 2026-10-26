// Layout and theme regression test for the IP-phone call notice
// (``public/js/navatel_call_actions.js`` -> ``#navatel-phone-notice``).
//
// The file is loaded unmodified into a blank RTL page. The notice is rendered through its
// public entry point, ``window.NavatelPhoneNotice``, with a stub-free environment: the
// settings request fails and the documented default scope is used.
//
//   NODE_PATH="$HOME/smartprocess-dev/.js-tools/node_modules" \
//   node smartprocess_navatel/tests/js/notice_layout.mjs [path-to-another-copy]

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SOURCE_PATH =
	process.argv[2] || path.resolve(HERE, "..", "..", "public", "js", "navatel_call_actions.js");
const SOURCE = fs.readFileSync(SOURCE_PATH, "utf8");
const OUT = process.argv[3] || "/tmp/opencode/artifacts/navatel-ui-preview";
fs.mkdirSync(OUT, { recursive: true });

const PAGE = `<!doctype html><html dir="rtl" lang="fa"><head><meta charset="utf-8"></head>
<body></body></html>`;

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

const LONG_NAME = "شرکت بازرگانی بین‌المللی نمونهٔ بسیار طولانی برای آزمون شکستن نام در پنجره";
const NOTICE = {
	mode: "ip_phone",
	event_type: "ringing",
	party_label: "امیر اسعد",
	party_number: "+98 912 000 0000",
	internal_label: "امیر اسعد",
};

async function render(page, payload) {
	await page.evaluate((data) => window.NavatelPhoneNotice(data), payload);
	await page.waitForSelector("#navatel-phone-notice:not([hidden])");
	await page.waitForTimeout(120);
}

async function metrics(page) {
	return page.evaluate(() => {
		const card = document.getElementById("navatel-phone-notice");
		const number = card.querySelector(".navatel-notice__number");
		const name = card.querySelector(".navatel-notice__caller");
		const close = card.querySelector(".navatel-notice__close");
		const rect = card.getBoundingClientRect();
		return {
			rect: {
				x: Math.round(rect.x),
				y: Math.round(rect.y),
				w: Math.round(rect.width),
				h: Math.round(rect.height),
				bottom: Math.round(rect.bottom),
				right: Math.round(rect.right),
			},
			title: card.querySelector(".navatel-notice__title").textContent,
			chip: card.querySelector(".navatel-notice__mode").textContent,
			name: name.textContent,
			number: number.textContent,
			numberDir: getComputedStyle(number).direction,
			numberWraps: number.scrollWidth > number.clientWidth + 1,
			nameHeight: Math.round(name.getBoundingClientRect().height),
			meta: card.querySelector(".navatel-notice__meta").textContent,
			note: card.querySelector(".navatel-notice__note").textContent,
			closeAria: close ? close.getAttribute("aria-label") : null,
			overflow: card.scrollWidth > card.clientWidth + 1,
			docOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
			bg: getComputedStyle(card).backgroundColor,
		};
	});
}

const browser = await chromium.launch({
	headless: true,
	args: ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
});
const context = await browser.newContext({ viewport: { width: 1366, height: 900 }, locale: "fa-IR" });
const page = await context.newPage();
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));
page.on("console", (msg) => {
	if (msg.type() === "error" && !/net::ERR|Failed to load resource/i.test(msg.text())) {
		errors.push(msg.text());
	}
});

await page.setContent(PAGE, { waitUntil: "domcontentloaded" });
await page.addScriptTag({ content: SOURCE });
await render(page, NOTICE);
const light = await metrics(page);

check("title is «تماس ورودی»", () => assert.equal(light.title, "تماس ورودی"));
check("mode chip says «تلفن IP»", () => assert.equal(light.chip, "تلفن IP"));
check("caller name is shown", () => assert.equal(light.name, "امیر اسعد"));
check("number is shown and LTR", () => {
	assert.equal(light.number, "+98 912 000 0000");
	assert.equal(light.numberDir, "ltr");
	assert.equal(light.numberWraps, false);
});
check("recipient line is separate", () => assert.match(light.meta, /به: امیر اسعد/));
check("one short IP-phone note", () =>
	assert.equal(light.note, "کنترل تماس روی تلفن IP انجام می‌شود"));
check("small round close control", () => assert.match(light.closeAria || "", /بستن/));
check("card is 340px wide, 84px above the bottom", () => {
	assert.ok(light.rect.w >= 338 && light.rect.w <= 342, `width ${light.rect.w}`);
	assert.equal(light.rect.bottom, 900 - 84);
});
check("no horizontal overflow inside the card or the page", () => {
	assert.equal(light.overflow, false);
	assert.equal(light.docOverflow, false);
});
check("light surface", () => assert.equal(light.bg, "rgb(255, 255, 255)"));
await page.screenshot({ path: path.join(OUT, "notice-light.png") });

await page.evaluate(() => document.documentElement.setAttribute("data-theme", "dark"));
await page.waitForTimeout(80);
const dark = await metrics(page);
check("dark mode changes the surface", () => assert.equal(dark.bg, "rgb(31, 41, 55)"));
await page.screenshot({ path: path.join(OUT, "notice-dark.png") });
await page.evaluate(() => document.documentElement.removeAttribute("data-theme"));

await render(page, { ...NOTICE, party_label: LONG_NAME });
const longName = await metrics(page);
check("long name is clamped without breaking the card", () => {
	assert.ok(longName.nameHeight <= 48, `name height ${longName.nameHeight}`);
	assert.equal(longName.overflow, false);
});
check("long name does not move the card out of place", () => {
	assert.ok(longName.rect.w >= 338 && longName.rect.w <= 342);
	assert.equal(longName.rect.bottom, 900 - 84);
});

await page.setViewportSize({ width: 390, height: 844 });
await render(page, NOTICE);
const mobile = await metrics(page);
check("mobile: card spans the safe width", () => {
	assert.ok(mobile.rect.x >= 11 && mobile.rect.x <= 13, `x ${mobile.rect.x}`);
	assert.ok(mobile.rect.right >= 377 && mobile.rect.right <= 379, `right ${mobile.rect.right}`);
});
check("mobile: no page overflow", () => assert.equal(mobile.docOverflow, false));
await page.screenshot({ path: path.join(OUT, "notice-mobile.png") });

await page.setViewportSize({ width: 1366, height: 900 });
await render(page, { ...NOTICE, event_type: "hangup" });
const ended = await metrics(page);
check("hangup: chip and no technical note", () => {
	assert.equal(ended.chip, "پایان یافت");
	assert.equal(ended.note, "");
});

await page.click(".navatel-notice__close");
const hidden = await page.evaluate(() => document.getElementById("navatel-phone-notice").hidden);
check("close hides the notice", () => assert.equal(hidden, true));

check("no page errors", () => assert.deepEqual(errors, []));

await browser.close();
console.log(failures ? `\n${failures} failing check(s)` : "\nall notice layout checks passed");
process.exit(failures ? 1 : 0);
