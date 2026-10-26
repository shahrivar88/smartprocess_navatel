// Visual contract for the WebRTC incoming-call overlay (``navatel_softphone.js``).
//
// The overlay is built by the real file into a blank page; its state is normally driven by
// JsSIP, which cannot be faked here. So this test asserts the structure the real code
// builds, then renders the two action buttons into that real container to verify the
// shared design tokens (colour, height, RTL, dark mode, mobile). Functional behaviour of
// answer/reject is covered by the live popup check, not here.
//
//   NODE_PATH="$HOME/smartprocess-dev/.js-tools/node_modules" \
//   node smartprocess_navatel/tests/js/overlay_layout.mjs [out-dir]

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SOURCE_PATH = path.resolve(HERE, "..", "..", "public", "js", "navatel_softphone.js");
const SOURCE = fs.readFileSync(SOURCE_PATH, "utf8");
const OUT = process.argv[2] || "/tmp/opencode/artifacts/navatel-ui-preview";
fs.mkdirSync(OUT, { recursive: true });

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

const browser = await chromium.launch({
	headless: true,
	args: ["--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage"],
});
const context = await browser.newContext({ viewport: { width: 1366, height: 900 }, locale: "fa-IR" });
const page = await context.newPage();
const errors = [];
page.on("pageerror", (error) => errors.push(String(error)));

await page.setContent(
	'<!doctype html><html dir="rtl" lang="fa"><head><meta charset="utf-8"></head><body></body></html>',
);
await page.addScriptTag({ content: SOURCE });
await page.waitForSelector("#navatel-call-overlay", { state: "attached", timeout: 15000 });

const structure = await page.evaluate(() => {
	const root = document.getElementById("navatel-call-overlay");
	return {
		classes: root.className,
		head: root.querySelectorAll(".navatel-overlay__head").length,
		title: root.querySelectorAll(".navatel-overlay__title").length,
		chip: root.querySelectorAll(".navatel-overlay__chip").length,
		avatarIcon: root.querySelectorAll(".navatel-overlay .nv-avatar svg").length,
		buttons: root.querySelectorAll(".navatel-overlay__buttons").length,
		status: root.querySelectorAll(".navatel-overlay__status").length,
		closeHidden: root.querySelector(".navatel-overlay__close").hidden,
	};
});

check("overlay uses the shared card", () => assert.equal(structure.classes, "nv-card navatel-overlay"));
check("header, caller, actions and status exist", () => {
	assert.ok(structure.head === 1 && structure.title === 1 && structure.chip === 1);
	assert.ok(structure.buttons === 1 && structure.status === 1);
});
check("caller has the small handset badge", () => assert.equal(structure.avatarIcon, 1));
check("close is hidden while the call is not dismissable", () => assert.equal(structure.closeHidden, true));

// Preview data only: the container and every class are the real ones.
await page.evaluate(() => {
	const root = document.getElementById("navatel-call-overlay");
	root.hidden = false;
	root.querySelector(".navatel-overlay__title").textContent = "تماس ورودی";
	const chip = root.querySelector(".navatel-overlay__chip");
	chip.hidden = false;
	chip.textContent = "تلفن مرورگری";
	root.querySelector(".navatel-overlay__caller").textContent =
		"شرکت بازرگانی بین‌المللی نمونهٔ بسیار طولانی برای آزمون شکستن نام";
	root.querySelector(".navatel-overlay__number").textContent = "+49 30 12345678";
	root.querySelector(".navatel-overlay__recipient").textContent = "به: امیر اسعد";
	root.querySelector(".navatel-overlay__note").textContent = "";
	root.querySelector(".navatel-overlay__close").hidden = false;

	const buttons = root.querySelector(".navatel-overlay__buttons");
	const make = (label, cls) => {
		const b = document.createElement("button");
		b.type = "button";
		b.className = "nv-btn navatel-overlay__btn " + cls;
		const span = document.createElement("span");
		span.className = "nv-btn__label";
		span.textContent = label;
		b.appendChild(span);
		buttons.appendChild(b);
		return b;
	};
	make("پاسخ", "nv-btn--success navatel-overlay__btn--primary");
	make("رد تماس", "nv-btn--danger navatel-overlay__btn--danger");
	root.querySelector(".navatel-overlay__status").textContent = "00:00";
});

