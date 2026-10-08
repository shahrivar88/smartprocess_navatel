// Navatel — the «تماس مجدد» action on the Desk CRM Call Log list.
//
// Loaded through this app's ``doctype_list_js`` hook. Desk renders list rows itself and
// exposes no per-row action slot, so the action is a selection action on the list page:
// select one call, then «تماس مجدد».
//
// The number is never read here. The action sends the Call Log's own name and the server
// resolves the outside party of that call — which is why a call-back can never be aimed at
// our own extension, and why a row whose only legs are internal is refused with a reason
// instead of a guess.
(function () {
	"use strict";

	var settings = frappe.listview_settings["CRM Call Log"] || (frappe.listview_settings["CRM Call Log"] = {});
	var previousOnload = settings.onload;

	settings.onload = function (listview) {
		if (typeof previousOnload === "function") {
			previousOnload.call(this, listview);
		}
		addCallBack(listview);
	};

	function addCallBack(listview) {
		if (!listview || !listview.page) {
			return;
		}
		listview.page.add_action_item(__("تماس مجدد"), function () {
			var selected = listview.get_checked_items() || [];
			if (selected.length !== 1) {
				frappe.msgprint({
					title: __("تماس مجدد"),
					message: __("برای تماس مجدد یک ردیف را انتخاب کنید."),
				});
				return;
			}
			var action = window.NavatelCall;
			if (!action || typeof action.dial !== "function") {
				frappe.msgprint({
					title: __("تماس مجدد"),
					indicator: "red",
					message: __("ابزار تماس نواتل در این صفحه بارگذاری نشده است."),
				});
				return;
			}
			action.dial({
				reference_doctype: "CRM Call Log",
				reference_docname: selected[0].name,
			});
		});
	}
})();
