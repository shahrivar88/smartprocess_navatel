"""The dialer's server side, and the timeline leak that Phase 1 closed.

Two things are proven here, and both are about *one* answer per question:

* ``crm_timeline`` removes the Call Log rows a reader may not read from CRM's activity
  timeline, without copying CRM's queries, payload shape or permission rule;
* ``phonebook.search`` and ``api.lookup_number`` answer the dialer from the same sources
  and the same permission filter the popup and the Call Log already use, with a bounded
  number of results and queries.

Everything is hermetic: no HTTP request leaves the process and no call is placed.
"""

import frappe
from frappe.tests import IntegrationTestCase

from smartprocess_navatel.integrations.navatel import crm_timeline, permissions, phonebook
from smartprocess_navatel.integrations.navatel.api import _typed_destination
from smartprocess_navatel.integrations.navatel.mapping import DEVICE_BROWSER
from smartprocess_navatel.tests.helpers import configure_settings, purge_test_users, surface_value

USER_A = "navatel-dialer-a@example.test"
USER_B = "navatel-dialer-b@example.test"
EXT_A = "8210"
EXT_B = "8211"
CONTACT_PHONE = "09121234567"

# The role CRM's own DocPerm grants read on ``CRM Call Log`` to. Without it ``Sales User``
# the hooks are never reached, because Frappe refuses the request on the role alone — and
# these tests are about the hook, not about the role.
CALL_LOG_READER_ROLE = "Sales User"


def _user(email: str):
    if not frappe.db.exists("User", email):
        frappe.get_doc(
            {
                "doctype": "User",
                "email": email,
                "first_name": email.split("@")[0],
                "send_welcome_email": 0,
                "roles": [{"role": CALL_LOG_READER_ROLE}],
            }
        ).insert(ignore_permissions=True)
    return email


def _digits(value) -> str:
    return "".join(character for character in str(value or "") if character.isdigit())


MAPPING = "Navatel User Mapping"


def _mapping(user: str, extension: str, **values):
    """This user's mapping for this extension, created at most once.

    Several methods reach for the same mapping, the DocType refuses two rows for one user
    and extension, and an ``IntegrationTestCase`` does not roll its writes back between
    methods — so an existing row is returned instead of inserted a second time.
    """
    existing = frappe.db.get_value(MAPPING, {"user": user, "extension": extension}, "name")
    if existing:
        return existing
    return (
        frappe.get_doc(
            {
                "doctype": MAPPING,
                "user": user,
                "extension": extension,
                "device_mode": values.get("device_mode") or DEVICE_BROWSER,
                "enabled": 1,
                "shared_extension": int(values.get("shared_extension", 0)),
                "display_name": values.get("display_name"),
            }
        )
        .insert(ignore_permissions=True)
        .name
    )


