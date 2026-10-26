app_name = "smartprocess_navatel"
app_title = "Navatel"
app_publisher = "Smart Process"
app_description = "Navatel PBX integration for Frappe CRM"
# License is not selected yet. Do not publish until a LICENSE file is added.
app_license = "UNLICENSED"

# Apps
# ------------------

required_apps = ["frappe", "crm"]

after_install = "smartprocess_navatel.install.after_install"
before_uninstall = "smartprocess_navatel.install.before_uninstall"

# Serves the exact Navatel webhook path POST /api/navatel/Voip/Call/ without any
# core edit. See integrations/navatel/router.py.
before_request = ["smartprocess_navatel.integrations.navatel.router.before_request"]

# The browser phone. A Frappe user works in either the Desk or the Frappe CRM shell and
# both are single-page apps, so each shell loads one controller: it owns the single
# JsSIP user agent for that browser document and shows the call popup from there.
#
#   * Desk            -> the app_include_js hook below (desk.html renders it).
#   * Frappe CRM      -> the page_renderer hook below, because the CRM shell is a plain
#                        HTML file that app_include_js and web_include_js never reach.
#   * /navatel_softphone -> includes the same files itself; it is a view of the one
#                        controller, never a second phone.
#
# The vendor bundle comes first: the controller refuses to initialize without JsSIP.
# ``navatel_call_actions.js`` next: it publishes the one «تماس» action every call button
# in the app uses, and the informational popup for an incoming «تلفن IP» call.
# ``navatel_dialer.js`` last: the dial pad is a view on top of both, and it mounts only
# after the action it dials through exists.
app_include_js = [
	"/assets/smartprocess_navatel/js/vendor/jssip-3.13.8.min.js",
	"/assets/smartprocess_navatel/js/navatel_softphone.js",
	"/assets/smartprocess_navatel/js/navatel_call_actions.js",
	"/assets/smartprocess_navatel/js/navatel_dialer.js",
]

# The call button on the ERPNext forms that carry a party's phone number. These pages are
# Desk pages, so the button is added through ``frappe.ui.form.on`` in a file this app
# owns — no core form is edited and no Custom Script document is created.
doctype_js = {
	"Contact": "public/js/navatel_party_call.js",
	"Customer": "public/js/navatel_party_call.js",
	"Supplier": "public/js/navatel_party_call.js",
	"Lead": "public/js/navatel_party_call.js",
	"CRM Call Log": "public/js/navatel_party_call.js",
}

# The call-back action on the Desk Call Log list. Desk renders list rows itself and has
# no per-row action slot either, so the action appears for the selected row.
doctype_list_js = {
	"CRM Call Log": "public/js/navatel_call_log_list.js",
}

# See integrations/navatel/renderers.py. It applies to the CRM shell route only.
page_renderer = ["smartprocess_navatel.integrations.navatel.renderers.NavatelAppShell"]

# A browser tab holds its SIP registration for a whole session, so it has to learn when
# its own device mode stops being «کامپیوتر / WebRTC». These events are a wake-up call
# with an empty payload: the tab re-reads its own state, with its own permissions, and
# then drops the registration instead of holding the extension until it expires.
doc_events = {
	"Navatel User Mapping": {
		"on_update": "smartprocess_navatel.integrations.navatel.webrtc_softphone.notify_mapping_changed",
		"on_trash": "smartprocess_navatel.integrations.navatel.webrtc_softphone.notify_mapping_changed",
	},
	"Navatel Settings": {
		"on_update": "smartprocess_navatel.integrations.navatel.webrtc_softphone.notify_settings_changed",
	},
}

# Keep the CRM Form Scripts and List Scripts (call action + call-back) in sync.
after_migrate = [
	"smartprocess_navatel.integrations.navatel.form_scripts.sync_form_scripts",
	"smartprocess_navatel.navatel_navigation.sync_navatel_sidebars",
]

# CDR reconciliation. It is a no-op unless «تطبیق دوره‌ای CDR» is enabled.
scheduler_events = {
	"cron": {
		"*/15 * * * *": ["smartprocess_navatel.integrations.navatel.reconcile.reconcile_recent_calls"],
	},
}

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "smartprocess_navatel",
# 		"logo": "/assets/smartprocess_navatel/logo.png",
# 		"title": "Navatel",
# 		"route": "/smartprocess_navatel",
# 		"has_permission": "smartprocess_navatel.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/smartprocess_navatel/css/smartprocess_navatel.css"
# app_include_js = "/assets/smartprocess_navatel/js/smartprocess_navatel.js"

