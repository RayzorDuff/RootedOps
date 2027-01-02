app_name = "rootedops_payroll"
app_title = "RootedOps Payroll"
app_publisher = "Dank Mushrooms, LLC"
app_description = "Payroll App for RootedOps"
app_email = "sales@danks.net"
app_license = "gpl-3.0"

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "rootedops_payroll",
# 		"logo": "/assets/rootedops_payroll/logo.png",
# 		"title": "RootedOps Payroll",
# 		"route": "/rootedops_payroll",
# 		"has_permission": "rootedops_payroll.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/rootedops_payroll/css/rootedops_payroll.css"
# app_include_js = "/assets/rootedops_payroll/js/rootedops_payroll.js"

# include js, css files in header of web template
# web_include_css = "/assets/rootedops_payroll/css/rootedops_payroll.css"
# web_include_js = "/assets/rootedops_payroll/js/rootedops_payroll.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "rootedops_payroll/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
doctype_js = {
    "Company": "public/js/employer_tax_setup.js",
    "RootedOps Employer Tax Setting": "public/js/employer_tax_setup.js",
    "Payroll Entry": "public/js/payroll_entry.js",
    "Plaid Settings": "public/js/plaid_separate_item.js",
}

# RootedOps prepares and submits Salary Slips before the Payroll Entry itself.
# Extend the HRMS controller so Payroll Entry submission adopts those slips
# instead of treating them as duplicates and creating a second set.
extend_doctype_class = {
    "Payroll Entry": [
        "rootedops_payroll.overrides.payroll_entry.RootedOpsPayrollEntryMixin",
    ],
    # A title that sanitizing lengthens must not lose the error it describes.
    "Error Log": [
        "rootedops_payroll.overrides.error_log.RootedOpsErrorLogMixin",
    ],
}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "rootedops_payroll/public/icons.svg"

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

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "rootedops_payroll.utils.jinja_methods",
# 	"filters": "rootedops_payroll.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "rootedops_payroll.install.before_install"
# after_install = "rootedops_payroll.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "rootedops_payroll.uninstall.before_uninstall"
# after_uninstall = "rootedops_payroll.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "rootedops_payroll.utils.before_app_install"
# after_app_install = "rootedops_payroll.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "rootedops_payroll.utils.before_app_uninstall"
# after_app_uninstall = "rootedops_payroll.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "rootedops_payroll.notifications.get_notification_config"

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

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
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

doc_events = {
    "Company": {
        "validate": (
            "rootedops_payroll.services.employer_registration."
            "protect_historical_tax_fields"
        ),
    },
    "Bank": {
        "validate": (
            "rootedops_payroll.services.plaid_erpnext_compat."
            "bind_stock_linked_bank_profile"
        ),
    },
    "Plaid Settings": {
        "on_update": (
            "rootedops_payroll.services.plaid_erpnext_compat."
            "ensure_protected_plaid_scheduler"
        ),
    },
    "Journal Entry": {
        "before_submit": (
            "rootedops_payroll.services.tax_context."
            "block_payment_in_another_tax_year"
        ),
        "on_cancel": (
            "rootedops_payroll.services.tax_compliance."
            "release_tax_payment_key_on_cancel"
        ),
    },
}

# Scheduled Tasks
# ---------------

scheduler_events = {
    "hourly_maintenance": [
        "rootedops_payroll.services.plaid_sync.automatic_synchronization",
    ],
    "cron": {
        "*/10 * * * *": ["rootedops_payroll.services.notifications.sweep_notifications"],
    },
}

# Testing
# -------

# before_tests = "rootedops_payroll.install.before_tests"

# Overriding Methods
# ------------------------------
#
override_whitelisted_methods = {
    (
        "erpnext.erpnext_integrations.doctype.plaid_settings."
        "plaid_settings.enqueue_synchronization"
    ): "rootedops_payroll.api.plaid_sync.enqueue_synchronization",
    (
        "erpnext.erpnext_integrations.doctype.plaid_settings."
        "plaid_settings.sync_transactions"
    ): "rootedops_payroll.api.plaid_sync.sync_transactions",
}
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "rootedops_payroll.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["rootedops_payroll.utils.before_request"]
# after_request = ["rootedops_payroll.utils.after_request"]

# Job Events
# ----------
before_job = [
    "rootedops_payroll.services.plaid_erpnext_compat.block_unprotected_native_plaid_job",
]
# after_job = ["rootedops_payroll.utils.after_job"]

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
# 	"rootedops_payroll.auth.validate"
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


after_install = "rootedops_payroll.install.after_migrate"
after_migrate = "rootedops_payroll.install.after_migrate"
