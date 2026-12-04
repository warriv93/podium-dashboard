"""Tests for the fold check: whether folding this person's op log rebuilds podium.json."""
import contextlib
import copy
import json
import os
import time
import types
import unittest

from podium_dashboard import fold, oplog
from tests.test_cli import Cli, op_log, read_jsonl
from tests.test_oplog import LogCase

DOMAIN_TYPES = ["claimed", "released", "given", "milestone-added", "moved", "renumbered", "removed", "pr"]


def set_to(path, value):
    return {"path": path, "op": "=", "value": value}


class Check(LogCase):
    def setUp(self):
        super().setUp()
        self.on_disk = {}
        self.p = types.SimpleNamespace(oplog=self.log, me="ann", read=lambda: copy.deepcopy(self.on_disk),
                                       locked=contextlib.nullcontext)

    def save(self, type_, after, **fields):
        self.log.append("ann", type_, oplog.diff(self.on_disk, after), self.on_disk, **fields)
        self.on_disk = after

    def test_every_line_type_folds_ok(self):
        self.log.write("ann", "genesis", state={"project": {"title": "T"}, "epics": []})
        self.on_disk = {"project": {"title": "T"}, "epics": []}
        self.save("set", {**self.on_disk, "active": {"epic": "e"}})
        for n, type_ in enumerate(DOMAIN_TYPES):
            self.save(type_, {**self.on_disk, type_: n})
        self.save("batch", {**self.on_disk, "batched": True})
        self.save("pulled", {**self.on_disk, "epics": [{"id": "e", "milestones": [{"id": "M1"}]}]})
        self.log.snapshot("ann", self.on_disk)
        self.save("set", {**self.on_disk, "after": "snapshot"})

        report = fold.check(self.p)

        self.assertEqual((report.events, report.drift), (len(self.log.lines("ann")), []))
        self.assertEqual(report.events, 2 + len(DOMAIN_TYPES) + 4)

    def test_hand_edit_reports_fold_drift(self):
        self.log.write("ann", "genesis", state={"epics": [{"id": "e", "milestones": [{"id": "M1", "status": "todo"}]}]})
        self.on_disk = {"epics": [{"id": "e", "milestones": [{"id": "M1", "status": "done"}]}], "extra": 1}

        report = fold.check(self.p)

        self.assertEqual(report.drift, [["epics", {"id": "e"}, "milestones", {"id": "M1"}, "status"], ["extra"]])

    def test_no_log_folds_no_events_and_has_no_drift(self):
        self.on_disk = {"project": {"title": "T"}}

        report = fold.check(self.p)

        self.assertEqual((report.events, report.drift), (0, None))

    def test_more_than_twenty_differing_paths_list_the_first_twenty(self):
        self.log.write("ann", "genesis", state={})
        self.on_disk = {f"k{n:02}": n for n in range(25)}

        self.assertEqual(fold.check(self.p).drift, [[f"k{n:02}"] for n in range(20)])

    def test_large_log_folds_under_200ms(self):
        milestones = [{"id": f"M{m}", "status": "todo", "note": "x" * 2000,
                       "stories": [{"id": f"S{s}", "status": "todo", "deps": [], "goal": "y" * 800}
                                   for s in range(20)]}
                      for m in range(50)]
        genesis = {"project": {"title": "T"}, "epics": [{"id": "e", "milestones": milestones}]}
        self.on_disk = copy.deepcopy(genesis)
        lines = [{"v": 1, "id": "ann:1", "at": "t", "by": "ann", "type": "genesis", "state": genesis}]
        for n in range(2000):
            m, s = n % 50, n % 20
            path = ["epics", {"id": "e"}, "milestones", {"id": f"M{m}"}, "stories", {"id": f"S{s}"}, "status"]
            lines.append({"v": 1, "id": f"ann:{n + 2}", "at": "t", "by": "ann", "type": "set",
                          "ops": [set_to(path, f"s{n}")]})
            self.on_disk["epics"][0]["milestones"][m]["stories"][s]["status"] = f"s{n}"
        os.makedirs(self.log.folder)
        with open(self.log.path("ann"), "w") as f:
            f.writelines(json.dumps(line) + "\n" for line in lines)
        self.assertGreater(len(json.dumps(genesis)), 900 * 1024)

        started = time.perf_counter()
        report = fold.check(self.p)
        elapsed = (time.perf_counter() - started) * 1000

        self.assertEqual((report.events, report.drift), (2001, []))
        self.assertLess(report.ms, 200)
        self.assertLess(elapsed, 200)


class Heal(Cli):
    def test_one_snapshot_heals_all_drift(self):
        self.env["PODIUM_ME"] = "ann"
        run = self.run_at(os.path.join(self.tmp, "run"), {
            "project": {"title": "T"}, "active": {"epic": "e", "milestone": "M1"},
            "epics": [{"id": "e", "milestones": [{"id": "M1", "status": "todo", "stories": []}]}]})
        self.podium("--dir", run, "claim", "M1")
        data = self.state(run)
        data.update(a=1, b=2, c=3)
        self.run_at(run, data)
        lines_before = len(read_jsonl(os.path.join(run, "podium", "log", "ann.jsonl")))

        drifted = self.podium("--dir", run, "doctor", "--fold", code=1).stdout.splitlines()
        healed = self.podium("--dir", run, "doctor", "--fold", "--fix").stdout.splitlines()
        lines = read_jsonl(os.path.join(run, "podium", "log", "ann.jsonl"))
        after = self.podium("--dir", run, "doctor", "--fold").stdout

        self.assertEqual(drifted, ["FOLD-DRIFT a", "FOLD-DRIFT b", "FOLD-DRIFT c"])
        self.assertEqual(healed, ["FIXED fold snapshot"])
        self.assertEqual([line["type"] for line in lines[lines_before:]], ["snapshot"])
        self.assertTrue(after.startswith("FOLD OK"), after)

    def test_a_write_the_log_missed_shows_as_drift_and_heals(self):
        self.env["PODIUM_ME"] = "ann"
        run = self.run_at(os.path.join(self.tmp, "run"), {
            "project": {"title": "T"},
            "epics": [{"id": "e", "milestones": [{"id": "M1", "status": "todo", "stories": []}]}]})
        self.podium("--dir", run, "set", "milestone:M1", "phase=spec")
        data = self.state(run)
        data["epics"][0]["milestones"].append({"id": "M9", "status": "todo", "stories": []})
        self.run_at(run, data)
        self.podium("--dir", run, "set", "milestone:M9", "phase=spec")

        drifted = self.podium("--dir", run, "doctor", "--fold", code=1).stdout.splitlines()
        self.podium("--dir", run, "doctor", "--fold", "--fix")
        after = self.podium("--dir", run, "doctor", "--fold").stdout

        self.assertIn("FOLD-DRIFT epics[e].milestones[M9]", drifted)
        self.assertTrue(after.startswith("FOLD OK"), after)

    def test_a_log_it_cannot_write_is_left(self):
        p = types.SimpleNamespace(oplog=oplog.OpLog(os.path.join(self.tmp, "file")), me="ann", read=dict,
                                  locked=contextlib.nullcontext)
        with open(os.path.join(self.tmp, "file"), "w"):
            pass
        self.assertTrue(fold.heal(p).startswith("LEFT fold snapshot: LOG SKIPPED "))


if __name__ == "__main__":
    unittest.main()
