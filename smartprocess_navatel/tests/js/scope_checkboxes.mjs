// Behavioural test for the «نمایش و اعلان تماس» Checkbox pair in the settings form.
//
// The form is the one place an operator chooses a display scope, and the whole point of
// this change is that it shows two independent Checkboxes while the *stored* value stays
// the single code the server, the CRM Call Log and every open tab read. Two defects are
// possible here and neither is visible by reading the file:
//
// 1. The pair and the stored code drifting apart, so the form shows a choice the row does
//    not make — the exact «two sources of truth» failure.
// 2. The pair being written into the document as well as the code, which would put a second
//    copy of the setting into every save.
//
// So the real file is run here, unmodified, against a fake Desk form: Frappe's own
// ``make_control`` is replaced by a control that reads and writes its input exactly like the
// standard Check control does, and the mapping is driven through the refresh handler the
// file registers, never by calling a private function.
//
//   node smartprocess_navatel/tests/js/scope_checkboxes.mjs [path-to-another-copy]
//
// The optional argument points the harness at another copy of the file, which is how a
// regression is shown to be what fails.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SOURCE_PATH =
	process.argv[2] ||
	path.resolve(HERE, "..", "..", "navatel", "doctype", "navatel_settings", "navatel_settings.js");
const SOURCE = fs.readFileSync(SOURCE_PATH, "utf8");

const DOCTYPE = "Navatel Settings";
const POPUP = "call_popup_scope";
const DIALER = "dialer_scope";

const CODES = {
	both: "navatel_both",
	crm: "navatel_crm",
	erpnext: "navatel_erpnext",
	off: "navatel_off",
};

// The table the DocType documents, restated here as the contract itself.
const PAIR_TO_CODE = [
	[1, 1, CODES.both],
	[1, 0, CODES.crm],
	[0, 1, CODES.erpnext],
	[0, 0, CODES.off],
];

// ------------------------------------------------------- a very small jQuery

function makeNode(tagName) {
	return {
		tagName,
		className: "",
		classes: [],
		attributes: {},
		children: [],
		parentNode: null,
		textContent: "",
	};
}

function parseTag(html) {
	const match = /^<([a-zA-Z]+)([^>]*?)><\/[a-zA-Z]+>$/.exec(String(html).trim());
	if (!match) throw new Error("the harness builds elements from a tag string only: " + html);
	const node = makeNode(match[1].toLowerCase());
	const cls = /class="([^"]*)"/.exec(match[2]);
	if (cls) {
		node.className = cls[1];
		node.classes = cls[1].split(/\s+/).filter(Boolean);
	}
	return node;
}

function wrap(node) {
	const api = {
		length: 1,
		node,
		get: () => node,
		text(value) {
			node.textContent = String(value);
			return api;
		},
		append(child) {
			const childApi = child && child.node ? child : wrap(child);
			childApi.appendTo(api);
			return api;
		},
		appendTo(target) {
			const parent = target && target.node ? target.node : target;
			parent.children.push(node);
			node.parentNode = parent;
			return api;
		},
		after(other) {
			const sibling = other && other.node ? other.node : other;
			const parent = node.parentNode;
			const at = parent.children.indexOf(node);
			parent.children.splice(at + 1, 0, sibling);
			sibling.parentNode = parent;
			return api;
		},
	};
	return api;
}

function jquery(html) {
	return wrap(parseTag(html));
}

// The parsed markup of one element, for assertions.
function classesOf(node) {
	return (node.className || "").split(/\s+/).filter(Boolean);
}

function findAll(node, className) {
	const found = [];
	const visit = (current) => {
		if (current !== node && classesOf(current).includes(className)) found.push(current);
		for (const child of current.children) visit(child);
	};
	visit(node);
	return found;
}

// ---------------------------------------------------- Frappe's Check control, faked

