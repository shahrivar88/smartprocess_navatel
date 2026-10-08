"""Attach the browser phone to the Frappe CRM shell, without touching CRM.

The CRM application is a single-page app: every ``/crm/...`` route is rendered from one
shell document (``crm/www/crm.html``). Nothing in that document is extension-friendly —
it is a plain HTML file, not a template that extends ``templates/web.html``, so the
``web_include_js`` hook never reaches it, and its only Jinja block prints the ``boot``
dictionary as JavaScript *values*. Editing the file is a core edit; injecting markup
through the ``boot`` dictionary would mean smuggling HTML through a data channel.

Frappe has a supported hook for exactly this: ``page_renderer``. Frappe tries the
renderers an app registers before its own, and the app's renderer decides for which
paths it applies. This module registers one renderer that

* applies to the CRM shell route and nothing else, so every other page is untouched;
* reuses Frappe's own ``TemplatePage`` for the rendering itself, so the CRM shell keeps
  being produced by CRM's own controller and template;
* appends the phone's script tags to the finished document.

The last point is the only thing this module does. If CRM ever moves or renames its
shell, ``can_render`` stops matching and the phone simply is not attached — it cannot
break the CRM page. ``tests/test_webrtc_softphone.py`` fails loudly in that case, before
anything reaches a browser.
"""

import frappe
from frappe.website.page_renderers.base_renderer import BaseRenderer
from frappe.website.page_renderers.template_page import TemplatePage

# The route Frappe resolves every ``/crm/...`` request to. Bare route, no leading slash:
# these are the values Frappe's own rendering path uses.
CRM_SHELL_ROUTE = "crm"

CLOSING_BODY = "</body>"

# The controller file carries JsSIP with it, the call actions file carries the one
# «تماس» action plus the IP-phone notice, and the dialer is the dial pad. The vendor
# bundle comes first, then the phone, then the actions, then the dialer: every file finds
# the one below it already published.
PHONE_ASSETS = (
    "/assets/smartprocess_navatel/js/vendor/jssip-3.13.8.min.js",
    "/assets/smartprocess_navatel/js/navatel_softphone.js",
    "/assets/smartprocess_navatel/js/navatel_call_actions.js",
    "/assets/smartprocess_navatel/js/navatel_dialer.js",
)

# Tells the shared call files which shell they are running in. The CRM shell is a bare
# SPA with no ``frappe.ui``, so a call surface cannot tell CRM from Desk by inspecting the
# page — and «نمایش اعلان تماس در» needs to know exactly that. The shell that owns the
# document states it, instead of every reader guessing from a URL.
SHELL_MARKER = '<script type="text/javascript">window.NavatelShell = "crm";</script>'


def phone_script_tags() -> str:
    """The script tags, in load order. Also used by the app's own tests."""
    return SHELL_MARKER + "".join(
        f'<script type="text/javascript" src="{path}"></script>' for path in PHONE_ASSETS
    )


def inject_phone(html: str) -> str:
    """The shell document with the phone attached, just before ``</body>``.

    A document without a closing body tag is returned untouched: an unrecognisable
    shell is served unchanged rather than broken, and the app's own test suite fails
    loudly for the missing injection point before a browser ever sees it.
    """
    if CLOSING_BODY not in html:
        return html
    return html.replace(CLOSING_BODY, phone_script_tags() + CLOSING_BODY, 1)


class NavatelAppShell(TemplatePage):
    """The Frappe CRM shell with the Navatel browser phone attached to it."""

    def __init__(self, path, http_status_code=None):
        if (path or "").strip("/ ") != CRM_SHELL_ROUTE:
            # TemplatePage scans the www folders in its constructor. Every other page
            # would pay for that scan twice — here, and again in Frappe's own renderer
            # that ends up handling it — so nothing is scanned for a path we refuse.
            BaseRenderer.__init__(self, path, http_status_code)
            self.template_path = ""
            return
        super().__init__(path, http_status_code)

    def can_render(self) -> bool:
        # Narrow on purpose: the CRM shell route, and only when CRM's own template
        # actually resolved. Anything else falls through to Frappe's normal renderers.
        return self.path == CRM_SHELL_ROUTE and super().can_render()

    def render(self):
        response = super().render()
        response.set_data(inject_phone(response.get_data(as_text=True)))
        return response


def crm_shell_path() -> str:
    """Where the CRM shell template lives, for the test that guards the injection point."""
    return frappe.get_app_path("crm", "www", "crm.html")