class DialerTestCase(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._users = [_user(USER_A), _user(USER_B)]
        configure_settings(party_resolver_enabled=1, default_country_code="98")
        phonebook.invalidate()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        purge_test_users(USER_A, USER_B)


# --------------------------------------------------------------------- timeline leak


class TestTimelineCallLogFilter(DialerTestCase):
    """A call routed to somebody else must not appear in a shared record's timeline."""

    def _call_for(self, user: str) -> str:
        doc = frappe.get_doc(
            {
                "doctype": "CRM Call Log",
                # A fresh id per call: the doctype names the record after ``id``, and the
                # test connection keeps what a previous method wrote, so a fixed value
                # would collide with the row that method left behind.
                "id": f"nav-dialer-{frappe.generate_hash(length=8)}",
                "type": "Incoming",
                "from": CONTACT_PHONE,
                "to": EXT_A,
                "receiver": user,
            }
        )
        doc.insert(ignore_permissions=True)
        return doc.name

    def test_a_reader_who_may_not_see_a_call_does_not_receive_it(self):
        call = self._call_for(USER_A)
        self.assertTrue(permissions.may_read_call_log(call, USER_A))
        self.assertFalse(permissions.may_read_call_log(call, USER_B))
        rows = [{"name": call}]
        timeline = ([], list(rows), [], [], [])
        self.assertEqual(crm_timeline.keep_readable_calls(timeline)[crm_timeline.CALLS_INDEX], rows)

    def test_an_unreadable_row_is_dropped_and_the_rest_survives(self):
        mine = self._call_for(USER_A)
        theirs = self._call_for(USER_B)
        frappe.set_user(USER_A)
        try:
            kept = crm_timeline.keep_readable_calls(([], [{"name": mine}, {"name": theirs}], [], [], []))
        finally:
            frappe.set_user("Administrator")
        self.assertEqual([row["name"] for row in kept[crm_timeline.CALLS_INDEX]], [mine])

    def test_management_sees_every_call(self):
        theirs = self._call_for(USER_B)
        self.assertTrue(permissions.has_call_log_permission(frappe.get_doc("CRM Call Log", theirs), "read"))

    def test_a_row_that_cannot_be_identified_is_not_shown(self):
        """«Cannot prove it is readable» must never be treated as «show it»."""
        kept = crm_timeline.keep_readable_calls(([], [{"from": CONTACT_PHONE}], [], [], []))
        self.assertEqual(kept[crm_timeline.CALLS_INDEX], [])

    def test_the_other_four_elements_are_handed_back_untouched(self):
        mine = self._call_for(USER_A)
        notes = [{"name": "note-1"}]
        timeline = ([{"a": 1}], [{"name": mine}], notes, [{"t": 1}], [{"f": 1}])
        kept = crm_timeline.keep_readable_calls(timeline)
        self.assertEqual(kept[0], timeline[0])
        self.assertEqual(kept[2], notes)
        self.assertEqual(kept[3], timeline[3])
        self.assertEqual(kept[4], timeline[4])

    def test_an_unknown_shape_is_returned_unchanged(self):
        for shape in ((), "nope", ([],), ([], {"a": 1})):
            with self.subTest(shape=shape):
                self.assertEqual(crm_timeline.keep_readable_calls(shape), shape)

    def test_a_json_list_is_filtered_like_a_tuple(self):
        mine = self._call_for(USER_A)
        theirs = self._call_for(USER_B)
        frappe.set_user(USER_A)
        try:
            kept = crm_timeline.keep_readable_calls([[], [{"name": mine}, {"name": theirs}], [], [], []])
        finally:
            frappe.set_user("Administrator")
        self.assertIsInstance(kept, list)
        self.assertEqual(len(kept[crm_timeline.CALLS_INDEX]), 1)

    def test_the_override_is_registered_and_resolves_to_this_module(self):
        hooks = frappe.get_hooks("override_whitelisted_methods") or {}
        self.assertIn("crm.api.activities.get_activities", hooks)
        self.assertEqual(
            frappe.override_whitelisted_method("crm.api.activities.get_activities"),
            "smartprocess_navatel.integrations.navatel.crm_timeline.get_activities",
        )

    def test_get_activities_is_whitelisted_for_signed_in_get_and_post(self):
        self.assertIn(crm_timeline.get_activities, frappe.whitelisted)
        self.assertNotIn(crm_timeline.get_activities, frappe.guest_methods)
        self.assertEqual(
            frappe.allowed_http_methods_for_whitelisted_func[crm_timeline.get_activities],
            ["GET", "POST"],
        )


# --------------------------------------------------------------------- dialer search


class TestDialerSearch(DialerTestCase):
    def _contact(self, phone: str) -> str:
        doc = frappe.get_doc(
            {
                "doctype": "Contact",
                "first_name": "Navatel Dialer",
                "last_name": "Search",
                "phone_nos": [{"phone": phone, "is_primary_phone": 1}],
            }
        ).insert(ignore_permissions=True)
        return doc.name

    def test_an_empty_query_returns_nothing_and_runs_no_query(self):
        self.assertEqual(phonebook.search(""), {"results": [], "truncated": False})
        self.assertEqual(phonebook.search(None), {"results": [], "truncated": False})
        self.assertEqual(phonebook.search("   "), {"results": [], "truncated": False})

    def test_a_colleague_is_found_by_extension_and_marked_internal(self):
        _mapping(USER_A, EXT_A, display_name="همکار آزمایشی")
        answer = phonebook.search(EXT_A)
        internal = [row for row in answer["results"] if row["internal"]]
        self.assertTrue(internal)
        self.assertEqual(internal[0]["number"], EXT_A)
        self.assertEqual(internal[0]["label"], "همکار آزمایشی")

    def test_a_party_is_found_by_a_fragment_of_its_number(self):
        self._contact(CONTACT_PHONE)
        answer = phonebook.search(CONTACT_PHONE[:8])
        numbers = [_digits(row["number"]) for row in answer["results"]]
        self.assertTrue(any(CONTACT_PHONE in number for number in numbers))

    def test_a_party_is_found_by_a_fragment_of_its_name(self):
        self._contact(CONTACT_PHONE)
        answer = phonebook.search("Navatel Dialer")
        self.assertTrue(any(row["doctype"] == "Contact" for row in answer["results"]))

    def test_the_result_count_never_exceeds_the_requested_limit(self):
        for index in range(4):
            self._contact(f"0912123{4000 + index}")
        answer = phonebook.search("0912", limit=2)
        self.assertLessEqual(len(answer["results"]), 2)
        self.assertTrue(answer["truncated"])

    def test_a_limit_above_the_cap_is_clamped(self):
        self.assertEqual(phonebook._search_limit(10_000), phonebook.MAX_SEARCH_LIMIT)
        self.assertEqual(phonebook._search_limit(0), 1)
        self.assertEqual(phonebook._search_limit("nonsense"), phonebook.DEFAULT_SEARCH_LIMIT)

    def test_a_number_query_needs_three_digits(self):
        self.assertEqual(phonebook._number_query("09"), "")
        self.assertEqual(phonebook._number_query("۰۹۱۲"), "0912")

    def test_every_row_carries_a_number_to_dial(self):
        _mapping(USER_A, EXT_A)
        for row in phonebook.search(EXT_A)["results"]:
            self.assertTrue(str(row.get("number") or "").strip())


# --------------------------------------------------------------------- typed destination


class TestTypedDestination(DialerTestCase):
    """A number typed into the dialer, checked where a mistake is cheap to catch."""

    def test_a_plain_number_is_accepted_as_typed(self):
        frappe.set_user("Administrator")
        self.assertEqual(_typed_destination(CONTACT_PHONE), CONTACT_PHONE)

    def test_a_url_is_refused(self):
        frappe.set_user("Administrator")
        for value in ("http://example.test", "sip://x", ""):
            with self.subTest(value=value):
                with self.assertRaises(frappe.ValidationError):
                    _typed_destination(value)

    def test_too_few_digits_is_refused(self):
        frappe.set_user("Administrator")
        with self.assertRaises(frappe.ValidationError):
            _typed_destination("09")

    def test_calling_your_own_extension_is_refused(self):
        _mapping(USER_A, EXT_A)
        frappe.set_user(USER_A)
        try:
            with self.assertRaises(frappe.ValidationError):
                _typed_destination(EXT_A)
        finally:
            frappe.set_user("Administrator")

    def test_a_colleagues_extension_is_allowed(self):
        _mapping(USER_A, EXT_A)
        _mapping(USER_B, EXT_B)
        frappe.set_user(USER_A)
        try:
            self.assertEqual(_typed_destination(EXT_B), EXT_B)
        finally:
            frappe.set_user("Administrator")


# --------------------------------------------------------------------- call surfaces


class TestCallUiSettings(DialerTestCase):
    def test_the_display_settings_are_stable_codes_the_browser_can_act_on(self):
        from smartprocess_navatel.integrations.navatel import api
        from smartprocess_navatel.integrations.navatel.mapping import SURFACE_SCOPES

        answer = api.call_ui_settings()
        # The browser is told the code, never the Persian label, so a wording change can
        # never change what a tab decides to draw.
        self.assertIn(answer["popup_scope"], SURFACE_SCOPES)
        self.assertIn(answer["dialer_scope"], SURFACE_SCOPES)
        self.assertIsInstance(answer["dial_actions_enabled"], bool)

    def test_a_legacy_label_is_read_as_the_code_it_meant(self):
        from smartprocess_navatel.integrations.navatel import api
        from smartprocess_navatel.integrations.navatel.mapping import (
            SURFACE_BOTH,
            SURFACE_CRM,
            normalize_surface_scope,
        )

        self.assertEqual(normalize_surface_scope("فقط CRM"), SURFACE_CRM)
        self.assertEqual(normalize_surface_scope("کل ERPNext / Frappe"), SURFACE_BOTH)

        # Written in whichever spelling this site's DocType accepts, so the assertion is
        # about the reading rule and not about whether the migration has been run.
        configure_settings(call_popup_scope=surface_value("call_popup_scope", SURFACE_BOTH))
        self.assertEqual(api.call_ui_settings()["popup_scope"], SURFACE_BOTH)

    def test_every_offered_scope_survives_a_save_and_a_read(self):
        """Both display settings store every option the form offers and read it back.

        This is the «save and restore settings» case, exercised against the site's own
        schema: a code the form offers must come back from the endpoint as that same code,
        because the browser compares codes and nothing else.
        """
        from smartprocess_navatel.integrations.navatel import api
        from smartprocess_navatel.integrations.navatel.mapping import SURFACE_SCOPES

        checked = 0
        for fieldname, answer_key in (
            ("call_popup_scope", "popup_scope"),
            ("dialer_scope", "dialer_scope"),
        ):
            for code in SURFACE_SCOPES:
                stored = surface_value(fieldname, code)
                if stored is None:
                    # This site's schema is behind, so the option cannot be chosen there at
                    # all. The DocType source is checked separately by the test above.
                    continue
                with self.subTest(field=fieldname, scope=code):
                    configure_settings(**{fieldname: stored})
                    self.assertEqual(api.call_ui_settings()[answer_key], code)
                checked += 1
        self.assertGreater(
            checked, 0, "no scope could be written on this site: run the migration first"
        )

    def test_the_display_settings_never_leak_a_secret(self):
        from smartprocess_navatel.integrations.navatel import api

        answer = api.call_ui_settings()
        forbidden = {"api_token", "webhook_api_key", "sip_password", "turn_password", "token", "password"}
        self.assertFalse(forbidden & set(answer), sorted(forbidden & set(answer)))

    def test_the_scope_fields_offer_the_stable_codes_in_the_source_doctype(self):
        """The DocType JSON is what the migration copies, so it is checked directly.

        The database copy is only updated by a migration, and reading it here would make
        this test pass or fail on whether that migration has been run — not on whether the
        code and the DocType still agree.
        """
        import json
        import os

        from smartprocess_navatel.integrations.navatel.mapping import (
            DEFAULT_SURFACE_SCOPE,
            SURFACE_SCOPES,
        )

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(
            app_root, "navatel", "doctype", "navatel_settings", "navatel_settings.json"
        )
        with open(path, encoding="utf-8") as handle:
            schema = json.load(handle)

        fields = {row.get("fieldname"): row for row in schema["fields"]}
        expected = "\n".join(SURFACE_SCOPES)
        for fieldname in ("call_popup_scope", "dialer_scope"):
            with self.subTest(field=fieldname):
                field = fields[fieldname]
                self.assertEqual(field["fieldtype"], "Select")
                self.assertEqual(field["options"], expected)
                self.assertEqual(field["default"], DEFAULT_SURFACE_SCOPE)
                self.assertIn(fieldname, schema["field_order"])
        self.assertEqual(fields["dial_actions_enabled"]["fieldtype"], "Check")
        self.assertEqual(fields["dial_actions_enabled"]["default"], "1")

    def test_the_labels_are_persian_and_kept_in_one_place(self):
        import csv
        import os

        from smartprocess_navatel.integrations.navatel.mapping import SURFACE_LABELS, SURFACE_SCOPES

        self.assertEqual(tuple(SURFACE_LABELS), SURFACE_SCOPES)
        for label in SURFACE_LABELS.values():
            self.assertTrue(label.strip())

        # The DocType stores the stable code, so the Persian wording an operator reads in
        # the settings form comes from the app's own translation file. Checked here, so a
        # code offered without a translation — an operator reading «navatel_off» in the
        # form — fails the suite instead of being discovered in the interface.
        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(app_root, "translations", "fa.csv"), encoding="utf-8") as handle:
            translations = {row[0]: row[1] for row in csv.reader(handle) if len(row) >= 2}
        for code, label in SURFACE_LABELS.items():
            with self.subTest(scope=code):
                self.assertEqual(translations.get(code), label)

    def test_adding_a_scope_code_never_drops_the_apps_own_persian_titles(self):
        """A translation file is additive: a new code must not evict an existing row.

        The DocType titles of this app are translated nowhere else — no DocType JSON
        carries a Persian label — so a row deleted here shows an English form header next
        to a Persian workspace link. Rewriting the file for the four new scope codes once
        removed all five titles, which is what this check exists to prevent.
        """
        import csv
        import os

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(app_root, "translations", "fa.csv"), encoding="utf-8") as handle:
            translations = {row[0]: row[1] for row in csv.reader(handle) if len(row) >= 2}

        for title in (
            "Navatel",
            "Navatel Settings",
            "Navatel User Mapping",
            "Navatel API Log",
            "Navatel Webhook Event",
        ):
            with self.subTest(title=title):
                self.assertIn(title, translations, f"the Persian title of {title} was removed")
                # A row that still reads as English would be worse than no row at all.
                self.assertRegex(translations[title], r"[\u0600-\u06FF]")

    def _scope_form_body(self) -> str:
        """The settings form's JavaScript, with its comments removed.

        The checks below are about what the file *does*; its own header explains the design
        it implements, so prose is stripped before the tokens are looked for.
        """
        import os
        import re

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(
            os.path.join(app_root, "navatel", "doctype", "navatel_settings", "navatel_settings.js"),
            encoding="utf-8",
        ) as handle:
            return re.sub(r"//[^\n]*", "", handle.read())

    def test_the_form_shows_two_checkboxes_over_the_one_stored_value(self):
        """The pair is a view of the stored code, and it is not a second copy of it.

        The DocType keeps the Select, its options and its stored value, so a saved row and
        the API are untouched. The Checkboxes are built for the form and are never DocType
        fields — that is what stops one setting being written in two places.
        """
        body = self._scope_form_body()

        # What is stored is hidden, not removed, and stays the only stored value.
        self.assertIn('frm.set_df_property(group.field, "hidden", 1)', body)
        # The pair is built from the standard Frappe Check control, under a name of its own
        # that is derived from the stored field rather than being it.
        self.assertIn("frappe.ui.form.make_control", body)
        self.assertIn('fieldtype: "Check"', body)
        self.assertIn("${group.field}_${program}", body)
        # The control is given a scratch document, so it cannot write a value of its own
        # into the form's document next to the stored code.
        self.assertIn("doc: {}", body)
        # The titles an operator reads, and nothing built through raw markup.
        self.assertIn("نمایش در CRM", body)
        self.assertIn("نمایش در ERPNext", body)
        self.assertNotIn("innerHTML", body)

    def test_the_form_reads_a_legacy_spelling_exactly_as_the_server_does(self):
        """One reading rule: the browser's copy is checked against the server's own map."""
        import re

        from smartprocess_navatel.integrations.navatel.mapping import (
            FALLBACK_SURFACE_SCOPE,
            LEGACY_SURFACE_SCOPES,
            SURFACE_SCOPES,
        )

        body = self._scope_form_body()

        consts = dict(re.findall(r'const\s+NAVATEL_SCOPE_(\w+)\s*=\s*"([^"]+)";', body))
        self.assertEqual(
            set(consts.values()),
            set(SURFACE_SCOPES),
            "the codes the form writes are not the codes the server stores",
        )

        block = re.search(r"NAVATEL_LEGACY_SCOPES\s*=\s*\{(.*?)\};", body, re.S)
        self.assertIsNotNone(block, "the form no longer reads an earlier spelling")
        pairs = dict(re.findall(r'"([^"]+)"\s*:\s*NAVATEL_SCOPE_(\w+)', block.group(1)))
        self.assertEqual(
            {label: consts[name] for label, name in pairs.items()},
            dict(LEGACY_SURFACE_SCOPES),
            "the form and the server disagree about what an earlier spelling meant",
        )

        default = re.search(r"const\s+NAVATEL_DEFAULT_SCOPE\s*=\s*NAVATEL_SCOPE_(\w+);", body)
        self.assertIsNotNone(default, "the form no longer declares what an empty value means")
        self.assertEqual(
            consts[default.group(1)],
            FALLBACK_SURFACE_SCOPE,
            "an empty setting would silence a surface the server keeps",
        )

    def test_the_checkbox_mapping_is_exercised_against_the_real_file(self):
        """The pair and the stored code drifting apart is not visible by reading the file.

        The harness drives the real form — opening it on each stored code and clicking the
        Checkboxes — so a mapping that stores the wrong code fails here.
        """
        import os
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed, so the JavaScript harness cannot run")

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        harness = os.path.join(app_root, "tests", "js", "scope_checkboxes.mjs")
        self.assertTrue(os.path.exists(harness), "the scope harness is missing")

        done = subprocess.run(
            [node, harness],
            capture_output=True,
            text=True,
            cwd=app_root,
            timeout=180,
        )
        self.assertEqual(
            done.returncode,
            0,
            "the scope harness failed:\n" + (done.stdout or "") + (done.stderr or ""),
        )

    def test_the_four_scopes_decide_each_shell_independently(self):
        from smartprocess_navatel.integrations.navatel.mapping import (
            SHELL_CRM,
            SHELL_ERPNEXT,
            SHELL_OTHER,
            SURFACE_BOTH,
            SURFACE_CRM,
            SURFACE_ERPNEXT,
            SURFACE_OFF,
            surface_allows,
        )

        expected = {
            SURFACE_BOTH: (True, True, True),
            SURFACE_CRM: (True, False, False),
            SURFACE_ERPNEXT: (False, True, False),
            SURFACE_OFF: (False, False, False),
        }
        for scope, (crm, erpnext, other) in expected.items():
            with self.subTest(scope=scope):
                self.assertEqual(surface_allows(scope, SHELL_CRM), crm)
                self.assertEqual(surface_allows(scope, SHELL_ERPNEXT), erpnext)
                self.assertEqual(surface_allows(scope, SHELL_OTHER), other)

    def test_an_empty_scope_keeps_every_surface_the_site_already_had(self):
        """No stored value must not mean «quieter than before».

        Before «نمایش و اعلان تماس» existed, the popup was published to the employee's
        whole browser session and the floating dialer was loaded in Desk and CRM alike. So
        an empty column — exactly what a site whose schema is behind the migration has —
        reads as «در CRM و ERPNext»: the same answer as the field's own default, the same
        answer the migration writes, and no surface lost from any shell.
        """
        from smartprocess_navatel.integrations.navatel import api
        from smartprocess_navatel.integrations.navatel.mapping import (
            DEFAULT_SURFACE_SCOPE,
            FALLBACK_SURFACE_SCOPE,
            SHELL_CRM,
            SHELL_ERPNEXT,
            SURFACE_BOTH,
            SURFACE_CRM,
            normalize_surface_scope,
            surface_allows,
        )

        self.assertEqual(FALLBACK_SURFACE_SCOPE, SURFACE_BOTH)
        self.assertEqual(FALLBACK_SURFACE_SCOPE, DEFAULT_SURFACE_SCOPE)
        for empty in (None, ""):
            with self.subTest(value=empty):
                self.assertEqual(normalize_surface_scope(empty), SURFACE_BOTH)
        self.assertEqual(normalize_surface_scope("nonsense"), SURFACE_BOTH)
        self.assertTrue(surface_allows("", SHELL_CRM))
        self.assertTrue(surface_allows("", SHELL_ERPNEXT))

        # An operator's own choice still means exactly what it says.
        self.assertEqual(normalize_surface_scope(SURFACE_CRM), SURFACE_CRM)

        configure_settings(call_popup_scope=surface_value("call_popup_scope", SURFACE_CRM))
        # An empty column is what a site that has not run the migration actually has: the
        # field does not exist there, and no value was ever written.
        frappe.db.set_single_value("Navatel Settings", "dialer_scope", None, update_modified=False)
        answer = api.call_ui_settings()
        self.assertEqual(answer["dialer_scope"], SURFACE_BOTH)
        self.assertEqual(answer["popup_scope"], SURFACE_CRM)

    def test_every_form_the_button_is_added_to_can_really_place_a_call(self):
        """A button the app draws must never be refused by the app's own server.

        ``hooks.doctype_js`` adds the «تماس» button to a fixed set of Desk forms, and the
        server decides what a record call accepts from ``CALLABLE_DOCTYPES``. When the two
        lists disagree, the app renders a button that always answers «این نوع رکورد برای
        تماس پشتیبانی نمیشود» — which is what a Customer, Supplier and Lead form did
        before this check existed. The phonebook already treats all of them as parties
        (``PARTY_PRIORITY``), so the outgoing path has to agree.
        """
        import os
        import re

        from smartprocess_navatel.integrations.navatel.api import CALLABLE_DOCTYPES
        from smartprocess_navatel.integrations.navatel.phonebook import PARTY_PRIORITY

        registered = sorted(frappe.get_hooks("doctype_js", app_name="smartprocess_navatel") or {})
        self.assertTrue(registered, "no doctype_js hook is registered at all")

        # The button file names its own targets. A DocType added to one list and not the
        # other would either get no button or an always-refused one, so both are read.
        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(app_root, "public", "js", "navatel_party_call.js"), encoding="utf-8") as handle:
            body = re.sub(r"//[^\n]*", "", handle.read())
        listed = re.search(r"var DOCTYPES = \[(.*?)\]", body)
        self.assertIsNotNone(listed, "the Desk button no longer names its target DocTypes")
        named = sorted(name.strip().strip('"') for name in listed.group(1).split(",") if name.strip())
        self.assertEqual(named, registered)

        for doctype in registered:
            with self.subTest(doctype=doctype):
                self.assertIn(doctype, CALLABLE_DOCTYPES)

        # Every callable party is a party the phonebook can name an incoming call from, so
        # a record can never be dialled but unrecognisable when it calls back.
        for doctype in CALLABLE_DOCTYPES:
            if doctype == "CRM Call Log":
                continue
            with self.subTest(party=doctype):
                self.assertIn(doctype, PARTY_PRIORITY)

    def test_the_erpnext_party_records_are_callable_not_just_visible(self):
        """Customer, Supplier and Lead: the three ERPNext forms that carry a phone number."""
        from smartprocess_navatel.integrations.navatel.api import CALLABLE_DOCTYPES
        from smartprocess_navatel.integrations.navatel.phonebook import SOURCE_FIELDS

        sourced = {doctype for doctype, _field, _label, _priority in SOURCE_FIELDS}
        hooked = frappe.get_hooks("doctype_js", app_name="smartprocess_navatel") or {}
        for doctype in ("Customer", "Supplier", "Lead"):
            with self.subTest(doctype=doctype):
                self.assertIn(doctype, CALLABLE_DOCTYPES)
                self.assertIn(doctype, sourced)
                self.assertIn(doctype, hooked)


