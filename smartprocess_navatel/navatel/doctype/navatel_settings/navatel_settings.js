const NAVATEL_METHODS = "smartprocess_navatel.navatel.doctype.navatel_settings.navatel_settings";

// One inline button per service, next to its own status field. The old top
// «تست‌ها» dropdown is gone: a check must be run where its result is shown.
// button fieldname -> [service key sent to the backend, status field it updates, label]
const NAVATEL_SERVICE_BUTTONS = {
	check_rest_api: ["rest_api", "api_connectivity_status", "تست اتصال API"],
	check_authentication: ["authentication", "api_auth_status", "تست احراز هویت"],
	check_cdr: ["cdr", "cdr_read_status", "تست دریافت CDR"],
	check_missed_calls: ["missed_calls", "missed_calls_status", "تست تماس‌های بی‌پاسخ"],
	check_webhook: ["webhook", "webhook_status", "بررسی Webhook"],
	check_sip: ["sip", "sip_configuration_status", "بررسی تنظیمات SIP"],
	check_webrtc: ["webrtc", "webrtc_configuration_status", "بررسی تنظیمات WebRTC"],
	check_recording: ["recording", "recording_status", "بررسی تنظیمات ضبط مکالمه"],
};

// Fields whose content is Latin/technical and must render left-to-right even in a
// right-to-left (Persian) interface: URLs, hosts, ports, API paths, phone numbers.
const NAVATEL_LTR_FIELDS = [
	"api_base_url",
	"api_token",
	"tenant",
	"admin_phone",
	"request_timeout",
	"cdr_logs_endpoint",
	"cdr_full_logs_endpoint",
	"missed_calls_endpoint",
	"click_to_dial_endpoint",
	"recording_download_endpoint",
	"crm_base_url",
	"webhook_public_url",
	"webhook_api_key",
	"sip_domain",
	"sip_server_host",
	"sip_port",
	"sip_username",
	"sip_password",
	"sip_register_expires",
	"outbound_proxy_host",
	"outbound_proxy_port",
	"recording_base_url",
	"websocket_url",
	"websocket_port",
	"webrtc_sip_uri",
	"webrtc_preferred_codec",
	"ice_stun_server",
	"turn_server",
	"turn_username",
	"turn_password",
	"inbound_did",
	"operator_from",
];

// Last inline result per status field, kept across the reload_doc that follows a test.
const navatel_results = {};

const navatel_handlers = {};

Object.entries(NAVATEL_SERVICE_BUTTONS).forEach(([button, [service, status_field, label]]) => {
	navatel_handlers[button] = (frm) => navatel_run_service(frm, service, status_field, label);
});

frappe.ui.form.on("Navatel Settings", {
	refresh(frm) {
		frm.add_custom_button("بازگردانی مقادیر پیش‌فرض", () => navatel_restore_endpoints(frm), "تنظیمات پیشرفته API");
		frm.add_custom_button("تماس واقعی Click-to-Dial…", () => navatel_real_dial(frm), "تماس واقعی");
		navatel_apply_ltr(frm);
		navatel_apply_results(frm);
		navatel_mount_scopes(frm);
	},
	...navatel_handlers,
});

function navatel_apply_ltr(frm) {
	NAVATEL_LTR_FIELDS.forEach((fieldname) => {
		const field = frm.get_field(fieldname);
		if (field && field.$input) {
			field.$input.attr("dir", "ltr").css("text-align", "left");
		}
	});
}

// Show each service's last result under its own status field, so it is obvious which
// service the message belongs to. Nothing generic is left at the top of the page.
function navatel_apply_results(frm) {
	Object.entries(navatel_results).forEach(([status_field, text]) => {
		if (frm.get_field(status_field)) {
			frm.set_df_property(status_field, "description", text);
		}
	});
}

function navatel_require_saved(frm) {
	if (!frm.is_dirty()) return true;
	frappe.msgprint({ title: "ذخیره نشده", message: "ابتدا تنظیمات را ذخیره کنید.", indicator: "orange" });
	return false;
}