const metrics = await page.evaluate(() => {
	const root = document.getElementById("navatel-call-overlay");
	const rect = root.getBoundingClientRect();
	const buttons = [...root.querySelectorAll(".navatel-overlay__buttons .nv-btn")];
	const name = root.querySelector(".navatel-overlay__caller");
	const number = root.querySelector(".navatel-overlay__number");
	return {
		rect: { w: Math.round(rect.width), bottom: Math.round(rect.bottom), right: Math.round(rect.right) },
		dir: getComputedStyle(root).direction,
		nameHeight: Math.round(name.getBoundingClientRect().height),
		numberDir: getComputedStyle(number).direction,
		numberWraps: number.scrollWidth > number.clientWidth + 1,
		overflow: root.scrollWidth > root.clientWidth + 1,
		docOverflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
		heights: buttons.map((b) => Math.round(b.getBoundingClientRect().height)),
		colors: buttons.map((b) => getComputedStyle(b).backgroundColor),
		bg: getComputedStyle(root).backgroundColor,
	};
});

check("card is 340px wide and sits above the dialer", () => {
	assert.ok(metrics.rect.w >= 338 && metrics.rect.w <= 342, `width ${metrics.rect.w}`);
	assert.equal(metrics.rect.bottom, 900 - 84);
});
check("RTL card, LTR number", () => {
	assert.equal(metrics.dir, "rtl");
	assert.equal(metrics.numberDir, "ltr");
	assert.equal(metrics.numberWraps, false);
});
check("long name is clamped, no overflow", () => {
	assert.ok(metrics.nameHeight <= 48, `name height ${metrics.nameHeight}`);
	assert.equal(metrics.overflow, false);
	assert.equal(metrics.docOverflow, false);
});
check("answer/reject are 38px and colour-coded", () => {
	assert.ok(metrics.heights.every((h) => h >= 38), JSON.stringify(metrics.heights));
	assert.deepEqual(metrics.colors, ["rgb(22, 163, 74)", "rgb(220, 38, 38)"]);
});

await page.screenshot({ path: path.join(OUT, "overlay-light.png") });

await page.evaluate(() => document.documentElement.setAttribute("data-theme", "dark"));
await page.waitForTimeout(80);
const dark = await page.evaluate(
	() => getComputedStyle(document.getElementById("navatel-call-overlay")).backgroundColor,
);
check("dark mode changes the surface", () => assert.equal(dark, "rgb(31, 41, 55)"));
await page.screenshot({ path: path.join(OUT, "overlay-dark.png") });
await page.evaluate(() => document.documentElement.removeAttribute("data-theme"));

await page.setViewportSize({ width: 390, height: 844 });
await page.waitForTimeout(80);
const mobile = await page.evaluate(() => {
	const r = document.getElementById("navatel-call-overlay").getBoundingClientRect();
	return {
		x: Math.round(r.x),
		right: Math.round(r.right),
		bottom: Math.round(r.bottom),
		overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth,
	};
});
check("mobile: fits with 12px margins and clears the launcher", () => {
	assert.ok(mobile.x >= 11 && mobile.x <= 13, `x ${mobile.x}`);
	assert.ok(mobile.right >= 377 && mobile.right <= 379, `right ${mobile.right}`);
	assert.equal(mobile.bottom, 844 - 84);
	assert.equal(mobile.overflow, false);
});
await page.screenshot({ path: path.join(OUT, "overlay-mobile.png") });

check("no page errors", () => assert.deepEqual(errors, []));

await browser.close();
console.log(failures ? `\n${failures} failing check(s)` : "\nall overlay layout checks passed");
console.log(`screenshots: ${OUT}`);
process.exit(failures ? 1 : 0);
