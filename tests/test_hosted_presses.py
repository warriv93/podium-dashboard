"""Tests for the hosted page's planning menus: a pick writes a press record to the artifact's storage and the control shows where it stands."""
import copy
import json
import re
import shutil
import unittest
from html import unescape

from tests.test_hosted import SNAPSHOT
from tests.test_page import CLICK_TAG, OPEN_RUN, run_harness

RUN = copy.deepcopy(OPEN_RUN)
RUN["people"] = {"ann": {}, "bob": {}}
THIRD = RUN["epics"][1]["milestones"][1]
THIRD["priority"] = "should"
BUILDING = RUN["epics"][1]["milestones"][0]
SOURCE = {**SNAPSHOT, "files": {**SNAPSHOT["files"], "podium/podium.json": {"text": json.dumps(RUN)}}}

PRELUDE = CLICK_TAG + r"""
const tick = () => new Promise((r) => setImmediate(r));
const sheetOf = async (ms) => { await openSheet({ ms }); return $("sheet-head").innerHTML; };
const tagOf = (html, attr) => html.match(new RegExp(`<button[^>]*${attr}[^>]*>`))?.[0];
const press = async (ms, attr) => { await sheetOf(ms); click(tagOf($("sheet-head").innerHTML, attr)); await tick(); return sheetOf(ms); };
const pick = async (ms, opener, attr) => { await sheetOf(ms); click(tagOf($("sheet-head").innerHTML, opener)); await tick(); return press(ms, attr); };
"""


def line(output, name):
    return json.loads(unescape(next(h for h in output if h.startswith(name + " "))[len(name) + 1:]))