function navatel_run_service(frm, service, status_field, label) {
	if (!navatel_require_saved(frm)) return;
	frappe.call({
		method: `${NAVATEL_METHODS}.run_service_test`,
		args: { service },
		freeze: true,
		freeze_message: `${label}…`,
		callback(r) {
			const result = r.message || {};
			const detail = result.detail || "";
			const state = result.status || "";
			navatel_results[status_field] = `${state} — ${detail} (${frappe.datetime.now_time()})`;
			frappe.show_alert({
				message: `${label}: ${state}`,
				indicator: result.indicator || "gray",
			});
			frm.reload_doc();
		},
	});
}

function navatel_restore_endpoints(frm) {
	if (!navatel_require_saved(frm)) return;
	frappe.confirm(
		"مسیرهای «تنظیمات پیشرفته API» به مقادیر مستندات نواتل برمی‌گردند. سایر تنظیمات تغییر نمی‌کنند. ادامه می‌دهید؟",
		() => {
			frappe.call({
				method: `${NAVATEL_METHODS}.restore_default_endpoints`,
				freeze: true,
				callback() {
					frappe.show_alert({ message: "مقادیر پیش‌فرض بازگردانی شد", indicator: "green" });
					frm.reload_doc();
				},
			});
		}
	);
}

function navatel_real_dial(frm) {
	if (!navatel_require_saved(frm)) return;
	frappe.prompt(
		[
			{
				fieldname: "destination",
				fieldtype: "Data",
				label: "شماره مقصد",
				reqd: 1,
			},
		],
		(values) => navatel_preview_dial(values.destination),
		"تماس واقعی Click-to-Dial",
		"پیش‌نمایش"
	);
}

function navatel_preview_dial(destination) {
	frappe.call({
		method: "smartprocess_navatel.integrations.navatel.api.click_to_dial",
		args: { destination, execute: 0 },
		callback(r) {
			const preview = r.message || {};
			const payload = preview.payload || {};
			const esc = frappe.utils.escape_html;
			if (!preview.active) {
				frappe.msgprint({
					title: "غیرفعال",
					message: "اتصال نواتل یا REST API غیرفعال است. تماس برقرار نمی‌شود.",
					indicator: "gray",
				});
				return;
			}
			if ((preview.missing || []).length) {
				frappe.msgprint({
					title: "تنظیمات ناقص است",
					message: `تماس برقرار نمی‌شود. فیلدهای خالی: ${esc(preview.missing_labels || "")}`,
					indicator: "orange",
				});
				return;
			}
			frappe.confirm(
				`<p><b>این یک تماس تلفنی واقعی است.</b></p>
				<p>از: ${esc(payload.from || "")}<br>به: ${esc(payload.to || "")}<br>ادمین: ${esc(payload.admin || "")}</p>
				<p>آیا برقراری تماس را تأیید می‌کنید؟</p>`,
				() => navatel_execute_dial(destination)
			);
		},
	});
}

function navatel_execute_dial(destination) {
	frappe.call({
		method: "smartprocess_navatel.integrations.navatel.api.click_to_dial",
		args: { destination, execute: 1 },
		freeze: true,
		callback(r) {
			const result = r.message || {};
			const ok = result.status >= 200 && result.status < 300;
			frappe.msgprint({
				title: "نتیجهٔ Click-to-Dial",
				message: ok
					? `درخواست تماس پذیرفته شد (HTTP ${result.status}).`
					: `درخواست تماس ناموفق بود: ${frappe.utils.escape_html(result.error || `HTTP ${result.status}`)}`,
				indicator: ok ? "green" : "red",
			});
		},
	});
}

