"""Tests for `podium doctor`: one line per problem, or OK."""
import json
import os
import contextlib
import io
import unittest
import unittest.mock

from podium_dashboard import doctor, fold, state, sync
from tests.test_cli import Cli
from tests.test_sync import SyncCase


def milestone(mid, **extra):
    return {"id": mid, "status": "todo", **extra}


def run_data(**extra):
    return {"project": {"title": "T"}, "active": {"epic": "e", "milestone": "M1"},
            "epics": [{"id": "e", "milestones": [milestone("M1"), milestone("M2")]}], **extra}


class Doctor(Cli):
    def doctor(self, data, events=(), code=0):
        run = self.run_at(os.path.join(self.tmp, "run"), data)
        with open(os.path.join(run, "podium", "events.jsonl"), "w") as f:
            f.writelines(json.dumps(e) + "\n" for e in events)
        return self.podium("doctor", cwd=run, code=code).stdout.splitlines()

    def test_a_clean_run_prints_ok(self):
        self.assertEqual(self.doctor(run_data()), ["OK"])

    def test_the_six_problems_print_one_line_each_and_exit_1(self):
        data = run_data()
        data["epics"].append({"id": "f", "milestones": [milestone("M1")]})
        data["epics"][0]["milestones"][1].update(
            deps=["M9"], waitsFor=[{"milestone": "M8"}], prs=[1],
            repos={"api": {"pr": {"number": 5, "state": "merged"}}, "web": {"pr": {"number": 6, "state": "open"}}})
        events = [{"type": "pr", "repo": "api", "number": 5, "state": "open"}]
        self.assertEqual(self.doctor(data, events, code=1), [
            "DUPLICATE M1 in e, f",
            "MISSING M2 deps M9",
            "MISSING M2 waitsFor M8",
            "PR-DRIFT M2 api #5 field=merged event=open",
            "PR-NO-EVENT M2 web #6",
            "UNKNOWN-KEY M2 prs"])

    def test_a_decision_affecting_a_free_text_area_is_no_finding(self):
        data = run_data(decisions=[{"id": "D1", "affects": ["login", "M1"]}, {"id": "D2", "affects": ["M9"]}])
        self.assertEqual(self.doctor(data, code=1), ["MISSING D2 affects M9"])

    def test_two_milestones_sharing_a_pr_number_are_no_finding(self):
        data = run_data()
        for m in data["epics"][0]["milestones"]:
            m["repos"] = {"api": {"pr": {"number": 7, "state": "open"}}}
        self.assertEqual(self.doctor(data, [{"type": "pr", "repo": "api", "number": 7, "state": "open"}]), ["OK"])

    def test_a_pr_event_naming_its_milestone_settles_only_that_milestone(self):
        data = run_data()
        first, second = data["epics"][0]["milestones"][:2]
        first["repos"] = {"api": {"pr": {"number": 7, "state": "merged"}}}
        second["repos"] = {"api": {"pr": {"number": 7, "state": "open"}}}
        events = [{"type": "pr", "milestone": first["id"], "repo": "api", "number": 7, "state": "merged"},
                  {"type": "pr", "milestone": second["id"], "repo": "api", "number": 7, "state": "open"}]
        self.assertEqual(self.doctor(data, events), ["OK"])

    def test_both_event_shapes_count_and_the_last_event_wins(self):
        data = run_data()
        data["epics"][0]["milestones"][0]["repos"] = {"api": {"pr": {"number": 3, "state": "merged"}}}
        data["epics"][0]["milestones"][1]["repos"] = {"web": {"pr": {"number": 4, "state": "draft"}}}
        events = [{"type": "pr", "repo": "api", "number": 3, "state": "open"},
                  {"type": "pr", "repo": "api", "number": 3, "state": "merged"},
                  {"type": "pr", "number": 4, "state": "draft"}]
        self.assertEqual(self.doctor(data, events), ["OK"])

    def test_an_event_naming_another_repo_does_not_match(self):
        data = run_data()
        data["epics"][0]["milestones"][0]["repos"] = {"api": {"pr": {"number": 3, "state": "open"}}}
        events = [{"type": "pr", "repo": "web", "number": 3, "state": "open"}]
        self.assertEqual(self.doctor(data, events, code=1), ["PR-NO-EVENT M1 api #3"])

    def test_active_naming_no_milestone_is_missing_at_top_level_and_per_person(self):
        data = run_data(active={"epic": "e", "milestone": "M7"},
                        people={"ann": {"active": {"milestone": "M8"}}, "bob": {"active": {"milestone": "M2"}}})
        self.assertEqual(self.doctor(data, code=1), ["MISSING active active M7", "MISSING people.ann active M8"])

    def test_a_decision_affecting_no_milestone_is_missing(self):
        data = run_data(decisions=[{"id": "D1", "affects": ["M1", "M5"]}])
        self.assertEqual(self.doctor(data, code=1), ["MISSING D1 affects M5"])


