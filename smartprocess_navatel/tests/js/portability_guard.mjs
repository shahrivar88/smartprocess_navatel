// Portability guard: fails when the tree contains environment-specific or private data,
// or when a required public document is missing.
//
//   node smartprocess_navatel/tests/js/portability_guard.mjs
//
// Dependency-free. Run it before every release and in CI. It is intentionally strict:
// placeholders such as <site-name> / <public-host> are the correct form.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const SELF = path.relative(ROOT, fileURLToPath(import.meta.url));
const SKIP_DIRS = new Set([".git", "node_modules", "__pycache__", ".ruff_cache", ".pytest_cache", ".venv"]);
const SKIP_EXT = new Set([".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".zip", ".gz", ".pyc"]);

const FORBIDDEN = [
	[/erp\.local/i, "internal site name"],
	[/smartprocess\.co/i, "private public domain"],
	[/192\.168\.\d+/i, "private IP address"],
	[/frappe_docker/i, "private Docker layout"],
	[/smartprocess-erpnext/i, "private Compose project"],
	[/smartprocess-pre/i, "private Linux user"],
	[/smartprocess-dev/i, "private workspace name"],
	[/\/home\/smartprocess/i, "private host path"],
	[/@gmail\.com/i, "real personal email"],
	[/shahrivar88|babak\.azizi/i, "real account name"],
	[/HANDOFF-2026/i, "private handoff document"],
	[/BEGIN (RSA|OPENSSH|EC|PGP) PRIVATE KEY/, "private key material"],
];

const REQUIRED = [
	"README.md",
	"README.fa.md",
	"CHANGELOG.md",
	"SECURITY.md",
	"CONTRIBUTING.md",
	"CODE_OF_CONDUCT.md",
	"AGENTS.md",
	"pyproject.toml",
	"docs/installation.md",
	"docs/configuration.md",
	"docs/architecture.md",
	"docs/realtime.md",
	"docs/webhooks.md",
	"docs/webrtc.md",
	"docs/troubleshooting.md",
	"docs/compatibility.md",
	"docs/development.md",
	"docs/deployment.md",
	".github/workflows/ci.yml",
];

function walk(dir, out = []) {
	for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
		if (entry.isDirectory()) {
			if (!SKIP_DIRS.has(entry.name)) walk(path.join(dir, entry.name), out);
			continue;
		}
		const full = path.join(dir, entry.name);
		if (path.relative(ROOT, full) === SELF) continue;
		if (SKIP_EXT.has(path.extname(entry.name).toLowerCase())) continue;
		out.push(full);
	}
	return out;
}

const failures = [];
const warnings = [];

for (const file of walk(ROOT)) {
	const rel = path.relative(ROOT, file);
	let text;
	try {
		text = fs.readFileSync(file, "utf8");
	} catch {
		continue;
	}
	const lines = text.split("\n");
	lines.forEach((line, index) => {
		for (const [pattern, label] of FORBIDDEN) {
			if (pattern.test(line)) {
				failures.push(`${rel}:${index + 1}: ${label}`);
			}
		}
	});
}

for (const rel of REQUIRED) {
	if (!fs.existsSync(path.join(ROOT, rel))) {
		failures.push(`missing required document: ${rel}`);
	}
}

// The license is not selected. A filled-in LICENSE is a deliberate act and needs review;
// the MIT scaffold placeholder must not ship.
const license = path.join(ROOT, "LICENSE");
const scaffold = path.join(ROOT, "license.txt");
if (fs.existsSync(scaffold)) failures.push("license.txt is an unchecked MIT scaffold; remove it");
if (fs.existsSync(license)) warnings.push("LICENSE exists — confirm the license decision and update app_license");
else warnings.push("LICENSE is absent (expected until the license is selected)");

const privateDocs = fs.existsSync(path.join(ROOT, "docs"))
	? fs.readdirSync(path.join(ROOT, "docs")).filter((name) => /^HANDOFF|^PRODUCTION_|^SECURITY_REVIEW|^SKILLS/i.test(name))
	: [];
if (privateDocs.length) failures.push(`private documents in docs/: ${privateDocs.join(", ")}`);

console.log(`scanned ${walk(ROOT).length} file(s) under ${ROOT}`);
for (const warning of warnings) console.log(`warn ${warning}`);
for (const failure of failures) console.log(`FAIL ${failure}`);
console.log(failures.length ? `\n${failures.length} portability failure(s)` : "\nportability guard passed");
process.exit(failures.length ? 1 : 0);