// ``ControlCheck`` in one object: ``set_value`` drives the input, ``get_value`` reads it.
// That is the whole contract the form depends on, so the fake keeps exactly it — and the
// fake's ``doc`` is a scratch object, never the form's, so a control that wrote into the
// document would be caught rather than hidden.
function makeControl(opts) {
	const state = { checked: 0 };
	const element = {
		tagName: "input",
		handlers: {},
		on(event, handler) {
			(this.handlers[event] ||= []).push(handler);
			return this;
		},
		click() {
			state.checked = state.checked ? 0 : 1;
			for (const handler of this.handlers.change || []) handler({});
		},
	};
	const control = {
		df: opts.df,
		parent: opts.parent,
		doc: opts.doc,
		$input: element,
		set_value(value) {
			state.checked = value ? 1 : 0;
			return Promise.resolve();
		},
		get_value() {
			return state.checked ? 1 : 0;
		},
		checked: () => state.checked === 1,
	};
	return control;
}

// ---------------------------------------------------------------- the fake form

function makeForm(values, { write = 1 } = {}) {
	const column = makeNode("div");
	column.classes = ["column"];
	const fields = {};

	[POPUP, DIALER].forEach((fieldname) => {
		const wrapper = makeNode("div");
		wrapper.classes = ["frappe-control"];
		column.children.push(wrapper);
		wrapper.parentNode = column;
		const field = {
			df: {
				fieldname,
				fieldtype: "Select",
				hidden: 0,
				options: Object.values(CODES).join("\n"),
			},
			$wrapper: wrap(wrapper),
		};
		fields[fieldname] = field;
		field.wrapper = wrapper;
	});

	const frm = {
		doc: Object.assign({ dial_actions_enabled: 1 }, values),
		perm: [{ write }],
		dirty: false,
		column,
		fields,
		get_field: (fieldname) => fields[fieldname],
		set_df_property(fieldname, property, value) {
			assert.ok(fields[fieldname], "a property was set on a field the form does not have");
			fields[fieldname].df[property] = value;
		},
		set_value(fieldname, value) {
			frm.doc[fieldname] = value;
			frm.dirty = true;
			return Promise.resolve();
		},
		add_custom_button() {},
	};
	return frm;
}

// ---------------------------------------------------------------- the fake browser

function loadForm(values, options = {}) {
	const handlers = {};
	const controls = [];
	const frm = makeForm(values, options);
	const context = vm.createContext({
		window: {},
		console,
		$: jquery,
		frappe: {
			ui: {
				form: {
					on(doctype, registered) {
						assert.equal(doctype, DOCTYPE, "the file registered itself on another DocType");
						Object.assign(handlers, registered);
					},
					make_control(opts) {
						// The control is built for a Checkbox of its own, never for the DocType:
						// a control carrying the form's own doctype would write into the model.
						assert.equal(opts.df.fieldtype, "Check", "a scope control is not a Check control");
						assert.equal(opts.doctype, undefined, "a scope control was bound to a DocType");
						assert.equal(opts.frm, undefined, "a scope control was bound to the form");
						const control = makeControl(opts);
						controls.push(control);
						return control;
					},
				},
			},
		},
	});
	vm.runInContext(SOURCE, context, { filename: SOURCE_PATH });
	assert.ok(handlers.refresh, "the file registered no refresh handler");
	return { frm, handlers, controls, context };
}

function refresh(loaded) {
	loaded.handlers.refresh(loaded.frm);
}

// The Checkbox pair of one setting, in the order the form builds it.
function pair(loaded, fieldname) {
	return loaded.controls.filter((control) => control.df.fieldname.startsWith(fieldname + "_"));
}

function boxOf(loaded, fieldname) {
	const wrapper = loaded.frm.fields[fieldname].wrapper;
	const at = wrapper.parentNode.children.indexOf(wrapper);
	return wrapper.parentNode.children[at + 1];
}

// ---------------------------------------------------------------- the scenarios

const scenarios = [];
const scenario = (name, body) => scenarios.push({ name, body });

// -------------------------------------------------- the stored value, both ways

scenario("The four Checkbox combinations are the four stored codes", () => {
	const loaded = loadForm({});
	const mapping = loaded.context.window.NavatelScopeForm;
	// Read through the same entry point the form uses, so the table cannot be checked
	// against a private copy of the rule.
	assert.ok(mapping, "the mapping was not exposed for the form to use");

	for (const [crm, erpnext, code] of PAIR_TO_CODE) {
		assert.equal(
			mapping.value(crm, erpnext),
			code,
			`the pair (${crm}, ${erpnext}) must store ${code}`
		);
	}
});