def clashing(owners=("ann", "bob")):
    return {"project": {"title": "T"}, "active": {"epic": "us1", "milestone": "M4"},
            "epics": [{"id": "us1", "milestones": [milestone("M4", owner=owners[0])]},
                      {"id": "us2", "milestones": [milestone("M4", owner=owners[1])]}]}


class DoctorFix(Cli):
    def setUp(self):
        super().setUp()
        self.env["PODIUM_ME"] = "bob"

    def fix(self, data, code=0):
        run = self.run_at(os.path.join(self.tmp, "run"), data)
        self.run = run
        return self.podium("doctor", "--fix", cwd=run, code=code).stdout.splitlines()

    def test_my_copy_of_a_duplicate_is_renumbered_and_the_run_is_clean_after(self):
        self.assertEqual(self.fix(clashing()), ["FIXED renumbered M4@us2 -> M5"])
        self.assertEqual(self.podium("doctor", cwd=self.run).stdout.splitlines(), ["OK"])
        self.assertEqual(self.state(self.run)["epics"][1]["milestones"][0]["id"], "M5")

    def test_an_active_naming_no_milestone_is_cleared(self):
        data = run_data(active={"epic": "e", "milestone": "M9"})
        self.assertEqual(self.fix(data), ["FIXED cleared active M9"])
        self.assertNotIn("milestone", self.state(self.run)["active"])

    def test_another_persons_active_naming_no_milestone_is_left_to_them(self):
        data = run_data(people={"ann": {"active": {"milestone": "M9"}}})
        self.assertEqual(self.fix(data, code=1), ["LEFT MISSING people.ann active M9: a person must decide"])
        self.assertEqual(self.state(self.run)["people"], data["people"])

    def test_a_duplicate_inside_one_epic_is_left(self):
        data = run_data()
        data["epics"][0]["milestones"].append(milestone("M1", owner="bob"))
        self.assertEqual(self.fix(data, code=1), ["LEFT DUPLICATE M1 in e, e: one epic holds it twice: fix it by hand"])

    def test_a_duplicate_with_both_or_neither_copy_mine_is_left(self):
        for owners, why in ((("bob", "bob"), "both copies are mine"), (("ann", "cy"), "neither copy is mine")):
            with self.subTest(owners=owners):
                data = clashing(owners)
                self.assertEqual(self.fix(data, code=1), [f"LEFT DUPLICATE M4 in us1, us2: {why}"])
                self.assertEqual(self.state(self.run)["epics"], data["epics"])

    def test_a_live_copy_of_mine_is_left_with_the_reason(self):
        run = self.run_at(os.path.join(self.tmp, "run"), clashing())
        os.makedirs(os.path.join(run, "repos", "M4"))
        out = self.podium("doctor", "--fix", cwd=run, code=1).stdout.splitlines()
        self.assertEqual(out, ["LEFT DUPLICATE M4 in us1, us2: M4 has a checkout at repos/M4/"])

    def test_a_missing_dependency_is_left(self):
        data = run_data()
        data["epics"][0]["milestones"][1]["deps"] = ["M9"]
        out = self.fix(data, code=1)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0].startswith("LEFT MISSING M2 deps M9: "))
        self.assertEqual(self.state(self.run)["epics"], data["epics"])

    def test_a_clean_run_prints_nothing_and_exits_0(self):
        self.assertEqual(self.fix(run_data()), [])

    def test_several_fixes_print_each_and_leave_the_exit_code_to_what_remains(self):
        data = clashing()
        data["active"] = {"epic": "us1", "milestone": "M9"}
        self.assertEqual(self.fix(data), ["FIXED renumbered M4@us2 -> M5", "FIXED cleared active M9"])
        saved = self.state(self.run)
        self.assertEqual((saved["epics"][1]["milestones"][0]["id"], "milestone" in saved["active"]), ("M5", False))

    def test_fixed_and_left_lines_come_together_and_exit_1(self):
        data = clashing()
        data["active"] = {"epic": "us1", "milestone": "M9"}
        data["epics"][0]["milestones"][0]["deps"] = ["M8"]
        out = self.fix(data, code=1)
        self.assertEqual(out[:2], ["FIXED renumbered M4@us2 -> M5", "FIXED cleared active M9"])
        self.assertEqual(out[2:], ["LEFT MISSING M4@us1 deps M8: a person must decide"])


