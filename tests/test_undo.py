"""Journeys through `podium undo`: in a run that folds my own log and in one that folds everyone's, each undo appends
one `reverted` line, the log still folds to podium.json, and a refusal writes nothing."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import logfold  # noqa: E402
from podium_dashboard.oplog import OpLog, stamp  # noqa: E402

STATE = {"project": {"title": "Acme"}, "people": {"ann": {}, "ana": {}},
         "epics": [{"id": "e", "milestones": [{"id": "M1", "phase": "spec", "status": "todo"},
                                              {"id": "M4", "phase": "spec", "status": "todo"}]}]}
M4_PHASE = "epics/e/milestones/M4/phase"


class Run:
    """A temp run the CLI works on as `ann`, and as `ana` where the run folds everyone's log."""
    log_synced = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.pod = os.path.join(self.tmp, "run", "podium")
        os.makedirs(os.path.join(self.pod, "log"))
        state = json.loads(json.dumps(STATE))
        if self.log_synced:
            for n, m in enumerate(state["epics"][0]["milestones"]):
                m["uid"] = f"u{n}"
            log = OpLog(os.path.join(self.pod, "log"))
            log.write_genesis({"v": 1, "id": "g1", "state": state})
            for person in ("ann", "ana"):
                with open(log.path(person), "wb") as f:
                    f.write(OpLog.encode(person, 1, "joined", stamp(log.next_hlc()), genesis="g1", ops=[]))
        self.write("podium.json", json.dumps(state, indent=2) + "\n")
        self.write("events.jsonl", "")

    def write(self, name, text):
        with open(os.path.join(self.pod, name), "w") as f:
            f.write(text)

    def podium(self, *args, me="ann", code=0):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PODIUM")}
        r = subprocess.run([sys.executable, "-m", "podium_dashboard", "--dir", os.path.dirname(self.pod), *args],
                           capture_output=True, text=True, timeout=60, cwd=self.tmp, env={**env, "PODIUM_ME": me,
                                                                                            "PYTHONPATH": ROOT})
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r

    def data(self):
        with open(os.path.join(self.pod, "podium.json")) as f:
            return json.load(f)

    def phase(self, mid="M4"):
        return next(m for m in self.data()["epics"][0]["milestones"] if m["id"] == mid).get("phase")

    def lines(self, person="ann"):
        with open(os.path.join(self.pod, "log", f"{person}.jsonl")) as f:
            return [json.loads(x) for x in f if x.strip()]

    def events(self):
        with open(os.path.join(self.pod, "events.jsonl")) as f:
            return [json.loads(x) for x in f if x.strip()]

    def files(self):
        found = {}
        for folder, _, names in os.walk(self.pod):
            for name in names:
                with open(os.path.join(folder, name), "rb") as f:
                    found[os.path.relpath(os.path.join(folder, name), self.pod)] = f.read()
        return found

    def ref(self, line):
        return f"{line['id']}@{line['hlc']}"

    def set_phase(self, value, mid="M4", me="ann"):
        self.podium("set", f"milestone:{mid}", f"phase={value}", me=me)
        return self.lines(me)[-1]

    def assert_folds(self):
        self.assertRegex(self.podium("doctor", "--fold").stdout, r"^FOLD OK ")

    def assert_refused(self, *args, lines, me="ann"):
        before = self.files()
        r = self.podium("undo", *args, me=me, code=1)
        self.assertEqual(r.stderr.splitlines(), lines)
        self.assertEqual(self.files(), before)