scenario("Every stored code shows the Checkbox pair that means it", () => {
	const loaded = loadForm({});
	const mapping = loaded.context.window.NavatelScopeForm;

	for (const [, , code] of PAIR_TO_CODE) {
		const flags = mapping.flags(code);
		assert.equal(typeof flags.crm, "boolean", "the pair is not booleans");
		assert.equal(typeof flags.erpnext, "boolean", "the pair is not booleans");
		// The round trip is the contract: what the form draws must store back unchanged.
		assert.equal(
			mapping.value(flags.crm, flags.erpnext),
			code,
			`${code} does not read back as ${code}`
		);
	}
});

scenario("A legacy spelling and an empty value read as what they mean", () => {
	const loaded = loadForm({});
	const mapping = loaded.context.window.NavatelScopeForm;

	// A site whose DocType has not been migrated still stores the option text itself.
	assert.equal(mapping.code("فقط CRM"), CODES.crm);
	assert.equal(mapping.code("کل ERPNext / Frappe"), CODES.both, "the legacy «both» label");

	// A display preference must never be able to take a working surface away: an empty or
	// unrecognised value keeps every surface, which is the documented default.
	for (const empty of ["", "   ", null, undefined, "nonsense"]) {
		assert.equal(mapping.code(empty), CODES.both, `an empty value (${empty}) silenced a surface`);
	}
	// An operator's own choice is stored as a code and passes through untouched.
	assert.equal(mapping.code(CODES.off), CODES.off);
});

// -------------------------------------------------- opening the form

scenario("Opening the form reads the stored value into the pair", () => {
	for (const [, , code] of PAIR_TO_CODE) {
		const loaded = loadForm({ [POPUP]: code, [DIALER]: code });
		refresh(loaded);

		const [crm, erpnext] = pair(loaded, POPUP);
		assert.ok(crm && erpnext, `the pair for ${code} was not built`);
		const flags = loaded.context.window.NavatelScopeForm.flags(code);

		assert.equal(crm.checked(), flags.crm, `${code} did not tick CRM correctly`);
		assert.equal(erpnext.checked(), flags.erpnext, `${code} did not tick ERPNext correctly`);
		// Nothing was written back just by opening the form.
		assert.equal(loaded.frm.doc[POPUP], code, "opening the form rewrote the stored value");
		assert.equal(loaded.frm.dirty, false, "opening the form marked it unsaved");
	}
});

scenario("The Select that stores the value is out of the way, not gone", () => {
	const loaded = loadForm({ [POPUP]: CODES.both, [DIALER]: CODES.off });
	refresh(loaded);

	for (const fieldname of [POPUP, DIALER]) {
		const field = loaded.frm.fields[fieldname];
		assert.equal(field.df.hidden, 1, `${fieldname} is still offered as a Select`);
		// The field, its options and its value are all left exactly as they were, so the API
		// and a stored row are untouched by a change of the input an operator uses.
		assert.equal(field.df.fieldtype, "Select", `${fieldname} stopped being a Select`);
		assert.equal(
			field.df.options,
			Object.values(CODES).join("\n"),
			`${fieldname} lost its options`
		);
	}
	assert.equal(loaded.frm.doc[DIALER], CODES.off, "a hidden setting lost its stored value");
});

scenario("The pair is drawn in the column the hidden Select was in", () => {
	const loaded = loadForm({ [POPUP]: CODES.both });
	refresh(loaded);

	for (const fieldname of [POPUP, DIALER]) {
		const box = boxOf(loaded, fieldname);
		assert.ok(box, `${fieldname}'s Checkboxes were not placed next to it`);
		assert.ok(
			classesOf(box).includes("navatel-scope-checks"),
			`${fieldname}'s Checkboxes are not in the form's own column`
		);
		// The heading, the two standard Check controls and the help text.
		assert.equal(pair(loaded, fieldname).length, 2, `${fieldname} did not get two Checkboxes`);
		const labels = pair(loaded, fieldname).map((control) => control.df.label);
		assert.deepEqual(
			labels,
			["نمایش در CRM", "نمایش در ERPNext"],
			`${fieldname}'s Checkbox labels are not the two programs`
		);
	}
});

// -------------------------------------------------- using the form

