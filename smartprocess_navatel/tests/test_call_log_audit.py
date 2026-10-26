"""Call Log classification and the internal-identity alias rules.

Hermetic and offline: no call is placed, no socket is opened, and every user, mapping and
number this module uses is created by the test itself inside the test transaction. Only
example numbers are used — the same ``9891200000xx`` family the other suites use.

What these tests protect, in one line each:

* the same number written ``+98…`` / ``98…`` / ``09…`` / ``0098…`` is one identity, on
  both sides of a comparison — a stored mapping and a reported call leg;
* a real outside call to one of our own numbers is never mistaken for an internal leg,
  even though that number is also an employee's own identity;
* an internal leg is never mistaken for a customer call;
* the historical audit only reads, and reports the three groups with a reason each.
"""

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.integrations.navatel import audit, phonebook
from smartprocess_navatel.integrations.navatel.audit import (
    AMBIGUOUS,
    DEFINITE_EXTERNAL_CALL,
    DEFINITE_INTERNAL_LEG,
    classify,
    classify_call_logs,
)
from smartprocess_navatel.integrations.navatel.crm_sink import _is_internal_leg
from smartprocess_navatel.integrations.navatel.mapping import MAPPING, user_for_extension
from smartprocess_navatel.integrations.navatel.normalization import lookup_keys
from smartprocess_navatel.tests.helpers import configure_settings

USER_A = "navatel.audit.a@example.test"
USER_B = "navatel.audit.b@example.test"

# The overlap this whole guard exists for: a company number that is *also* the identity an
# employee's own mapping holds, so "it is one of our numbers" is true for a real customer
# call as well as for an internal leg.
DID_BARE = "989120000001"
DID_E164 = "+989120000001"
DID_LOCAL = "09120000001"
DID_PREFIXED = "00989120000001"

# A second employee, deliberately saved in the ``00``-prefixed shape. The normaliser never
# produces that shape, so only the alias set can bridge it.
EXT_B_PREFIXED = "00989120000002"
EXT_B_E164 = "+989120000002"
EXT_B_BARE = "989120000002"
EXT_B_LOCAL = "09120000002"

# A third shape: a mapping saved with spaces.
EXT_C_SPACED = "+98 912 000 0003"
EXT_C_E164 = "+989120000003"
EXT_C_LOCAL = "09120000003"

# Outside callers. None of them exists in any phonebook source of this tenant.
CUSTOMER_E164 = "+989120003333"
CUSTOMER_LOCAL = "09120003333"
CUSTOMER_OTHER = "989120004444"


def _make_user(email: str, first_name: str) -> str:
    """One user, created by the test. Idempotent, so a repeated run still passes."""
    if frappe.db.exists("User", email):
        return email
    return (
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": first_name,
                "send_welcome_email": 0,
                "enabled": 1,
            }
        )
        .insert(ignore_permissions=True)
        .name
    )


class _AuditCase(IntegrationTestCase):
    """A tenant whose mappings are written in the shapes a real operator types."""

    def setUp(self):
        super().setUp()
        configure_settings(enabled=1, default_country_code="98")
        _make_user(USER_A, "Navatel Audit A")
        _make_user(USER_B, "Navatel Audit B")
        phonebook.invalidate()

    def _mapping(self, user: str, extension: str, **values):
        # Tests share one transaction, so the row may already exist. Reuse it instead of
        # tripping the duplicate-owner guard, which would hide the behaviour under test.
        existing = frappe.db.get_value(MAPPING, {"user": user, "extension": extension}, "name")
        if existing:
            phonebook.invalidate()
            return existing
        doc = {"doctype": MAPPING, "user": user, "extension": extension, "enabled": 1}
        doc.update(values)
        name = frappe.get_doc(doc).insert(ignore_permissions=True).name
        phonebook.invalidate()
        return name

    def _overlap_mapping(self):
        """The company number, owned by one employee — exactly what the pilot has."""
        return self._mapping(USER_A, DID_BARE, default_outgoing=1)