class PrRepair(Cli):
    def repair(self, milestone_fields, events, code=0):
        data = run_data()
        data["epics"][0]["milestones"][1].update(milestone_fields)
        run = self.run_at(os.path.join(self.tmp, "run"), data)
        with open(os.path.join(run, "podium", "events.jsonl"), "w") as f:
            f.writelines(json.dumps(e) + "\n" for e in events)
        self.env["PODIUM_ME"] = "simon"
        out = self.podium("doctor", "--fix", cwd=run, code=code).stdout.splitlines()
        again = self.podium("doctor", cwd=run, code=code).stdout.splitlines()
        return out, again, self.state(run)["epics"][0]["milestones"][1]

    def test_drift_takes_the_last_event_state_unless_the_field_is_merged_or_closed(self):
        for field, event in ((("open", "open"), ("merged", "closed")), (("merged", "closed"), ("open", "draft"))):
            with self.subTest(field=field, event=event):
                out, again, m = self.repair(
                    {"pr": {"number": 4, "state": field[0]}, "repos": {"api": {"pr": {"number": 5, "state": field[1]}}}},
                    [{"type": "pr", "number": 4, "state": event[0]},
                     {"type": "pr", "repo": "api", "number": 5, "state": event[1]}])
                self.assertEqual(out, ["FIXED PR-DRIFT M2 api #5 closed", "FIXED PR-DRIFT M2 - #4 merged"])
                self.assertEqual((m["pr"]["state"], m["repos"]["api"]["pr"]["state"]), ("merged", "closed"))
                self.assertEqual(again, ["OK"])

    def test_field_without_event_gets_one(self):
        out, again, m = self.repair(
            {"pr": {"number": 4, "state": "draft"}, "repos": {"api": {"pr": {"number": 5, "state": "open"}}}}, [])
        self.assertEqual(out, ["FIXED PR-NO-EVENT M2 api #5 open", "FIXED PR-NO-EVENT M2 - #4 draft"])
        self.assertEqual((m["pr"]["state"], m["repos"]["api"]["pr"]["state"]), ("draft", "open"))
        self.assertEqual(again, ["OK"])


    def test_a_field_without_a_state_is_left(self):
        out, again, m = self.repair({"pr": {"number": 4}}, [], code=1)
        self.assertEqual(out, ["LEFT PR-NO-EVENT M2 - #4: the PR field names no state"])
        self.assertEqual(m["pr"], {"number": 4})
        self.assertEqual(again, ["PR-NO-EVENT M2 - #4"])

    def test_a_colleagues_milestone_is_left(self):
        out, again, m = self.repair({"owner": "moa", "pr": {"number": 4, "state": "open"}},
                                    [{"type": "pr", "number": 4, "state": "merged"}], code=1)
        self.assertEqual(out, ["LEFT PR-DRIFT M2 - #4 field=open event=merged: M2 is owned by moa"])
        self.assertEqual(m["pr"]["state"], "open")


class DoctorFixWhileSyncing(SyncCase):
    def test_a_fix_is_saved_and_pushed(self):
        p = self.as_("bob", self.run_in(self.clone("a"), clashing()))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            doctor.cmd_doctor(p, ["--fix"])
        self.assertRegex(out.getvalue(), r"FIXED renumbered M4@us2 -> M5\nSAVED ")
        self.assertEqual(sync.save(p), "UNCHANGED")


class DoctorFold(Cli):
    def doctor(self, *args, report=None):
        p = state.Podium(self.run_at(os.path.join(self.tmp, "run"), run_data()))
        out = io.StringIO()
        with unittest.mock.patch.object(fold, "check", return_value=report) as check, \
                unittest.mock.patch.object(fold, "heal", return_value="FIXED fold snapshot") as heal, \
                contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as exit_:
            doctor.cmd_doctor(p, list(args))
        self.check, self.heal = check, heal
        return out.getvalue().splitlines(), exit_.exception.code

    def test_a_log_folding_to_podium_json_prints_fold_ok_with_its_size_and_time(self):
        self.assertEqual(self.doctor("--fold", report=fold.FoldReport(12, 3, [])), (["FOLD OK 12 events 3 ms"], 0))

    def test_each_drifted_path_prints_one_line_and_exits_1(self):
        drift = [["updatedAt"], ["epics", {"id": "e"}, "milestones", {"id": "M1"}, "status"]]
        self.assertEqual(self.doctor("--fold", report=fold.FoldReport(2, 1, drift)),
                         (["FOLD-DRIFT updatedAt", "FOLD-DRIFT epics[e].milestones[M1].status"], 1))

    def test_a_run_without_a_log_says_so(self):
        self.assertEqual(self.doctor("--fold", report=fold.FoldReport(0, 0, None)), (["FOLD-NO-LOG"], 1))

    def test_fix_heals_every_drifted_path_with_one_snapshot(self):
        report = fold.FoldReport(2, 1, [["a"], ["b"], ["c"]])
        self.assertEqual(self.doctor("--fold", "--fix", report=report), (["FIXED fold snapshot"], 0))
        self.heal.assert_called_once()

    def test_fix_leaves_a_missing_log_to_the_next_save(self):
        lines, code = self.doctor("--fold", "--fix", report=fold.FoldReport(0, 0, None))
        self.assertEqual((len(lines), code), (1, 1))
        self.assertTrue(lines[0].startswith("LEFT FOLD-NO-LOG: "))
        self.heal.assert_not_called()

    def test_a_plain_doctor_never_folds(self):
        for args in ([], ["--fix"]):
            with self.subTest(args=args):
                self.doctor(*args)
                self.check.assert_not_called()