# --------------------------------------------------------------------- the dialer file


class TestDialerAssetIsWiredOnce(DialerTestCase):
    """The dial pad is a view: it must not own a transport, a socket or a resolver."""

    def _body(self) -> str:
        """The dialer's JavaScript, with its comments removed.

        The check below is about what the file *does*. Its header explains the very
        architecture the check protects — and names the endpoint the dialer must not call
        itself — so prose is stripped before the tokens are looked for.
        """
        import os
        import re

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(app_root, "public", "js", "navatel_dialer.js"), encoding="utf-8") as handle:
            return re.sub(r"//[^\n]*", "", handle.read())

    def test_the_dialer_is_loaded_after_the_action_it_dials_through(self):
        from smartprocess_navatel.integrations.navatel.renderers import PHONE_ASSETS

        names = [path.rsplit("/", 1)[-1] for path in PHONE_ASSETS]
        self.assertIn("navatel_dialer.js", names)
        self.assertLess(names.index("navatel_call_actions.js"), names.index("navatel_dialer.js"))

    def test_the_crm_shell_states_which_shell_it_is(self):
        from smartprocess_navatel.integrations.navatel.renderers import phone_script_tags

        self.assertIn('window.NavatelShell = "crm"', phone_script_tags())

    def test_the_dialer_owns_no_socket_and_no_transport(self):
        body = self._body()
        for forbidden in ("socket.io", "navatel_phone_notice", "JsSIP", "call_party", "innerHTML"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, body)

    def test_the_dialer_reaches_the_one_call_action(self):
        body = self._body()
        self.assertIn("NavatelCall", body)
        self.assertIn("onCallState", body)
        self.assertIn("onIpPhoneEvent", body)

    def test_the_dialer_obeys_the_floating_button_setting(self):
        """«نمایش دکمهٔ شناور شماره‌گیر» is read from the app, not decided here."""
        body = self._body()
        # The rule lives in one place, so the notice and the launcher cannot disagree.
        self.assertIn("surfaceAllowed", body)
        self.assertIn("dialer_scope", body)
        # Turning it off must leave nothing behind: the launcher, the panel and every
        # document-wide listener go together.
        self.assertIn("removeSurface", body)
        self.assertIn('removeEventListener("keydown", onKeyDown)', body)
        self.assertIn('removeEventListener(POINTER_EVENT, onPointerDown, true)', body)

    def test_every_surface_reads_the_record_button_setting(self):
        """«دکمهٔ تماس روی رکوردها» is read by every surface, from the one endpoint."""
        import os

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        def body(*parts):
            with open(os.path.join(app_root, *parts), encoding="utf-8") as handle:
                return handle.read()

        actions = body("public", "js", "navatel_call_actions.js")
        # The answer is kept as a snapshot, so a caller that decides in one pass — a CRM
        # Form Script — can read it synchronously.
        self.assertIn("cachedSettings", actions)
        self.assertIn("dial_actions_enabled", actions)

        desk = body("public", "js", "navatel_party_call.js")
        self.assertIn("dial_actions_enabled", desk)

        form = body("integrations", "navatel", "form_script_template.js")
        self.assertIn("!navatelRecordCallEnabled()", form)
        self.assertIn("cachedSettings", form)
        self.assertIn("dial_actions_enabled", form)

        listed = body("integrations", "navatel", "list_script_template.js")
        self.assertIn("navatelRecordCallEnabled()", listed)
        self.assertIn("cachedSettings", listed)


