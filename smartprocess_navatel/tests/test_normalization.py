from frappe.tests import UnitTestCase

from smartprocess_navatel.integrations.navatel.normalization import (
    DIAL_FORMAT_AS_ENTERED,
    DIAL_FORMAT_E164,
    DIAL_FORMAT_INTERNATIONAL_DIGITS,
    DIAL_FORMAT_NATIONAL,
    format_for_dial,
    match_candidates,
    normalize_phone,
)


class TestPhoneNormalization(UnitTestCase):
    def test_iranian_shapes(self):
        expected = "+989121234567"
        for raw in ("09121234567", "989121234567", "+989121234567", "00989121234567"):
            self.assertEqual(normalize_phone(raw, "98"), expected)

    def test_unknown_shape_is_none(self):
        self.assertIsNone(normalize_phone("12345", "98"))
        self.assertIsNone(normalize_phone("", "98"))
        self.assertIsNone(normalize_phone(None, "98"))

    def test_match_keeps_raw_number(self):
        self.assertEqual(match_candidates("09121234567", True, "98"), ["+989121234567", "09121234567"])

    def test_disabled_normalization_keeps_only_raw(self):
        self.assertEqual(match_candidates("09121234567", False, "98"), ["09121234567"])

    def test_dial_formats(self):
        for raw in ("09121234567", "+989121234567", "00989121234567"):
            self.assertEqual(format_for_dial(raw, DIAL_FORMAT_INTERNATIONAL_DIGITS), "989121234567")
            self.assertEqual(format_for_dial(raw, DIAL_FORMAT_E164), "+989121234567")
            self.assertEqual(format_for_dial(raw, DIAL_FORMAT_NATIONAL), "09121234567")
        self.assertEqual(format_for_dial(" 0912 123 4567", DIAL_FORMAT_AS_ENTERED), "0912 123 4567")
        self.assertEqual(format_for_dial("102", DIAL_FORMAT_INTERNATIONAL_DIGITS), "102")
