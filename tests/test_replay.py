"""Journeys through `podium history` and `podium replay`: the log listed with each line's paths, the state at a point
shown without a byte written, copied out as a run of its own, and restored as one `restored` line."""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import logfold  # noqa: E402
from tests.test_undo import M4_PHASE, Run  # noqa: E402

USAGE = "replay --until <ref|time> [--out <dir> | --restore [--force]]"


class Replay(Run):
    def out(self, until):
        folder = os.path.join(self.tmp, f"copy-{len(os.listdir(self.tmp))}")
        self.podium("replay", "--until", until, "--out", folder)
        with open(os.path.join(folder, "podium", "podium.json")) as f:
            return folder, json.load(f)

    def test_history_lists_the_last_lines_oldest_first_and_who_took_one_back(self):
        written = [self.set_phase(value) for value in ("plan", "build", "review", "done")]
        self.podium("undo")
        undo = self.lines()[-1]

        out = self.podium("history", "3").stdout.splitlines()

        def shown(x, paths, end=""):
            return f"{self.ref(x)} {x['at']} ann {x['type']} {paths}{end}"
        self.assertEqual(out, [shown(written[2], M4_PHASE), shown(written[3], M4_PHASE, f" reverted by {self.ref(undo)}"),
                               shown(undo, M4_PHASE)])

    def test_replay_shows_the_paths_that_differ_and_writes_nothing(self):
        point = self.set_phase("plan")
        self.podium("set", "milestone:M4", "phase=build", *(f"k{n}=1" for n in range(22)))
        before = self.files()

        out = self.podium("replay", "--until", point["id"]).stdout.splitlines()

        self.assertEqual(out[0], f"AT {self.ref(point)} {point['at']}")
        self.assertEqual(len(out), 22)
        self.assertIn(f"DIFF {M4_PHASE}", out)
        self.assertTrue(all(x.startswith("DIFF epics/e/milestones/M4/") for x in out[1:21]))
        self.assertEqual(out[-1], "23 paths differ")
        self.assertEqual(self.files(), before)

    def test_a_time_names_the_last_line_at_or_before_it(self):
        point = self.set_phase("plan")
        self.set_phase("build")

        out = self.podium("replay", "--until", point.get("hlc") or point["at"]).stdout

        self.assertEqual(out.splitlines()[0], f"AT {self.ref(point)} {point['at']}")

    def test_an_unknown_ref_or_a_time_before_the_first_line_is_no_such_point(self):
        self.set_phase("plan")
        before = self.files()
        for until in ("ann:99", "2000-01-01T00:00:00+00:00"):
            r = self.podium("replay", "--until", until, code=1)
            self.assertEqual(r.stderr, f"NO SUCH POINT {until}\n")
        self.assertEqual(self.files(), before)

    def test_out_writes_the_state_at_the_point_as_a_run_without_sync_or_log(self):
        point = self.set_phase("plan")
        self.set_phase("build")

        folder, copied = self.out(point["id"])

        self.assertEqual(copied["epics"][0]["milestones"][1]["phase"], "plan")
        self.assertNotIn("sync", copied)
        self.assertFalse(os.path.exists(os.path.join(folder, "podium", "log")))
        self.assertIn("M4", self.podium("--dir", folder, "status", "--all").stdout)

    def test_out_refuses_a_folder_already_holding_a_podium_folder(self):
        point = self.set_phase("plan")
        folder, _ = self.out(point["id"])
        os.makedirs(os.path.join(self.tmp, "other", "podium", "log"))
        for taken in (folder, os.path.join(self.tmp, "other")):
            before = self.files()

            r = self.podium("replay", "--until", point["id"], "--out", taken, code=1)

            self.assertEqual(r.stderr, f"EXISTS {os.path.join(taken, 'podium')}\n")
            self.assertEqual(self.files(), before)
        self.assertEqual(os.listdir(os.path.join(self.tmp, "other", "podium")), ["log"])

    def test_a_flag_where_a_value_belongs_is_the_usage(self):
        point = self.set_phase("plan")

        r = self.podium("replay", "--until", point["id"], "--out", "--restore", code=1)

        self.assertEqual(r.stderr, USAGE + "\n")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "--restore")))

    def test_out_and_restore_together_is_the_usage(self):
        point = self.set_phase("plan")
        before = self.files()

        r = self.podium("replay", "--until", point["id"], "--out", self.tmp, "--restore", code=1)

        self.assertEqual(r.stderr, USAGE + "\n")
        self.assertEqual(self.files(), before)

    def test_restore_sets_the_run_back_to_the_point_with_one_restored_line(self):
        point = self.set_phase("plan")
        after = [self.set_phase("build"), self.set_phase("done", mid="M1")]
        _, replayed = self.out(point["id"])
        lines = len(self.lines())

        out = self.podium("replay", "--until", point["id"], "--restore").stdout

        self.assertEqual(out, f"RESTORED {self.ref(point)}\n")
        restored = logfold.comparable(self.data())
        restored.pop("sync", None)
        self.assertEqual(restored, replayed)
        self.assertEqual(len(self.lines()), lines + 1)
        last = self.lines()[-1]
        self.assertEqual((last["type"], last["until"]), ("restored", {"id": point["id"], "hlc": point["hlc"]}))
        self.assertEqual(last["over"], [{"id": x["id"], "hlc": x["hlc"]} for x in reversed(after)])
        event = self.events()[-1]
        self.assertEqual((event["type"], event["until"]), ("restored", self.ref(point)))
        self.assert_folds()


class LocalReplay(Replay, unittest.TestCase):
    pass


class LogSyncedReplay(Replay, unittest.TestCase):
    log_synced = True

    def test_the_runs_genesis_is_a_point(self):
        self.set_phase("plan")

        self.assertEqual(self.podium("replay", "--until", "g1").stdout.splitlines()[-1], "1 paths differ")

    def test_restore_over_another_persons_line_is_not_yours_and_force_tells_them(self):
        point = self.set_phase("plan")
        theirs = self.set_phase("build", mid="M1", me="ana")
        before = self.files()

        r = self.podium("replay", "--until", point["id"], "--restore", code=1)

        self.assertEqual(r.stderr, f"NOT YOURS {self.ref(theirs)} by ana\n")
        self.assertEqual(self.files(), before)
        self.podium("replay", "--until", point["id"], "--restore", "--force")
        self.assertEqual(self.phase("M1"), "spec")
        self.assertEqual(self.events()[-1]["authors"], ["ana"])
        self.assertIn(f"ann restored the run to {self.ref(point)} over your {self.ref(theirs)}",
                      self.data()["people"]["ana"]["needsYou"]["reason"])
        self.assert_folds()


if __name__ == "__main__":
    unittest.main()