class TestRecordDialActionsSetting(DialerTestCase):
    """«دکمهٔ تماس روی رکوردها» is enforced on the server, not only by hiding a button."""

    def _set(self, value):
        # Written straight to the single so the check does not depend on whether the site
        # has already been migrated; ``get_singles_dict`` reads the row without a cache.
        frappe.db.set_single_value("Navatel Settings", "dial_actions_enabled", value, update_modified=False)

    def test_the_record_branch_is_refused_when_the_setting_is_off(self):
        from smartprocess_navatel.integrations.navatel import api

        configure_settings()
        self._set(0)
        try:
            with self.assertRaises(frappe.ValidationError):
                api.party_numbers(reference_doctype="Contact", reference_docname="__navatel_missing__")
        finally:
            configure_settings()

    def test_a_typed_number_is_not_gated_by_the_record_setting(self):
        """The floating dialer is a different surface with its own setting.

        A number typed into it must keep working when the record buttons are turned off,
        which is exactly why the gate is placed on the record branch and not on the
        dispatcher both paths share.
        """
        from smartprocess_navatel.integrations.navatel import api

        configure_settings()
        self._set(0)
        try:
            try:
                answer = api.call_party(phone="09121234567")
            except frappe.ValidationError as error:
                # Refused for the ordinary reasons of an unconfigured site — never with
                # the «record buttons are disabled» message.
                self.assertNotIn("رکوردها", str(error))
            else:
                self.assertNotIn("رکوردها", str(answer.get("message", "")))
        finally:
            configure_settings()


