"""The browser softphone page. It renders state only; registering is an explicit action.

Opening this page never contacts Navatel and never registers a SIP account. The page
shows whether the signed-in user may register and why not when they may not, and the
browser only asks for the credential after the user presses the register button.
"""

import frappe

from smartprocess_navatel.integrations.navatel.states import webrtc_session_vocabulary
from smartprocess_navatel.integrations.navatel.webrtc_softphone import access_state

no_cache = 1

ROUTE = "/navatel_softphone"


def get_context(context):
    if frappe.session.user == "Guest":
        _require_login()
    state = access_state(frappe.session.user)
    context.title = "تلفن مرورگری نواتل"
    context.no_cache = 1
    context.softphone = state
    context.session_states = webrtc_session_vocabulary()


def _require_login():
    frappe.local.flags.redirect_location = f"/login?redirect-to={ROUTE}"
    # A GET request is rolled back unless a commit is requested.
    frappe.local.flags.commit = True
    redirect = frappe.Redirect()
    redirect.http_status_code = 302
    raise redirect