class TestInternalIdentityAliases(_AuditCase):
    """One identity, however it is written, on both sides of the comparison."""

    def test_the_normaliser_never_produces_the_00_prefixed_shape(self):
        """Which is why indexing the literal text is what makes that shape matchable."""
        self.assertNotIn(DID_PREFIXED, lookup_keys(DID_E164))

    def test_a_mapping_saved_in_the_00_shape_is_recognised_in_every_other_shape(self):
        self._mapping(USER_B, EXT_B_PREFIXED)
        for shape in (EXT_B_PREFIXED, EXT_B_E164, EXT_B_BARE, EXT_B_LOCAL):
            with self.subTest(shape=shape):
                self.assertTrue(phonebook.is_internal_identity(shape))
                self.assertEqual(phonebook.user_of_identity(shape), USER_B)

    def test_a_mapping_saved_with_spaces_is_recognised_too(self):
        self._mapping(USER_B, EXT_C_SPACED)
        for shape in (EXT_C_SPACED, EXT_C_E164, EXT_C_LOCAL):
            with self.subTest(shape=shape):
                self.assertTrue(phonebook.is_internal_identity(shape))
                self.assertEqual(phonebook.user_of_identity(shape), USER_B)

    def test_the_aliases_of_a_number_never_include_a_different_number(self):
        aliases = phonebook.identity_aliases(DID_BARE)
        self.assertIn(DID_BARE, aliases)
        self.assertEqual(aliases[0], DID_E164)
        self.assertEqual(len(aliases), len(set(aliases)))
        for alias in aliases:
            with self.subTest(alias=alias):
                # Every alias normalises back to the very same identity.
                self.assertTrue(set(aliases) & set(phonebook.identity_aliases(alias)))
        for unrelated in (CUSTOMER_E164, CUSTOMER_OTHER, CUSTOMER_LOCAL):
            self.assertNotIn(unrelated, aliases)

    def test_an_extension_is_never_expanded_into_a_phone_number(self):
        self._mapping(USER_A, "993001")
        self.assertTrue(phonebook.is_internal_identity("993001"))
        self.assertFalse(phonebook.is_internal_identity("+98993001"))
        self.assertEqual(phonebook.identity_aliases("993001"), ["993001"])


class TestInternalLegGuard(_AuditCase):
    """``_is_internal_leg``: aggressive about our own legs, never about a real call."""

    def test_two_internal_identities_are_a_leg_in_every_reported_shape(self):
        self._mapping(USER_A, DID_BARE, default_outgoing=1)
        self._mapping(USER_B, EXT_B_PREFIXED, default_outgoing=1)
        for source in (DID_BARE, DID_E164, DID_LOCAL, DID_PREFIXED):
            for destination in (EXT_B_PREFIXED, EXT_B_E164, EXT_B_BARE, EXT_B_LOCAL):
                with self.subTest(source=source, destination=destination):
                    self.assertTrue(_is_internal_leg(source, destination))

    def test_one_identity_on_both_sides_is_not_a_leg(self):
        """One identity is not a leg between two accounts, and it is what the pilot sees.

        Navatel reports the same number on both sides when a ring lands on one of our own
        extensions while the caller CLI is that same number, and this tenant's company
        number is also one employee's own extension. Refusing it dropped the ring.
        """
        self._overlap_mapping()
        self.assertFalse(_is_internal_leg(DID_BARE, DID_BARE))
        self.assertFalse(_is_internal_leg(DID_E164, DID_LOCAL))

    def test_a_customer_calling_our_own_number_is_never_a_leg(self):
        """The overlap case: the destination IS one of our numbers, and the call is still
        a real outside call, so it must reach the Call Log."""
        self._overlap_mapping()
        self.assertTrue(phonebook.is_internal_identity(DID_BARE))
        self.assertFalse(_is_internal_leg(CUSTOMER_E164, DID_BARE))
        self.assertFalse(_is_internal_leg(CUSTOMER_LOCAL, DID_BARE))
        self.assertFalse(_is_internal_leg(CUSTOMER_OTHER, DID_E164))
        self.assertFalse(_is_internal_leg(CUSTOMER_OTHER, DID_PREFIXED))

    def test_one_of_our_numbers_in_the_caller_position_is_still_not_a_leg(self):
        self._overlap_mapping()
        self.assertFalse(_is_internal_leg(DID_BARE, CUSTOMER_E164))
        self.assertFalse(_is_internal_leg(DID_LOCAL, CUSTOMER_OTHER))

    def test_two_outside_numbers_are_never_a_leg(self):
        self._overlap_mapping()
        self.assertFalse(_is_internal_leg(CUSTOMER_E164, CUSTOMER_LOCAL))

    def test_a_missing_side_is_never_a_leg(self):
        self._overlap_mapping()
        self.assertFalse(_is_internal_leg("", DID_BARE))
        self.assertFalse(_is_internal_leg(DID_BARE, ""))
        self.assertFalse(_is_internal_leg(None, None))