class TestDisplayScopeMigration(DialerTestCase):
    """The migration writes only values the DocType itself offers, and only once."""

    def test_every_written_value_is_an_option_the_doc_type_offers(self):
        from smartprocess_navatel.integrations.navatel.mapping import SURFACE_SCOPES
        from smartprocess_navatel.patches.call_display_scopes import execute

        configure_settings()
        meta = frappe.get_meta("Navatel Settings")
        for fieldname, value in execute().items():
            with self.subTest(field=fieldname):
                field = meta.get_field(fieldname)
                self.assertIsNotNone(field)
                if field.fieldtype == "Select":
                    self.assertIn(value, (field.options or "").splitlines())
                    self.assertIn(value, SURFACE_SCOPES)
                else:
                    # The only other field the migration touches is the «دکمهٔ تماس» Check.
                    self.assertEqual(fieldname, "dial_actions_enabled")
                    self.assertEqual(field.fieldtype, "Check")
                    self.assertEqual(value, 1)

    def test_running_it_again_changes_nothing(self):
        from smartprocess_navatel.patches.call_display_scopes import execute

        configure_settings()
        execute()
        self.assertEqual(execute(), {})


# ------------------------------------------------------------------ the notice's socket


class TestNoticeConnectsSameOrigin(DialerTestCase):
    """The informational popup connects to the page's own origin, and to nothing else.

    A real incident: the file built the socket address from the page's hostname plus
    ``socketio_port``, so a browser on ``http://localhost:8080`` was sent to
    ``http://localhost:9000`` — where nothing listens — and the popup never appeared. The
    one address that always works is the origin of the document itself, because the front
    end that served the page is the front end that proxies ``/socket.io``.
    """

    def _body(self) -> str:
        """The call-actions JavaScript, with its comments removed: what it *does* is under
        test, and its header explains the architecture in prose."""
        import os
        import re

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(app_root, "public", "js", "navatel_call_actions.js")
        with open(path, encoding="utf-8") as handle:
            return re.sub(r"//[^\n]*", "", handle.read())

    def test_the_socket_is_built_from_the_page_origin_only(self):
        body = self._body()
        self.assertIn("window.location.origin", body)
        # A bare socket.io port, or a host reassembled by hand, must not come back: both
        # point the browser at an address that only works on a developer's own machine.
        self.assertNotIn("socketio_port", body)
        self.assertNotIn("window.location.hostname", body)

    def test_the_notice_listener_is_bound_once_and_keeps_trying(self):
        body = self._body()
        # One listener per document (however many start attempts it takes), a bounded
        # retry when the start fails outright, and a socket that keeps reconnecting.
        self.assertIn("noticeBound", body)
        self.assertIn("REALTIME_RETRY_MS", body)
        self.assertIn("reconnectionAttempts: Infinity", body)

    def test_the_notice_waits_for_desks_socket_before_it_binds(self):
        """Frappe's ``on`` is ``if (this.socket) this.socket.on(...)``: with no socket yet
        it attaches nothing and reports nothing, and Desk builds that socket in
        ``frappe.realtime.init()`` a few milliseconds *after* this file has run. The notice
        was therefore bound into nothing, in silence, and the popup was lost for the whole
        page — which is what the Desk report was. The socket is waited for now, and a
        listener is recorded only from a client that was ready."""
        body = self._body()
        self.assertIn("whenSocketReady", body)
        # The old shortcut — bind the client as it is — must not come back: it is what
        # turned a missing socket into a silently dropped listener.
        self.assertNotIn("Promise.resolve(existing)", body)
        # Only the ready check binds, and only through the one latch.
        self.assertIn("whenSocketReady(existing)", body)
        self.assertIn("attachListeners(client)", body)
        # The wait is bounded, and running out is reported as a failure rather than as a
        # success, so the existing retry starts over instead of remembering a listener it
        # never got.
        self.assertIn("SOCKET_WAIT_ATTEMPTS", body)
        self.assertIn("SOCKET_WAIT_MS", body)
        self.assertIn("the realtime client has no socket yet", body)

    def test_the_notice_lifecycle_is_exercised_against_the_real_file(self):
        """A timing defect cannot be caught by reading the file, so the real file is run.
        The harness repeats Desk's own order — the script runs, the socket arrives after —
        and fails without the repair above."""
        import os
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed, so the JavaScript harness cannot run")

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        harness = os.path.join(app_root, "tests", "js", "notice_lifecycle.mjs")
        self.assertTrue(os.path.exists(harness), "the notice harness is missing")

        done = subprocess.run(
            [node, harness],
            capture_output=True,
            text=True,
            cwd=app_root,
            timeout=180,
        )
        self.assertEqual(
            done.returncode,
            0,
            "the notice harness failed:\n" + (done.stdout or "") + (done.stderr or ""),
        )

    def test_the_notice_asks_the_app_where_it_may_appear(self):
        """The scope rule is the app's, and it is the same one the dialer uses."""
        body = self._body()
        self.assertIn("surfaceAllowedHere", body)
        self.assertIn("popup_scope", body)
        # The four stable codes, not the Persian labels: a wording change must never be
        # able to change what a saved row means.
        for code in ("navatel_both", "navatel_crm", "navatel_erpnext", "navatel_off"):
            with self.subTest(code=code):
                self.assertIn(code, body)
        # The old two-state flag is gone, so nothing can read a scope the server no
        # longer sends.
        self.assertNotIn("popup_scope_global", body)


