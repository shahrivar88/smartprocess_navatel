// Navatel — the «تماس» button on the Desk forms that carry a party's phone number.
//
// Loaded through this app's ``doctype_js`` hook for Contact, Customer, Supplier, Lead and
// CRM Call Log, so no core form is edited and no Custom Script document is created.
//
// The button decides nothing. It hands the record to ``window.NavatelCall.dial``, which is
// published by navatel_call_actions.js (loaded for every Desk page through
// ``app_include_js``); the server then answers with the transport this user's own «روش
// استفاده از تلفن» requires — the single browser phone, or Navatel Click-to-Dial. A party
// with several numbers is asked which one first, from the server's own list, so this file
// never picks a number itself.
//
// Incoming calls are drawn by the browser phone, and by the IP-phone notice when the desk
// phone rings instead. This file draws no popup of its own.
(function () {
	"use strict";

	if (window.NavatelDeskCall) {
		// A second copy must never add a second button.
		return;
	}
	window.NavatelDeskCall = true;

	var DOCTYPES = ["Contact", "Customer", "Supplier", "Lead", "CRM Call Log"];

	function callLabel(doctype) {
		return doctype === "CRM Call Log" ? __("تماس مجدد") : __("تماس");
	}

	function dial(frm) {
		var action = window.NavatelCall;
		if (!action || typeof action.dial !== "function") {
			frappe.msgprint({
				title: __("تماس"),
				indicator: "red",
				message: __("ابزار تماس نواتل در این صفحه بارگذاری نشده است."),
			});
			return;
		}
		action.dial({
			reference_doctype: frm.doctype,
			reference_docname: frm.doc.name,
		});
	}

	function allowed() {
		var action = window.NavatelCall;
		if (!action || typeof action.settings !== "function") {
			return Promise.resolve(true);
		}
		return action.settings().then(
			function (settings) {
				return !(settings && settings.dial_actions_enabled === false);
			},
			function () {
				return true;
			}
		);
	}

	function addButton(frm) {
		// A record that is not saved yet has no name to dial from, and nothing to
		// resolve a number against.
		if (!frm.doc || !frm.doc.name || frm.is_new()) {
			return;
		}
		// «دکمهٔ تماس روی رکوردها» is a site setting. The server refuses the call on its
		// own — that is what makes the setting true for every surface — and this only stops
		// the operator from being offered an action the site has turned off.
		allowed().then(function (ok) {
			if (!ok || !frm.doc || frm.is_new()) {
				return;
			}
			frm.add_custom_button(callLabel(frm.doctype), function () {
				dial(frm);
			});
		});
	}

	DOCTYPES.forEach(function (doctype) {
		frappe.ui.form.on(doctype, {
			refresh: function (frm) {
				addButton(frm);
			},
		});
	});
})();