class TestInboundRoutingUsesTheSameIdentity(_AuditCase):
    """The popup is routed by the same canonical comparison the guard uses."""

    def test_an_incoming_call_routes_to_its_owner_in_any_reported_shape(self):
        self._mapping(USER_B, EXT_B_PREFIXED, default_outgoing=1)
        for shape in (EXT_B_PREFIXED, EXT_B_E164, EXT_B_BARE, EXT_B_LOCAL):
            with self.subTest(shape=shape):
                self.assertEqual(user_for_extension(shape), USER_B)

    def test_a_sip_register_name_is_matched_canonically_as_well(self):
        self._mapping(USER_B, EXT_B_BARE, sip_enabled=1, sip_username=EXT_B_PREFIXED)
        self.assertEqual(user_for_extension(EXT_B_LOCAL), USER_B)

    def test_two_owners_of_the_same_number_written_differently_stay_ambiguous(self):
        self._mapping(USER_A, DID_BARE, default_outgoing=1)
        self._mapping(USER_B, DID_PREFIXED)
        self.assertIsNone(user_for_extension(DID_LOCAL))
        self.assertIsNone(phonebook.user_of_identity(DID_LOCAL))

    def test_a_shared_extension_is_never_routed_to_one_person(self):
        self._mapping(USER_A, "993090", shared_extension=1)
        self.assertIsNone(user_for_extension("993090"))

    def test_an_unknown_number_routes_nowhere(self):
        self._overlap_mapping()
        self.assertIsNone(user_for_extension(CUSTOMER_E164))
        self.assertIsNone(user_for_extension(""))