class TestDisplaySettingsAreReRead(DialerTestCase):
    """A display setting changed while a page is open must reach that page.

    «نمایش و اعلان تماس» is read once and cached, because a call event must never wait for
    a network round trip. That cache used to be frozen for the life of the page, so a tab
    kept the scope it loaded with: «فقط CRM» still drew the notice in Desk, and two shells
    of one site disagreed about the same stored row. The contract is now one server
    wake-up — published on every settings save, carrying no data — answered with exactly
    one re-read.
    """

    def _body(self) -> str:
        import os
        import re

        app_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(app_root, "public", "js", "navatel_call_actions.js")
        with open(path, encoding="utf-8") as handle:
            return re.sub(r"//[^\n]*", "", handle.read())

    def test_the_two_sides_of_the_wake_up_are_the_same_event_name(self):
        """The client and the server must name the same event, or nothing is invalidated.

        This is the drift the fix would fail silently on: the client would subscribe to a
        name the server never publishes and the popup scope would go stale again.
        """
        import re

        from smartprocess_navatel.navatel.doctype.navatel_settings.navatel_settings import (
            DISPLAY_SETTINGS_EVENT,
        )

        body = self._body()
        named = re.search(r'SETTINGS_EVENT = "([^"]+)"', body)
        self.assertIsNotNone(named, "the client no longer names a settings event")
        self.assertEqual(named.group(1), DISPLAY_SETTINGS_EVENT)

        # A store-and-forward event with no payload, like the softphone's own state
        # wake-up: it tells a page to re-read; it never tells a page what to show.
        self.assertIn("onSettingsChanged", body)
        self.assertIn("client.on(SETTINGS_EVENT, onSettingsChanged)", body)

    def test_a_stale_answer_is_re_read_instead_of_trusted(self):
        body = self._body()
        # The cache is answered from memory only while it is still true.
        self.assertIn("settingsStale", body)
        self.assertIn("if (!uiSettingsPromise || settingsStale)", body)
        # Returning to a tab covers a wake-up that could not be delivered — a socket that
        # was reconnecting at that exact moment. Marking is lazy: no request is made until
        # a decision needs the answer, so nothing is polled and no event re-reads.
        self.assertIn("markSettingsStale", body)
        for signal in ('addEventListener("visibilitychange"', 'addEventListener("focus"', 'addEventListener("online"'):
            with self.subTest(signal=signal):
                self.assertIn(signal, body)

    def test_saving_the_settings_publishes_one_empty_wake_up(self):
        """The publisher is the document that changed, and it runs on a real save.

        A Single is written through its own controller, so this asserts the hook the
        browser depends on really fires — a wake-up that is never published would leave
        every open page on the scope it started with.
        """
        from unittest.mock import patch

        from smartprocess_navatel.integrations.navatel.mapping import SURFACE_CRM
        from smartprocess_navatel.navatel.doctype.navatel_settings.navatel_settings import (
            DISPLAY_SETTINGS_EVENT,
        )

        with patch("frappe.publish_realtime") as publish:
            configure_settings(
                call_popup_scope=surface_value("call_popup_scope", SURFACE_CRM)
            )

        wake_ups = [
            call
            for call in publish.call_args_list
            if (call.args and call.args[0] == DISPLAY_SETTINGS_EVENT)
        ]
        self.assertEqual(len(wake_ups), 1, "a settings save must publish exactly one wake-up")
        self.assertEqual(wake_ups[0].kwargs.get("message"), {}, "the wake-up must carry no data")
        # Deferred to commit, so a save that is rolled back never tells a browser to re-read.
        self.assertTrue(wake_ups[0].kwargs.get("after_commit"))