scenario("Clicking a Checkbox stores the pair as the one code", () => {
	const loaded = loadForm({ [POPUP]: CODES.both, [DIALER]: CODES.both });
	refresh(loaded);
	const [crm, erpnext] = pair(loaded, POPUP);

	// The full cycle, driven by the inputs an operator actually clicks.
	erpnext.$input.click();
	assert.equal(loaded.frm.doc[POPUP], CODES.crm, "unticking ERPNext did not mean «فقط CRM»");

	crm.$input.click();
	assert.equal(loaded.frm.doc[POPUP], CODES.off, "unticking both did not mean «غیرفعال»");

	erpnext.$input.click();
	assert.equal(loaded.frm.doc[POPUP], CODES.erpnext, "ticking ERPNext alone did not mean «فقط ERPNext»");

	crm.$input.click();
	assert.equal(loaded.frm.doc[POPUP], CODES.both, "ticking both did not mean «در CRM و ERPNext»");
	assert.equal(loaded.frm.dirty, true, "the standard Save was never offered");
});

scenario("The two settings are independent of each other", () => {
	const loaded = loadForm({ [POPUP]: CODES.both, [DIALER]: CODES.both });
	refresh(loaded);

	pair(loaded, POPUP)[1].$input.click(); // untick ERPNext on the popup pair only
	assert.equal(loaded.frm.doc[POPUP], CODES.crm);
	assert.equal(loaded.frm.doc[DIALER], CODES.both, "the dialer setting was changed by the popup");

	pair(loaded, DIALER)[0].$input.click(); // untick CRM on the dialer pair only
	assert.equal(loaded.frm.doc[DIALER], CODES.erpnext);
	assert.equal(loaded.frm.doc[POPUP], CODES.crm, "the popup setting was changed by the dialer");

	// Turning the floating dialer off is not the record call button: that is its own
	// setting, and it is never touched here.
	assert.equal(loaded.frm.doc.dial_actions_enabled, 1, "«دکمهٔ تماس روی رکوردها» was switched off");
});

scenario("A refresh re-reads the pair instead of drawing a second one", () => {
	const loaded = loadForm({ [POPUP]: CODES.crm, [DIALER]: CODES.both });
	refresh(loaded);
	refresh(loaded);
	refresh(loaded);

	assert.equal(loaded.controls.length, 4, "a refresh drew extra Checkboxes");
	assert.equal(findAll(loaded.frm.column, "navatel-scope-checks").length, 2, "a second pair was added");
	assert.equal(loaded.frm.dirty, false, "a refresh marked the form unsaved");

	// A value that changed underneath — an API write, or another tab saving — is drawn the
	// next time the form refreshes, rather than the stale pair being kept.
	loaded.frm.doc[POPUP] = CODES.erpnext;
	refresh(loaded);
	const [crm, erpnext] = pair(loaded, POPUP);
	assert.equal(crm.checked(), false, "the previous value was kept after the setting changed");
	assert.equal(erpnext.checked(), true, "the new value was not drawn");
});

scenario("No Checkbox is ever a second copy of the setting", () => {
	const loaded = loadForm({ [POPUP]: CODES.crm, [DIALER]: CODES.erpnext });
	refresh(loaded);
	pair(loaded, POPUP)[0].$input.click();
	pair(loaded, DIALER)[1].$input.click();

	// The document carries the stored codes and nothing else. A control writing its own
	// field into the document would show up here as a second source of truth.
	for (const control of loaded.controls) {
		assert.notEqual(control.doc, loaded.frm.doc, "a scope control was given the form's own document");
		assert.equal(
			Object.prototype.hasOwnProperty.call(loaded.frm.doc, control.df.fieldname),
			false,
			`the document gained the scope copy ${control.df.fieldname}`
		);
	}
	assert.deepEqual(
		Object.keys(loaded.frm.doc).sort(),
		["dial_actions_enabled", DIALER, POPUP].sort(),
		"the form's document holds a key the setting does not need"
	);
});

scenario("A reader who may not write gets no clickable Checkbox", () => {
	const loaded = loadForm({ [POPUP]: CODES.crm }, { write: 0 });
	refresh(loaded);

	const [crm] = pair(loaded, POPUP);
	assert.equal(crm.df.read_only, 1, "a read-only field was offered as writable");
	crm.$input.click();
	assert.equal(loaded.frm.dirty, false, "a read-only form was marked unsaved");
	assert.equal(loaded.frm.doc[POPUP], CODES.crm, "a read-only form changed the stored value");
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