# include js, css files in header of web template
# web_include_css = "/assets/smartprocess_navatel/css/smartprocess_navatel.css"
# web_include_js = "/assets/smartprocess_navatel/js/smartprocess_navatel.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "smartprocess_navatel/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "smartprocess_navatel/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# automatically load and sync documents of this doctype from downstream apps
# importable_doctypes = [doctype_1]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "smartprocess_navatel.utils.jinja_methods",
# 	"filters": "smartprocess_navatel.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "smartprocess_navatel.install.before_install"
# after_install = "smartprocess_navatel.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "smartprocess_navatel.uninstall.before_uninstall"
# after_uninstall = "smartprocess_navatel.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "smartprocess_navatel.utils.before_app_install"
# after_app_install = "smartprocess_navatel.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "smartprocess_navatel.utils.before_app_uninstall"
# after_app_uninstall = "smartprocess_navatel.utils.after_app_uninstall"

# Build
# ------------------
# To hook into the build process

# after_build = "smartprocess_navatel.build.after_build"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "smartprocess_navatel.notifications.get_notification_config"

# Awesome Bar
# -----------
# Extra search results: list of dicts with label, description, route, index.
# route: ["List", "ToDo"], "/desk/docs/some/page", or "https://example.com"
# awesomebar_search = ["smartprocess_navatel.search.awesomebar_results"]

# Permissions
# -----------
# Permissions evaluated in scripted ways

# CRM gives every «Sales User» read access to every «CRM Call Log», so a salesperson could
# read a colleague's calls by removing the list filter or by calling the API directly.
# These two hooks are Frappe's supported place to scope that: the query condition narrows
# every list / report-view / export query, and the has_permission check refuses one
# document. A management role keeps the full view. See integrations/navatel/permissions.py.
permission_query_conditions = {
	"CRM Call Log": "smartprocess_navatel.integrations.navatel.permissions.get_call_log_permission_query_conditions",
}

has_permission = {
	"CRM Call Log": "smartprocess_navatel.integrations.navatel.permissions.has_call_log_permission",
}

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"smartprocess_navatel.tasks.all"
# 	],
# 	"daily": [
# 		"smartprocess_navatel.tasks.daily"
# 	],
# 	"hourly": [
# 		"smartprocess_navatel.tasks.hourly"
# 	],
# 	"weekly": [
# 		"smartprocess_navatel.tasks.weekly"
# 	],
# 	"monthly": [
# 		"smartprocess_navatel.tasks.monthly"
# 	],
# }

# Testing
# -------

# Refuse to run this app's tests on a production site, before any test data is created.
before_tests = "smartprocess_navatel.tests.guard.assert_test_environment"

# Extend DocType Class
# ------------------------------
#
# Specify custom mixins to extend the standard doctype controller.
# extend_doctype_class = {
# 	"Task": "smartprocess_navatel.custom.task.CustomTaskMixin"
# }

# Overriding Methods
# ------------------------------
#
# CRM Call Log keeps CRM's controller and only changes the default list columns, so the
# list shows the call direction, status, numbers, duration and time instead of two empty
# User links. Subclassing is Frappe's supported mechanism; no CRM core file is edited.
override_doctype_class = {  # nosemgrep: override-doctype-class
	"CRM Call Log": "smartprocess_navatel.overrides.NavatelCRMCallLog",
}

# CRM's activity timeline builds a Lead's / Deal's Call Log list with ``frappe.db.get_all``
# and ``frappe.qb``, which bypass ``permission_query_conditions`` and ``has_permission``.
# This override puts one filter in front of that method, using the same central permission
# policy, so a call routed to a colleague cannot leak through the timeline either. See
# integrations/navatel/crm_timeline.py. Removing this entry restores CRM's own behaviour.
override_whitelisted_methods = {
	"crm.api.activities.get_activities": "smartprocess_navatel.integrations.navatel.crm_timeline.get_activities",
}
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "smartprocess_navatel.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "smartprocess_navatel.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["smartprocess_navatel.utils.before_request"]
# after_request = ["smartprocess_navatel.utils.after_request"]

# Job Events
# ----------
# before_job = ["smartprocess_navatel.utils.before_job"]
# after_job = ["smartprocess_navatel.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"smartprocess_navatel.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