class Undo(Run):
    def test_undo_takes_back_my_last_write_with_one_reverted_line(self):
        line = self.set_phase("build")

        out = self.podium("undo").stdout

        self.assertEqual(out, f"REVERTED {self.ref(line)}\n")
        self.assertEqual(self.phase(), "spec")
        last = self.lines()[-1]
        self.assertEqual((last["type"], last["reverts"]), ("reverted", [{"id": line["id"], "hlc": line["hlc"]}]))
        self.assertTrue(last["ops"])
        event = self.events()[-1]
        self.assertEqual((event["type"], event["refs"]), ("reverted", [self.ref(line)]))
        self.assertNotIn("authors", event)
        self.assert_folds()

    def test_undo_two_takes_back_two_writes_in_one_line_newest_first(self):
        self.set_phase("plan")
        after_first = logfold.comparable(self.data())
        second, third = self.set_phase("build"), self.set_phase("done")

        self.podium("undo", "2")

        self.assertEqual(logfold.comparable(self.data()), after_first)
        self.assertEqual([r["id"] for r in self.lines()[-1]["reverts"]], [third["id"], second["id"]])
        self.assert_folds()

    def test_a_second_undo_takes_back_the_write_before(self):
        self.set_phase("plan")
        self.set_phase("build")
        self.podium("undo")

        self.podium("undo")

        self.assertEqual(self.phase(), "spec")
        self.assert_folds()

    def test_undoing_an_undo_redoes(self):
        self.set_phase("build")
        self.podium("undo")
        undo = self.lines()[-1]

        self.assertEqual(self.podium("undo", undo["id"]).stdout, f"REVERTED {self.ref(undo)}\n")

        self.assertEqual(self.phase(), "build")
        self.assert_folds()

    def test_a_path_changed_since_is_a_conflict_and_force_sets_it_back(self):
        mine = self.set_phase("build")
        later = self.set_phase("done", me=self.later_writer)

        self.assert_refused(mine["id"], lines=[f"CONFLICT {M4_PHASE} changed by {self.ref(later)}"])

        self.podium("undo", mine["id"], "--force")
        self.assertEqual(self.phase(), "spec")
        self.assert_folds()

    def test_the_genesis_is_not_undoable_and_nothing_left_is_nothing_to_undo(self):
        self.set_phase("build")
        self.podium("undo")
        self.assert_refused(self.genesis_ref().split("@")[0], lines=[f"NOT UNDOABLE {self.genesis_ref()} genesis"])
        self.assert_refused(lines=["NOTHING TO UNDO"])

    def test_updated_at_the_run_lacked_before_my_write_is_never_set_back(self):
        self.assertNotIn("updatedAt", self.data())
        self.set_phase("build")

        self.podium("undo")

        self.assertIn("updatedAt", self.data())
        self.assert_folds()


class LocalRun(Undo, unittest.TestCase):
    later_writer = "ann"

    def genesis_ref(self):
        return self.ref(self.lines()[0])


class LogSyncedRun(Undo, unittest.TestCase):
    log_synced = True
    later_writer = "ana"

    def genesis_ref(self):
        return "g1"

    def test_another_persons_line_is_refused_and_forced_tells_them(self):
        theirs = self.set_phase("build", mid="M1", me="ana")

        self.assert_refused(theirs["id"], lines=[f"NOT YOURS {self.ref(theirs)} by ana"])

        self.assertEqual(self.podium("undo", theirs["id"], "--force").stdout, f"REVERTED {self.ref(theirs)}\n")
        self.assertEqual(self.phase("M1"), "spec")
        self.assertEqual(self.events()[-1]["authors"], ["ana"])
        self.assertIn(f"ann undid your {self.ref(theirs)}", self.data()["people"]["ana"]["needsYou"]["reason"])
        self.assert_folds()

    def test_an_undone_claim_refolds_to_podium_json(self):
        self.podium("claim", "M4")

        self.podium("undo")

        self.assertNotIn("owner", self.data()["epics"][0]["milestones"][1])
        self.assert_folds()

    def test_an_undone_milestone_add_refolds_to_podium_json(self):
        added = self.podium("add", "e", '{"title": "Added", "status": "todo"}').stdout.strip()

        self.podium("undo")

        self.assertNotIn(added, [m["id"] for m in self.data()["epics"][0]["milestones"]])
        self.assert_folds()


if __name__ == "__main__":
    unittest.main()
