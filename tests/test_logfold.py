"""Tests for the run-wide fold: genesis plus every person's log segment, in one order."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import logfold  # noqa: E402

GENESIS = {"v": 1, "id": "g1", "state": {"epics": [{"id": "e", "milestones": [{"id": "M1", "uid": "u1"}]}], "log": []}}


def hlc(second):
    return f"2026-12-08T10:00:{second:02d}.000000+00:00"


def line(person, seq, second, type_="set", ops=None, **fields):
    return {"v": 1, "id": f"{person}:{seq}", "at": hlc(second)[:19] + "+00:00", "hlc": hlc(second), "by": person,
            "type": type_, "ops": ops if ops is not None else [], **fields}


def joined(person, seq, second, genesis="g1"):
    return line(person, seq, second, "joined", genesis=genesis)


def mark(person, seq, second, **fields):
    """A line adding `<person>:<seq>` to the state's `log` list by its own item path."""
    return line(person, seq, second, ops=[{"path": ["log", {"id": f"{person}:{seq}"}], "op": "=",
                                           "value": {"id": f"{person}:{seq}"}}], **fields)


def marks(state):
    return [x["id"] for x in state["log"]]


class Order(unittest.TestCase):
    def test_two_peoples_lines_fold_in_hlc_order_whatever_the_input_order(self):
        ann = [joined("ann", 1, 0), mark("ann", 2, 2), mark("ann", 3, 4)]
        bob = [joined("bob", 1, 1), mark("bob", 2, 3), mark("bob", 3, 5)]
        expected = ["ann:2", "bob:2", "ann:3", "bob:3"]
        for logs in ({"ann": ann, "bob": bob}, {"bob": bob, "ann": ann}, {"bob": bob[::-1], "ann": ann[::-1]}):
            with self.subTest(order=list(logs)):
                self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), expected)

    def test_one_time_orders_by_person_then_seq(self):
        logs = {"bob": [joined("bob", 1, 0), mark("bob", 2, 1)], "ann": [joined("ann", 1, 0), mark("ann", 2, 1)]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:2", "bob:2"])

    def test_lines_before_a_persons_joined_line_stay_out(self):
        logs = {"ann": [mark("ann", 1, 0), joined("ann", 2, 1), mark("ann", 3, 2)]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:3"])

    def test_a_person_without_a_joined_line_contributes_nothing(self):
        logs = {"ann": [joined("ann", 1, 0), mark("ann", 2, 1)], "old": [mark("old", 1, 2)]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:2"])

    def test_a_joined_line_naming_another_genesis_starts_nothing(self):
        logs = {"ann": [joined("ann", 1, 0, genesis="other"), mark("ann", 2, 1)]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), [])

    def test_lines_without_hlc_stay_out(self):
        plain = mark("ann", 2, 1)
        del plain["hlc"]
        logs = {"ann": [joined("ann", 1, 0), plain, mark("ann", 3, 2)]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:3"])

    def test_pulled_genesis_and_snapshot_lines_stay_out(self):
        reset = {"path": [], "op": "=", "value": {"log": []}}
        logs = {"ann": [joined("ann", 1, 0), mark("ann", 2, 1), line("ann", 3, 2, "pulled", ops=[reset]),
                        line("ann", 4, 3, "genesis", state={}), line("ann", 5, 4, "snapshot", state={}),
                        mark("ann", 6, 5)]}
        self.assertEqual([x["id"] for x in logfold.order(GENESIS, logs)], ["ann:1", "ann:2", "ann:6"])
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:2", "ann:6"])

    def test_the_fold_starts_from_the_genesis_state_and_leaves_it_unchanged(self):
        before = repr(GENESIS)
        state = logfold.fold_run(GENESIS, {"ann": [joined("ann", 1, 0), mark("ann", 2, 1)]}).state
        self.assertEqual(state["epics"], GENESIS["state"]["epics"])
        self.assertEqual(repr(GENESIS), before)

    def test_folded_counts_the_lines_applied_and_keys_the_last(self):
        last = mark("ann", 2, 1)
        result = logfold.fold_run(GENESIS, {"ann": [joined("ann", 1, 0), last]})
        self.assertEqual((result.lines, result.last, result.relabelled, result.lost), (2, logfold.key(last), [], []))


class Untrusted(unittest.TestCase):
    """Lines arrive from colleagues' machines through the ref, so a malformed one is left out, never a crash."""

    def test_a_malformed_line_is_left_out_and_the_rest_fold(self):
        broken = [line("ann", 2, 1, type_=[]), line("ann", 3, 1, ops=["s"]), line("ann", 4, 1, ops=[{"path": ["a"], "op": "="}]),
                  line("ann", 5, 1, ops=[{"path": [["a"]], "op": "=", "value": 1}]), {**line("ann", 6, 1), "id": [1]},
                  line("ann", 7, 1, "absorbed", sha=[1]), line("ann", 8, 1, "claim-lost", line=[1]),
                  line("ann", 9, 1, ops=[{"path": [], "op": "=", "value": 5}]), line("ann", 10, 1, ops=[{"path": "a", "op": "="}]),
                  line("ann", 11, 1, ops=[{"path": ["a"], "op": "+", "value": 1}]), {**line("ann", 12, 1), "hlc": 7}]
        for bad in broken:
            with self.subTest(bad=bad):
                logs = {"ann": [joined("ann", 1, 0), bad, mark("ann", 13, 2)]}
                self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:13"])

    def test_a_line_in_another_persons_log_is_left_out(self):
        logs = {"ann": [joined("ann", 1, 0), mark("ann", 2, 1)], "bob": [joined("bob", 1, 0), mark("ann", 9, 2)]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:2"])

    def test_a_genesis_whose_state_is_no_object_folds_from_nothing(self):
        logs = {"ann": [joined("ann", 1, 0), line("ann", 2, 1, ops=[{"path": ["log"], "op": "=", "value": []}])]}
        self.assertEqual(logfold.fold_run({"v": 1, "id": "g1", "state": [1]}, logs).state, {"log": []})


class Key(unittest.TestCase):
    def test_key_is_microseconds_of_hlc_then_person_then_seq(self):
        self.assertEqual(logfold.key(line("ann", 7, 3)), (1796724003000000, "ann", 7))

    def test_key_falls_back_to_at_for_a_line_without_hlc(self):
        plain = {"v": 1, "id": "ann:4", "at": "2026-12-08T10:00:03+00:00", "by": "ann", "type": "set", "ops": []}
        self.assertEqual(logfold.key(plain), (1796724003000000, "ann", 4))

    def test_key_microseconds_are_integers(self):
        self.assertIsInstance(logfold.key(line("ann", 1, 0))[0], int)


class UntilAndSkip(unittest.TestCase):
    LOGS = {"ann": [joined("ann", 1, 0), mark("ann", 2, 2), mark("ann", 3, 4)],
            "bob": [joined("bob", 1, 1), mark("bob", 2, 3)]}

    def test_until_a_line_id_stops_after_it(self):
        self.assertEqual(marks(logfold.fold_run(GENESIS, self.LOGS, until="bob:2").state), ["ann:2", "bob:2"])

    def test_until_a_time_stops_before_the_first_line_past_it(self):
        self.assertEqual(marks(logfold.fold_run(GENESIS, self.LOGS, until=hlc(3)).state), ["ann:2", "bob:2"])
        self.assertEqual(marks(logfold.fold_run(GENESIS, self.LOGS, until=hlc(2)).state), ["ann:2"])

    def test_until_a_line_key_stops_after_that_line(self):
        stop = logfold.key(self.LOGS["ann"][1])
        self.assertEqual(marks(logfold.fold_run(GENESIS, self.LOGS, until=stop).state), ["ann:2"])

    def test_until_a_key_tells_apart_one_persons_two_machines_writing_one_id(self):
        first, second = mark("ann", 2, 2), mark("ann", 2, 3)
        second["ops"][0]["path"][1] = {"id": "ann:2b"}
        second["ops"][0]["value"] = {"id": "ann:2b"}
        logs = {"ann": [joined("ann", 1, 0), first, second, mark("ann", 3, 4)]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs, until=logfold.key(first)).state), ["ann:2"])
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs, until=logfold.key(second)).state), ["ann:2", "ann:2b"])

    def test_until_a_key_stops_between_two_peoples_lines_at_one_microsecond(self):
        logs = {"ann": [joined("ann", 1, 0), mark("ann", 2, 2)], "bob": [joined("bob", 1, 0), mark("bob", 2, 2)]}
        stop = logfold.key(logs["ann"][1])
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs, until=stop).state), ["ann:2"])

    def test_skip_leaves_those_lines_out(self):
        self.assertEqual(marks(logfold.fold_run(GENESIS, self.LOGS, skip={"ann:2"}).state), ["bob:2", "ann:3"])