// ---------------------------------------------------------------------------------------
// «نمایش و اعلان تماس»: two independent Checkboxes per setting, one stored value.
//
// The stored value stays the single code (``navatel_both`` … ``navatel_off``) that the
// server, the CRM Call Log and every open tab already read; the Checkbox pair is a *view*
// of it. The pair is deliberately not made of DocType fields: nothing about the setting is
// written twice, so there is never a second copy that can fall out of step with the stored
// one. Opening the form reads the stored code into the pair, and clicking either Checkbox
// writes the pair straight back as that same code through the standard Save.
// ---------------------------------------------------------------------------------------

const NAVATEL_SCOPE_BOTH = "navatel_both";
const NAVATEL_SCOPE_CRM = "navatel_crm";
const NAVATEL_SCOPE_ERPNEXT = "navatel_erpnext";
const NAVATEL_SCOPE_OFF = "navatel_off";

const NAVATEL_SCOPE_CODES = [
	NAVATEL_SCOPE_BOTH,
	NAVATEL_SCOPE_CRM,
	NAVATEL_SCOPE_ERPNEXT,
	NAVATEL_SCOPE_OFF,
];

// What an earlier version of this app stored: the Persian option text itself, which a site
// whose DocType has not been migrated still offers. Read as the code that text meant, so a
// form opened there shows the choice the row really makes. This is the browser's copy of
// ``mapping.LEGACY_SURFACE_SCOPES``. An empty or unrecognised value answers with the
// documented default, which keeps every surface: a display preference must never be able
// to take a working surface away from a shell.
const NAVATEL_LEGACY_SCOPES = {
	"فقط CRM": NAVATEL_SCOPE_CRM,
	"کل ERPNext / Frappe": NAVATEL_SCOPE_BOTH,
};
const NAVATEL_DEFAULT_SCOPE = NAVATEL_SCOPE_BOTH;

// The two settings shown as Checkboxes, and the one DocType field each one is stored in.
// The heading and the help text are written here because the Checkbox pair, not the hidden
// Select, is what an operator reads.
const NAVATEL_SCOPE_GROUPS = [
	{
		field: "call_popup_scope",
		title: "نمایش پاپ‌آپ تماس ورودی",
		description:
			"کادر اطلاعاتی تماس ورودی در کدام برنامه دیده شود. این گزینه فقط نمایش را کنترل می‌کند: دریافت Webhook، ثبت CRM Call Log، تماس WebRTC و کنترل تماس فعال همیشه کار می‌کنند.",
	},
	{
		field: "dialer_scope",
		title: "نمایش دکمهٔ شناور شماره‌گیر",
		description:
			"دکمهٔ شناور شماره‌گیر در کدام برنامه دیده شود. خاموش‌کردن آن، دکمهٔ «تماس» روی رکوردها، تماس ورودی، WebRTC و ثبت تماس را غیرفعال نمی‌کند.",
	},
];

// The stored code a value means, read exactly the way the server reads it.
function navatel_scope_code(value) {
	const text = value === undefined || value === null ? "" : String(value).trim();
	if (NAVATEL_SCOPE_CODES.indexOf(text) !== -1) {
		return text;
	}
	return NAVATEL_LEGACY_SCOPES[text] || NAVATEL_DEFAULT_SCOPE;
}

// The four combinations of one Checkbox pair, written as the one code they mean. The two
// Checkboxes are independent, so «neither» is a real choice — the old «غیرفعال».
function navatel_scope_value(crm, erpnext) {
	if (crm && erpnext) {
		return NAVATEL_SCOPE_BOTH;
	}
	if (crm) {
		return NAVATEL_SCOPE_CRM;
	}
	if (erpnext) {
		return NAVATEL_SCOPE_ERPNEXT;
	}
	return NAVATEL_SCOPE_OFF;
}

// The pair a stored code is shown as. Each Checkbox is one program, so a code is read back
// as the set of programs it names.
function navatel_scope_flags(value) {
	const code = navatel_scope_code(value);
	return {
		crm: code === NAVATEL_SCOPE_BOTH || code === NAVATEL_SCOPE_CRM,
		erpnext: code === NAVATEL_SCOPE_BOTH || code === NAVATEL_SCOPE_ERPNEXT,
	};
}

