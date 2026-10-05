app_name = "smartprocess_navatel"
app_title = "Navatel"
app_publisher = "Smart Process"
app_description = "Navatel PBX integration for Frappe CRM"
app_email = "info@smartprocess.local"
app_license = "mit"

# Apps
# ------------------

required_apps = ["frappe", "crm"]

after_install = "smartprocess_navatel.install.after_install"
before_uninstall = "smartprocess_navatel.install.before_uninstall"

# Serves the exact Navatel webhook path POST /api/navatel/Voip/Call/ without any
# core edit. See integrations/navatel/router.py.
before_request = ["smartprocess_navatel.integrations.navatel.router.before_request"]

# Keep the CRM Form Scripts (click-to-call + incoming-call popup) in sync.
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

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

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

# before_tests = "smartprocess_navatel.install.before_tests"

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
override_doctype_class = {
	"CRM Call Log": "smartprocess_navatel.overrides.NavatelCRMCallLog",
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