@unittest.skipUnless(shutil.which("node"), "needs Node to run the page's script")
class HostedPresses(unittest.TestCase):
    def page(self, probe, db=None, source=SOURCE, local_storage=None):
        files = {"progress": "{}", "localStorage": {"podium-hide-finished:api": "0", **(local_storage or {})}, "source": source,
                 "probe": f"(async () => {{ {PRELUDE} {probe} }})()"}
        if db is not None:
            files["db"] = db
        r = run_harness(files, self.addCleanup)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_a_working_db_opens_the_priority_status_and_owner_menus_in_the_panel_and_leaves_the_map_card_read_only(self):
        output = self.page('return { sheet: await sheetOf("M3"), card: $("map").innerHTML.split(\'<div class="fms \').find((c) => c.includes("third")) };', db={})
        shown = line(output, "PROBE")
        for control in ("data-prio-pick", "data-state-pick", "data-owner-menu"):
            self.assertIn(control, shown["sheet"])
        self.assertIn("Assign", shown["sheet"] + shown["card"])
        self.assertNotIn("data-prio-pick", shown["card"])
        self.assertIn('class="prio should"', shown["card"])

    def test_without_a_db_the_hosted_page_shows_no_planning_control(self):
        for db in (None, {"throws": True}):
            shown = line(self.page('return await sheetOf("M3")', db=db), "PROBE")
            self.assertNotRegex(shown, r"data-(prio-pick|state-pick|owner-menu)")

    def test_picking_must_adds_one_priority_press_shows_it_dimmed_as_saving_and_makes_no_request(self):
        output = self.page('S.prioPick = "M3"; await sheetOf("M3"); '
                           'const head = await press("M3", \'data-prio="must"\'); return { head, toast: $("toast").textContent };', db={})
        shown = line(output, "PROBE")
        [record] = line(output, "ADDED")
        self.assertEqual({k: record[k] for k in ("v", "kind", "milestone", "to")}, {"v": 1, "kind": "priority", "milestone": "M3", "to": "must"})
        self.assertRegex(record["at"], r"^\d{4}-\d\d-\d\dT")
        self.assertIn("Saving…", shown["head"])
        self.assertIn("Must", shown["head"])
        self.assertIn("saving", shown["head"])
        self.assertIn("Saving", shown["toast"])
        self.assertEqual(line(output, "FETCHED"), [])

    def test_the_status_menu_lists_ready_later_dropped_as_picks_and_the_derived_rows_as_disabled(self):
        shown = line(self.page('S.statePick = "M3"; return await sheetOf("M3")', db={}), "PROBE")
        for label in ("Ready", "Later", "Dropped"):
            self.assertRegex(shown, rf'<button role="menuitemradio"[^>]*data-state-to="[a-z]+"[^>]*><span class="badge [a-z]+">{label}')
        for label in ("Planning", "Working on", "Landed"):
            self.assertRegex(shown, rf'<button class="derived" disabled[^>]*><span class="badge [a-z]+">{label}')

    def test_picking_later_dropped_and_ready_writes_later_closed_and_open(self):
        for label, to in (("later", "later"), ("dropped", "closed"), ("ready", "open")):
            output = self.page(f'S.statePick = "M3"; await press("M3", \'data-state-to="{to}"\');', db={})
            [record] = line(output, "ADDED")
            self.assertEqual((record["kind"], record["milestone"], record["to"]), ("status", "M3", to), label)

    def test_the_owner_menu_lists_the_run_people_and_picking_bob_writes_bob(self):
        output = self.page('S.ownerMenu = "sheet:M3"; const menu = await sheetOf("M3"); await press("M3", \'data-give="M3" data-to="bob"\'); return menu;', db={})
        menu = line(output, "PROBE")
        for who in ("ann", "bob"):
            self.assertIn(f'data-to="{who}"', menu)
        [record] = line(output, "ADDED")
        self.assertEqual((record["kind"], record["milestone"], record["to"]), ("owner", "M3", "bob"))

    def test_unassigning_writes_an_empty_owner(self):
        run = copy.deepcopy(RUN)
        run["epics"][1]["milestones"][1]["owner"] = "ann"
        source = {**SOURCE, "files": {**SOURCE["files"], "podium/podium.json": {"text": json.dumps(run)}}}
        output = self.page('S.ownerMenu = "sheet:M3"; await press("M3", \'data-give="M3" data-to=""\');', db={}, source=source)
        [record] = line(output, "ADDED")
        self.assertEqual((record["kind"], record["to"]), ("owner", ""))

    def test_an_unowned_milestone_shows_an_assign_button_that_opens_the_owner_menu(self):
        shown = line(self.page('const head = await sheetOf("M3"); click(tagOf(head, \'class="claim"\')); await tick(); return $("sheet-head").innerHTML;', db={}), "PROBE")
        self.assertIn('data-to="bob"', shown)
        self.assertNotIn(">Claim<", shown)

    def test_an_applied_press_reads_saved_with_a_reload_button(self):
        db = {"docs": {"p1": {"handled": {"state": "applied", "at": "2026-12-02T11:00:00+00:00", "by": "ann"}}}}
        output = self.page('S.prioPick = "M3"; await press("M3", \'data-prio="must"\'); await pollPresses(); return await sheetOf("M3");', db=db)
        shown = line(output, "PROBE")
        self.assertIn("✓ Saved", shown)
        self.assertIn("data-reload", shown)

    def test_a_refused_press_reads_couldnt_save_toasts_why_and_shows_the_snapshots_value_again(self):
        db = {"docs": {"p1": {"handled": {"state": "refused", "why": "M3 started building", "at": "2026-12-02T11:00:00+00:00", "by": "ann"}}}}
        output = self.page('S.prioPick = "M3"; await press("M3", \'data-prio="must"\'); await pollPresses(); return { head: await sheetOf("M3"), toast: $("toast").textContent };', db=db)
        shown = line(output, "PROBE")
        self.assertIn("Couldn't save", shown["head"])
        self.assertIn("M3 started building", shown["toast"])
        self.assertIn("Should", shown["head"])
        self.assertNotIn("Saving", shown["head"])

    def test_a_stored_press_the_snapshot_already_covers_is_dropped_on_load_and_shows_no_chip(self):
        stored = json.dumps([{"id": "old", "kind": "priority", "ref": "M3", "to": "must"}])
        db = {"docs": {"old": {"handled": {"state": "applied", "at": SNAPSHOT["at"], "by": "ann"}}}}
        output = self.page('await resumePresses(); return { head: await sheetOf("M3"), pending: S.pending };', db=db, local_storage={"podium-presses:": stored})
        shown = line(output, "PROBE")
        self.assertEqual(line(output, "STORED")["podium-presses:"], "[]")
        self.assertNotRegex(shown["head"], r"Saving|Saved|Couldn't save")
        self.assertEqual(shown["pending"], {})

    def test_a_stored_press_the_snapshot_predates_stays_pending_after_load(self):
        stored = json.dumps([{"id": "new", "kind": "priority", "ref": "M3", "to": "must"}])
        db = {"docs": {"new": {"handled": {"state": "applied", "at": "2026-12-02T11:00:00+00:00", "by": "ann"}}}}
        output = self.page('await resumePresses(); return await sheetOf("M3");', db=db, local_storage={"podium-presses:": stored})
        self.assertIn("✓ Saved", line(output, "PROBE"))

    def test_the_page_polls_every_thirty_seconds_while_a_press_is_unhandled_and_stops_once_none_is(self):
        quiet = self.page('await sheetOf("M3");', db={})
        self.assertEqual(line(quiet, "INTERVALS"), [])
        db = {"docs": {"p1": {"handled": {"state": "applied", "at": "2026-12-02T11:00:00+00:00", "by": "ann"}}}}
        output = self.page('S.prioPick = "M3"; await press("M3", \'data-prio="must"\'); const during = pressTimer !== null; await pollPresses(); return [during, pressTimer !== null];', db=db)
        self.assertEqual(line(output, "PROBE"), [True, False])
        self.assertEqual(line(output, "INTERVALS"), [30000])

    def test_a_db_that_refuses_the_add_reads_couldnt_save_and_the_control_keeps_the_snapshots_value(self):
        output = self.page('S.prioPick = "M3"; await press("M3", \'data-prio="must"\'); return { head: await sheetOf("M3"), toast: $("toast").textContent };', db={"refuses": True})
        shown = line(output, "PROBE")
        self.assertIn("Couldn't save", shown["head"])
        self.assertIn("hasn't allowed edits", shown["toast"])
        self.assertIn("Should", shown["head"])
        self.assertEqual(line(output, "ADDED"), [])

    def test_a_building_milestone_keeps_its_status_off_and_its_owner_rows_disabled(self):
        head = line(self.page('S.ownerMenu = "sheet:M2"; return await sheetOf("M2")', db={}), "PROBE")
        self.assertNotIn("data-state-pick", head)
        self.assertEqual(len(re.findall(r"<button[^>]*data-give=[^>]* disabled", head)), 2)

    def test_a_dotted_epic_priority_stays_read_only_when_hosted(self):
        head = line(self.page('return (await openSheet({ epic: "e2" }), $("sheet-head").innerHTML)', db={}), "PROBE")
        self.assertNotIn("data-prio-pick", head)


if __name__ == "__main__":
    unittest.main()