// The Checkbox pair built for each setting, so a refresh re-reads the pair it built instead
// of drawing a second one. Kept per form, because Frappe can open more than one form of a
// DocType in one page.
const navatel_scope_mounted = {};

function navatel_mount_scopes(frm) {
	NAVATEL_SCOPE_GROUPS.forEach((group) => navatel_mount_scope_group(frm, group));
}

function navatel_mount_scope_group(frm, group) {
	const field = frm.get_field(group.field);
	if (!field || !field.$wrapper) {
		return;
	}

	// The Select keeps the value and its options and stays the only thing that is stored.
	// It is hidden because the Checkbox pair takes its place as the input an operator uses.
	frm.set_df_property(group.field, "hidden", 1);

	let mounted = navatel_scope_mounted[group.field];
	if (!mounted || mounted.frm !== frm) {
		mounted = navatel_build_scope_group(frm, group, field);
		navatel_scope_mounted[group.field] = mounted;
	}
	navatel_seed_scope_group(frm, group, mounted);
}

// The pair itself, built from Frappe's own Check control so it carries the standard Desk
// markup, placed in the same column the hidden Select was in.
function navatel_build_scope_group(frm, group, field) {
	const writable = !frm.perm || !frm.perm.length || Boolean(frm.perm[0].write);

	const $box = $('<div class="navatel-scope-checks"></div>');
	field.$wrapper.after($box);

	$('<div class="clearfix"></div>')
		.append($('<label class="control-label"></label>').text(group.title))
		.appendTo($box);

	const $inputs = $('<div class="control-input-wrapper"></div>').appendTo($box);

	const mounted = {
		frm: frm,
		$box: $box,
		crm: navatel_build_scope_checkbox($inputs, group, "crm", "نمایش در CRM", writable),
		erpnext: navatel_build_scope_checkbox($inputs, group, "erpnext", "نمایش در ERPNext", writable),
	};

	$('<p class="help-box small text-extra-muted"></p>').text(group.description).appendTo($box);

	if (writable) {
		["crm", "erpnext"].forEach((program) => {
			mounted[program].$input.on("change", () => navatel_apply_scope_group(frm, group, mounted));
		});
	}
	return mounted;
}

function navatel_build_scope_checkbox($parent, group, program, label, writable) {
	return frappe.ui.form.make_control({
		parent: $parent,
		df: {
			fieldtype: "Check",
			fieldname: `${group.field}_${program}`,
			label: label,
			read_only: writable ? 0 : 1,
		},
		// A scratch document, never the form's own. The control must not write a value of its
		// own into the document: the stored setting is the Select hiding above it, and a
		// second key in the document would be a second copy of the same setting.
		doc: {},
		render_input: true,
	});
}

// A stored code becomes the two Checkboxes. Seeded with «force», so re-opening the form on a
// value the pair already showed still draws what is actually stored now.
function navatel_seed_scope_group(frm, group, mounted) {
	const flags = navatel_scope_flags(frm.doc[group.field]);
	mounted.crm.set_value(flags.crm ? 1 : 0, true);
	mounted.erpnext.set_value(flags.erpnext ? 1 : 0, true);
}

// A Checkbox was clicked: the pair, written back as the one code the rest of the app reads.
// Writing it into the document is what marks the form unsaved, so the standard Save button
// is what persists it — there is no second save path and nothing to keep in step.
function navatel_apply_scope_group(frm, group, mounted) {
	const code = navatel_scope_value(mounted.crm.get_value(), mounted.erpnext.get_value());
	if (frm.doc[group.field] !== code) {
		frm.set_value(group.field, code);
	}
}

// The mapping is exposed for the harness in ``tests/js``, which drives the same functions
// the form does rather than a second copy of the rule.
window.NavatelScopeForm = {
	code: navatel_scope_code,
	value: navatel_scope_value,
	flags: navatel_scope_flags,
	groups: NAVATEL_SCOPE_GROUPS,
};