class Types(unittest.TestCase):
    def test_absorbed_applies_once_per_sha(self):
        logs = {"ann": [joined("ann", 1, 0), mark("ann", 2, 1, type_="absorbed", sha="abc")],
                "bob": [joined("bob", 1, 0), mark("bob", 2, 2, type_="absorbed", sha="abc"),
                        mark("bob", 3, 3, type_="absorbed", sha="def")]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:2", "bob:3"])

    def test_an_unknown_type_such_as_reverted_folds_as_its_ops(self):
        logs = {"ann": [joined("ann", 1, 0), mark("ann", 2, 1, type_="reverted", ids=["ann:1"])]}
        self.assertEqual(marks(logfold.fold_run(GENESIS, logs).state), ["ann:2"])

    def test_a_line_of_a_later_version_is_skipped(self):
        later = mark("ann", 2, 1)
        later["v"] = 2
        self.assertEqual(marks(logfold.fold_run(GENESIS, {"ann": [joined("ann", 1, 0), later]}).state), [])


class Comparable(unittest.TestCase):
    def test_drops_updated_at_the_machine_sync_keys_and_the_extension(self):
        state = {"updatedAt": "t", "project": {"title": "T"},
                 "sync": {"enabled": True, "remote": "o", "ref": "r", "include": [], "exclude": [], "shared": 1},
                 "orchestrator": {"extension": "x.py", "name": "o"}}
        self.assertEqual(logfold.comparable(state), {"project": {"title": "T"}, "sync": {"shared": 1},
                                                     "orchestrator": {"name": "o"}})
        self.assertIn("updatedAt", state)

    def test_a_sync_block_of_machine_keys_only_goes_whole(self):
        self.assertEqual(logfold.comparable({"sync": {"enabled": True}, "a": 1}), {"a": 1})



if __name__ == "__main__":
    unittest.main()
