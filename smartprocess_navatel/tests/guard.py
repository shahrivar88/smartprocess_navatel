"""Central, fail-fast guard against running this app's tests on a production site.

A test run on the wrong site silently persists test data: ``configure_settings`` writes
the real ``Navatel Settings`` single, and a commit during the run -- the framework itself
commits in ``IntegrationTestCase.setUpClass`` -- makes those writes permanent. This module
is the one place that decides whether a test process may touch any data, and every test
helper calls it before writing.

Two independent conditions must hold, and the site *name* alone is never trusted:

1. the site must not be a known production site, and
2. ``allow_tests`` must be enabled in that site's configuration.
"""

import frappe

# Sites that hold real business data. A test run here is never allowed.
PRODUCTION_SITES = frozenset({"SmartProcessERP"})

# A site may declare more production sites without touching this file, for example:
#   bench --site <site> set-config navatel_production_sites '["OtherProd"]'
PRODUCTION_SITES_KEY = "navatel_production_sites"

ALLOW_TESTS_KEY = "allow_tests"


def current_site() -> str:
    """The site this process is connected to, or an empty string when unknown."""
    return (getattr(frappe.local, "site", None) or frappe.conf.get("site_name") or "").strip()


def _production_sites() -> frozenset:
    configured = frappe.conf.get(PRODUCTION_SITES_KEY) or ()
    if isinstance(configured, str):
        configured = configured.split(",")
    return PRODUCTION_SITES | frozenset(
        str(name).strip() for name in configured if str(name).strip()
    )


def is_production_site(site: str | None = None) -> bool:
    """True when ``site`` -- or the connected site -- is declared production."""
    return (site or current_site()) in _production_sites()


def is_test_allowed(site: str | None = None) -> bool:
    """True only when this process may create, change or delete test data."""
    resolved = site or current_site()
    if not resolved or is_production_site(resolved):
        return False
    return bool(frappe.conf.get(ALLOW_TESTS_KEY))


def assert_test_environment() -> None:
    """Fail fast, without writing anything, unless this is a valid test environment.

    Raises:
        RuntimeError: when the site is unknown, on a production site, or when
            ``allow_tests`` is not enabled.
    """
    site = current_site()
    if not site:
        raise RuntimeError(
            "Refusing to run smartprocess_navatel tests: the connected site could not "
            "be determined, so it cannot be proven safe."
        )
    if is_production_site(site):
        raise RuntimeError(
            f"Refusing to run smartprocess_navatel tests on production site {site}"
        )
    if not frappe.conf.get(ALLOW_TESTS_KEY):
        raise RuntimeError(
            f"Refusing to run smartprocess_navatel tests on site {site}: "
            "the site config does not enable allow_tests. Run: "
            f"bench --site {site} set-config allow_tests true"
        )
