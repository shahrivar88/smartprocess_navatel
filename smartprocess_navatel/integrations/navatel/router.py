"""Serve the exact webhook paths Navatel calls.

Navatel appends ``api/navatel/Voip/Call/``, ``api/navatel/Voip/Answer/`` and
``api/navatel/Voip/EndCall/`` to the configured CRM base URL. Frappe reserves every
``/api/*`` path for its own router (``/api/method/*``, ``/api/resource/*``) and
returns 404 for anything else, so these paths cannot be served by a normal
``whitelisted`` method or a ``www`` page.

This module registers a ``before_request`` hook. The hook runs inside
``frappe.app.init_request`` *before* Frappe resolves the route and before CSRF
and authentication are applied, so it can handle the request itself and
short-circuit with a JSON response by raising a ``werkzeug`` HTTPException that
carries it. The response is identical whether the caller is logged in or a guest.

No Frappe, ERPNext or CRM file is modified for this. Removing the hook from
``hooks.py`` removes the endpoints.
"""

import json

from werkzeug.exceptions import HTTPException
from werkzeug.wrappers import Response

from smartprocess_navatel.integrations.navatel.webhook import (
    MAX_BODY,
    METHOD_NOT_ALLOWED,
    STATUS_TOO_LARGE,
    handle_webhook_call,
    webhook_endpoint,
)

STATUS_METHOD_NOT_ALLOWED = 405


class _ShortCircuit(HTTPException):
    """An HTTP exception that returns a prepared response instead of an error page."""

    def __init__(self, status_code: int, payload: dict):
        super().__init__()
        self._status_code = int(status_code)
        self._payload = payload

    def get_response(self, environ=None, scope=None):
        body = json.dumps(self._payload, ensure_ascii=False)
        return Response(
            body,
            status=self._status_code,
            content_type="application/json; charset=utf-8",
        )


def before_request():
    """Intercept only the Navatel webhook paths; every other request is untouched."""
    import frappe

    request = getattr(frappe.local, "request", None)
    if request is None:
        return
    endpoint = webhook_endpoint(request.path)
    if endpoint is None:
        return

    if (request.method or "GET").upper() != "POST":
        _finish(STATUS_METHOD_NOT_ALLOWED, {"ok": False, "error": METHOD_NOT_ALLOWED})

    # Refuse an oversized body before buffering it.
    if (getattr(request, "content_length", 0) or 0) > MAX_BODY:
        _finish(
            STATUS_TOO_LARGE, {"ok": False, "error": "حجم بدنهٔ Webhook بیش از حد مجاز است"}
        )

    raw = request.get_data(cache=False) or b""
    payload, status = handle_webhook_call(raw, request.headers.get, endpoint)
    _finish(status, payload)


def _finish(status_code: int, payload: dict):
    import frappe

    # The request is aborted with an exception, so a successful write must be
    # committed here. A refused request must not leave a partial Call Log.
    if 200 <= int(status_code) < 300:
        frappe.db.commit()
    else:
        frappe.db.rollback()
    raise _ShortCircuit(status_code, payload)
