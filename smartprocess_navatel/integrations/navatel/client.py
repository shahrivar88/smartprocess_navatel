"""One-shot Navatel HTTP client. No retries. Secrets are never logged."""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass

MIN_TIMEOUT_SECONDS = 1
MAX_TIMEOUT_SECONDS = 120


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse a 3xx hop so a configured host cannot bounce the worker onto another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def urlopen_no_redirect(request, timeout):
    """Open ``request`` without following redirects. Tests patch this name."""
    opener = urllib.request.build_opener(_NoRedirect())
    return opener.open(request, timeout=timeout)


@dataclass
class HttpResult:
    status: int | None
    body: str
    error: str | None


class NavatelClient:
    def __init__(self, base_url: str, timeout: int, token: str | None = None, secrets: tuple = ()):
        self.base_url = (base_url or "").rstrip("/")
        self.token = token or ""
        self.timeout = clamp_timeout(timeout)
        self.secrets = tuple(value for value in (self.token, *secrets) if value)

    def request(self, method: str, path: str, body: dict | None = None, auth: bool = False) -> HttpResult:
        if not self.base_url:
            return HttpResult(None, "", "missing base url")
        url = self.base_url + "/" + path.lstrip("/")
        headers = {"Accept": "application/json", "User-Agent": "smartprocess-navatel/0.1"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth:
            if not self.token:
                return HttpResult(None, "", "missing token")
            headers["Authorization"] = self.token
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen_no_redirect(request, timeout=self.timeout) as response:
                return HttpResult(response.status, response.read().decode("utf-8", errors="replace"), None)
        except urllib.error.HTTPError as exc:
            payload = exc.read().decode("utf-8", errors="replace")
            return HttpResult(exc.code, scrub(payload, self.secrets), None)
        except Exception as exc:
            return HttpResult(None, "", scrub(f"{type(exc).__name__}: {exc}", self.secrets))


def clamp_timeout(value) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("request timeout is not a number")
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, number))


def click_to_dial_payload(from_number: str, to_number: str, admin: str) -> dict:
    return {"from": from_number, "to": to_number, "admin": admin}


def scrub(text: str, secrets) -> str:
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, "***")
    return text
