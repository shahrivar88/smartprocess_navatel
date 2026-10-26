"""Tests for smartprocess_navatel.

Importing this package fails fast unless the connected site is a valid test site: the
guard runs before any test, fixture or settings write, and it also covers a run started
with ``--skip-before-tests``.
"""

from smartprocess_navatel.tests.guard import assert_test_environment

assert_test_environment()