class TestCallLogClassification(_AuditCase):
    """The three groups, and the reason that decides each one."""

    def test_an_internal_leg_is_recognised(self):
        self._mapping(USER_A, DID_BARE, default_outgoing=1)
        self._mapping(USER_B, EXT_B_PREFIXED, default_outgoing=1)
        for source in (DID_BARE, DID_E164, DID_LOCAL):
            for destination in (EXT_B_BARE, EXT_B_E164, EXT_B_LOCAL):
                with self.subTest(source=source, destination=destination):
                    facts = classify("Incoming", source, destination)
                    self.assertEqual(facts["classification"], DEFINITE_INTERNAL_LEG)
                    self.assertEqual(facts["reason"], "both_sides_are_our_identities")

    def test_one_identity_on_both_sides_is_reported_as_ambiguous(self):
        """The report refuses to conclude, because the write path now records the call."""
        self._overlap_mapping()
        facts = classify("Incoming", DID_LOCAL, DID_E164)
        self.assertEqual(facts["classification"], AMBIGUOUS)
        self.assertEqual(facts["reason"], "one_identity_on_both_sides")
        self.assertTrue(facts["reason_fa"])

    def test_an_outside_call_to_our_own_number_is_external(self):
        self._overlap_mapping()
        for caller in (CUSTOMER_E164, CUSTOMER_LOCAL, CUSTOMER_OTHER):
            for reached in (DID_BARE, DID_E164, DID_LOCAL, DID_PREFIXED):
                with self.subTest(caller=caller, reached=reached):
                    facts = classify("Incoming", caller, reached)
                    self.assertEqual(facts["classification"], DEFINITE_EXTERNAL_CALL)
                    self.assertEqual(facts["reason"], "outside_caller_to_our_number")

    def test_our_employee_calling_out_is_external(self):
        self._overlap_mapping()
        facts = classify("Outgoing", DID_LOCAL, CUSTOMER_E164)
        self.assertEqual(facts["classification"], DEFINITE_EXTERNAL_CALL)
        self.assertEqual(facts["reason"], "our_employee_to_outside_number")

    def test_a_row_that_contradicts_itself_is_ambiguous(self):
        self._overlap_mapping()
        cases = [
            ("Incoming", DID_LOCAL, CUSTOMER_E164, "incoming_reports_our_own_number_as_caller"),
            ("Outgoing", CUSTOMER_E164, DID_LOCAL, "outgoing_reports_an_outside_number_as_caller"),
            ("Incoming", CUSTOMER_E164, CUSTOMER_LOCAL, "neither_side_is_our_identity"),
            ("Outgoing", CUSTOMER_E164, CUSTOMER_LOCAL, "neither_side_is_our_identity"),
            (None, CUSTOMER_E164, DID_LOCAL, "direction_is_missing"),
            ("", CUSTOMER_E164, DID_LOCAL, "direction_is_missing"),
            ("Incoming", "", DID_LOCAL, "a_side_is_missing"),
            ("Incoming", CUSTOMER_E164, "", "a_side_is_missing"),
            ("Sideways", CUSTOMER_E164, DID_LOCAL, "unknown_direction"),
        ]
        for direction, source, destination, reason in cases:
            with self.subTest(direction=direction, source=source, destination=destination):
                facts = classify(direction, source, destination)
                self.assertEqual(facts["classification"], AMBIGUOUS)
                self.assertEqual(facts["reason"], reason)
                self.assertTrue(facts["reason_fa"])

    def test_a_historical_row_is_never_classified_from_a_number_shape_alone(self):
        """No mapping, no internal leg — a numeric shape is not proof of anything."""
        self.assertEqual(classify("Incoming", "210", "308")["classification"], AMBIGUOUS)
        self.assertEqual(classify("Outgoing", "210", "308")["classification"], AMBIGUOUS)

    def test_the_classification_never_writes_anything(self):
        """It is a report: same rows, same counts, nothing stored."""
        self._overlap_mapping()
        before = (frappe.db.count("CRM Call Log"), frappe.db.count("Navatel Webhook Event"))
        report = classify_call_logs()
        self.assertEqual(
            (frappe.db.count("CRM Call Log"), frappe.db.count("Navatel Webhook Event")), before
        )
        self.assertEqual(report["total"], len(report["records"]))
        self.assertEqual(sum(report["counts"].values()), report["total"])
        self.assertEqual(set(report["counts"]), set(audit.CLASSIFICATIONS))
        for record in report["records"]:
            self.assertIn(record["reason"], audit.REASONS)

    def test_the_evidence_matches_the_group(self):
        """A group is a claim about the two sides, so the evidence has to match it."""
        self._overlap_mapping()
        for record in classify_call_logs()["records"]:
            with self.subTest(name=record["name"], classification=record["classification"]):
                self.assertTrue(record["provider_call_id"])
                self.assertTrue(record["source_canonical"])
                self.assertTrue(record["destination_canonical"])
                if record["classification"] == DEFINITE_INTERNAL_LEG:
                    self.assertEqual(len(record["internal_identities"]), 2)
                    self.assertIsNone(record["external_party"])
                elif record["classification"] == DEFINITE_EXTERNAL_CALL:
                    self.assertEqual(len(record["internal_identities"]), 1)
                    self.assertIsNotNone(record["external_party"])
                    # The outside side is the one that is not ours, and the report says
                    # exactly that: it never points the callback at our own number.
                    outside = "destination" if record["source_internal"] else "source"
                    self.assertEqual(
                        record["external_party"]["canonical"], record[f"{outside}_canonical"]
                    )
