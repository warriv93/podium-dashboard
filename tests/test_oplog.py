"""Tests for the op log: diff and patch between two podium.json states, folding a log, and appending to one."""
import copy
import itertools
import json
import os
import shutil
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import oplog  # noqa: E402

with open(os.path.join(ROOT, "sample", "podium", "podium.json")) as f:
    SAMPLE = json.load(f)


def variant(change):
    data = copy.deepcopy(SAMPLE)
    change(data)
    return data


def milestones(data):
    return data["epics"][0]["milestones"]


def stories(data, i=0):
    return milestones(data)[i]["stories"]


SAMPLE_STATES = {
    "sample": SAMPLE,
    "field set": variant(lambda d: milestones(d)[1].update(status="done", note={"a": [1, 2]})),
    "field deleted": variant(lambda d: (milestones(d)[0].pop("landedSha"), d.pop("needsYou"))),
    "milestone added": variant(lambda d: milestones(d).append({"id": "M9", "title": "New", "stories": []})),
    "milestone removed": variant(lambda d: milestones(d).pop(2)),
    "story added": variant(lambda d: stories(d).append({"id": "S99", "status": "todo", "deps": ["S1"]})),
    "story removed": variant(lambda d: stories(d).pop(0)),
    "story changed": variant(lambda d: stories(d)[0].update(status="failed", deps=["S2"])),
    "stories reordered": variant(lambda d: stories(d).reverse()),
    "empty": {},
}


class Diff(unittest.TestCase):
    def test_patch_of_diff_rebuilds_any_sample_state(self):
        for (an, a), (bn, b) in itertools.permutations(SAMPLE_STATES.items(), 2):
            with self.subTest(before=an, after=bn):
                self.assertEqual(oplog.patch(copy.deepcopy(a), oplog.diff(a, b)), b)

    def test_equal_subtrees_yield_no_ops(self):
        self.assertEqual(oplog.diff(SAMPLE, copy.deepcopy(SAMPLE)), [])

    def test_a_changed_field_of_a_listed_item_is_one_op_down_its_id(self):
        after = SAMPLE_STATES["story changed"]
        self.assertEqual(oplog.diff(SAMPLE, after), [
            {"path": ["epics", {"id": "team-workspace"}, "milestones", {"id": "M1"}, "stories", {"id": "S1"}, "status"],
             "op": "=", "value": "failed"},
            {"path": ["epics", {"id": "team-workspace"}, "milestones", {"id": "M1"}, "stories", {"id": "S1"}, "deps"],
             "op": "=", "value": ["S2"]}])

    def test_an_added_item_is_set_by_its_id_and_a_removed_one_deleted(self):
        before = {"xs": [{"id": "a"}, {"id": "b"}]}
        after = {"xs": [{"id": "b"}, {"id": "c", "n": 1}]}
        self.assertEqual(oplog.diff(before, after), [{"path": ["xs", {"id": "a"}], "op": "del"},
                                                     {"path": ["xs", {"id": "c"}], "op": "=", "value": {"id": "c", "n": 1}}])

    def test_reordered_list_is_replaced_whole(self):
        after = variant(lambda d: milestones(d).insert(0, milestones(d).pop()))
        path = ["epics", {"id": "team-workspace"}, "milestones"]
        self.assertEqual(oplog.diff(SAMPLE, after), [{"path": path, "op": "=", "value": milestones(after)}])

    def test_an_item_added_before_the_end_replaces_the_list_whole(self):
        before, after = {"xs": [{"id": "a"}, {"id": "b"}]}, {"xs": [{"id": "a"}, {"id": "c"}, {"id": "b"}]}
        self.assertEqual(oplog.diff(before, after), [{"path": ["xs"], "op": "=", "value": after["xs"]}])

    def test_a_list_of_dicts_with_a_duplicate_id_is_replaced_whole(self):
        before = {"xs": [{"id": "a", "n": 1}, {"id": "a", "n": 2}]}
        after = {"xs": [{"id": "a", "n": 1}, {"id": "a", "n": 3}]}
        self.assertEqual(oplog.diff(before, after), [{"path": ["xs"], "op": "=", "value": after["xs"]}])

    def test_a_list_without_ids_is_replaced_whole(self):
        self.assertEqual(oplog.diff({"xs": [1, 2]}, {"xs": [1, 3]}), [{"path": ["xs"], "op": "=", "value": [1, 3]}])

    def test_a_value_turning_from_one_into_true_is_a_change(self):
        self.assertEqual(oplog.diff({"n": 1}, {"n": True}), [{"path": ["n"], "op": "=", "value": True}])


def line(type_, v=1, **body):
    return {"v": v, "id": "ann:1", "at": "t", "by": "ann", "type": type_, **body}


class Fold(unittest.TestCase):
    def test_applies_each_lines_ops_in_order(self):
        lines = [line("set", ops=[{"path": ["a"], "op": "=", "value": 1}]),
                 line("batch", ops=[{"path": ["b"], "op": "=", "value": 2}, {"path": ["a"], "op": "del"}])]
        self.assertEqual(oplog.fold(lines), {"b": 2})

    def test_resets_on_a_snapshot(self):
        lines = [line("set", ops=[{"path": ["a"], "op": "=", "value": 1}]), line("snapshot", state={"s": 1}),
                 line("pulled", ops=[{"path": ["b"], "op": "=", "value": 2}])]
        self.assertEqual(oplog.fold(lines), {"s": 1, "b": 2})

    def test_applies_an_extension_named_line_and_skips_a_later_version(self):
        lines = [line("set", ops=[{"path": ["a"], "op": "=", "value": 1}]),
                 line("wave-started", ops=[{"path": ["a"], "op": "=", "value": 2}]),
                 line("set", v=2, ops=[{"path": ["a"], "op": "=", "value": 3}]),
                 line("snapshot", v=2, state={})]
        self.assertEqual(oplog.fold(lines), {"a": 2})

    def test_an_op_under_an_item_the_state_lacks_is_skipped_and_a_set_under_a_missing_key_makes_it(self):
        lines = [line("genesis", state={"epics": [{"id": "e", "milestones": []}]}),
                 line("set", ops=[{"path": ["epics", {"id": "e"}, "milestones", {"id": "M9"}, "status"], "op": "=",
                                   "value": "done"},
                                  {"path": ["gone", "x"], "op": "=", "value": 1},
                                  {"path": ["never"], "op": "del"},
                                  {"path": ["b"], "op": "=", "value": 2}])]
        self.assertEqual(oplog.fold(lines), {"epics": [{"id": "e", "milestones": []}], "gone": {"x": 1}, "b": 2})

    def test_a_set_under_an_item_of_a_missing_list_adds_nothing(self):
        lines = [line("genesis", state={"a": 1}),
                 line("set", ops=[{"path": ["decisions", {"id": "D1"}, "status"], "op": "=", "value": "open"}])]
        self.assertEqual(oplog.fold(lines), {"a": 1})


class LogCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.log = oplog.OpLog(os.path.join(self.tmp, "log"))


class Genesis(LogCase):
    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.tmp, "log", "ann.jsonl")

    def test_first_write_starts_with_genesis_then_seq_1(self):
        after = variant(lambda d: milestones(d)[1].update(status="done"))
        self.log.append("ann", "set", oplog.diff(SAMPLE, after), SAMPLE)
        genesis, first = self.log.lines("ann")
        self.assertEqual((genesis["type"], genesis["state"], genesis["by"]), ("genesis", SAMPLE, "ann"))
        self.assertEqual((first["type"], first["id"]), ("set", "ann:1"))
        self.assertEqual(oplog.fold([genesis, first]), after)

    def test_second_write_adds_no_genesis(self):
        self.log.append("ann", "set", [], SAMPLE)
        self.log.append("ann", "set", [], SAMPLE)
        self.assertEqual([(x["type"], x["id"]) for x in self.log.lines("ann")],
                         [("genesis", "ann:0"), ("set", "ann:1"), ("set", "ann:2")])

    def test_an_empty_log_file_counts_as_missing(self):
        os.makedirs(os.path.dirname(self.path))
        open(self.path, "wb").close()
        self.log.append("ann", "set", [], SAMPLE)
        self.assertEqual([x["type"] for x in self.log.lines("ann")], ["genesis", "set"])


    def test_a_persons_first_line_on_a_log_synced_run_joins_its_genesis_first(self):
        self.log.write_genesis({"v": 1, "id": "g1", "state": SAMPLE})
        self.log.append("ann", "set", [], SAMPLE)
        self.log.append("ann", "set", [], SAMPLE)
        self.assertEqual([(x["type"], x.get("genesis"), x.get("ops")) for x in self.log.lines("ann")[1:]],
                         [("joined", "g1", []), ("set", None, []), ("set", None, [])])

class Append(LogCase):
    def setUp(self):
        super().setUp()
        self.path = os.path.join(self.tmp, "log", "ann.jsonl")

    def test_writes_the_envelope_with_the_next_seq_and_the_fields(self):
        ops = [{"path": ["a"], "op": "=", "value": 1}]
        self.log.append("ann", "set", ops, {})
        self.log.append("ann", "moved", ops, {}, milestone="M2", to="e2")
        _, first, second = self.log.lines("ann")
        self.assertEqual(set(first), {"v", "id", "at", "hlc", "by", "type", "ops"})
        self.assertEqual((first["v"], first["id"], first["by"], first["type"], first["ops"]), (1, "ann:1", "ann", "set", ops))
        self.assertRegex(first["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertEqual((second["id"], second["type"], second["milestone"], second["to"]), ("ann:2", "moved", "M2", "e2"))

    def test_seq_follows_the_last_parseable_line_past_a_torn_one(self):
        self.log.append("ann", "set", [], {})
        self.log.append("ann", "set", [], {})
        with open(self.path, "a") as f:
            f.write('{"v": 1, "id": "ann:3", "ty')
        self.log.append("ann", "set", [], {})
        self.assertEqual([x["id"] for x in self.log.lines("ann")], ["ann:0", "ann:1", "ann:2", "ann:3"])

    def test_seq_is_read_past_a_long_last_line(self):
        self.log.append("ann", "set", [], {})
        self.log.snapshot("ann", {"big": "x" * 200_000})
        self.log.append("ann", "set", [], {})
        self.assertEqual([x["id"] for x in self.log.lines("ann")], ["ann:0", "ann:1", "ann:2", "ann:3"])

    def test_a_snapshot_line_holds_the_state(self):
        self.log.snapshot("ann", {"a": 1})
        (snap,) = self.log.lines("ann")
        self.assertEqual((snap["type"], snap["state"], snap["id"]), ("snapshot", {"a": 1}, "ann:1"))

    def test_a_line_separator_in_a_value_keeps_its_line_whole(self):
        self.log.append("ann", "set", [{"path": ["note"], "op": "=", "value": "a\u2028b\u0085c"}], {})
        self.assertEqual(self.log.lines("ann")[-1]["ops"][0]["value"], "a\u2028b\u0085c")

    def test_a_value_json_cannot_hold_raises_log_skipped(self):
        with self.assertRaises(oplog.LogSkipped):
            self.log.append("ann", "set", [], {}, at_=object())

    def test_a_person_naming_a_path_raises_log_skipped(self):
        for person in ("../ann", "a/b", "/tmp/ann", ".hidden", ""):
            with self.subTest(person=person), self.assertRaises(oplog.LogSkipped):
                self.log.append(person, "set", [], {})
        self.assertEqual(os.listdir(self.tmp), [])

    def test_no_log_has_no_lines(self):
        self.assertEqual(self.log.lines("bob"), [])

    def test_a_folder_it_cannot_write_raises_log_skipped(self):
        with open(os.path.join(self.tmp, "file"), "w"):
            pass
        with self.assertRaises(oplog.LogSkipped):
            oplog.OpLog(os.path.join(self.tmp, "file")).append("ann", "set", [], {})


def with_uids(data):
    data = copy.deepcopy(data)
    for e in data.get("epics", []):
        for m in e.get("milestones", []):
            m["uid"] = f"u-{e['id']}-{m['id']}"
    return data


UID_STATES = {name: with_uids(state) for name, state in SAMPLE_STATES.items()}


class UidPaths(unittest.TestCase):
    def test_patch_of_diff_rebuilds_any_sample_state_with_uids(self):
        for (an, a), (bn, b) in itertools.permutations(UID_STATES.items(), 2):
            with self.subTest(before=an, after=bn):
                self.assertEqual(oplog.patch(copy.deepcopy(a), oplog.diff(a, b)), b)

    def test_a_list_whose_items_all_have_a_uid_is_stepped_by_uid(self):
        before = {"ms": [{"id": "M1", "uid": "a1", "status": "todo"}]}
        after = {"ms": [{"id": "M1", "uid": "a1", "status": "done"}, {"id": "M2", "uid": "b2"}]}
        self.assertEqual(oplog.diff(before, after), [
            {"path": ["ms", {"uid": "a1"}, "status"], "op": "=", "value": "done"},
            {"path": ["ms", {"uid": "b2"}], "op": "=", "value": {"id": "M2", "uid": "b2"}}])

    def test_two_milestones_holding_one_id_keep_their_own_paths(self):
        before = {"ms": [{"id": "M4", "uid": "a"}, {"id": "M4", "uid": "b"}]}
        after = {"ms": [{"id": "M4", "uid": "a"}, {"id": "M4", "uid": "b", "status": "done"}]}
        self.assertEqual(oplog.diff(before, after), [{"path": ["ms", {"uid": "b"}, "status"], "op": "=", "value": "done"}])
        self.assertEqual(oplog.patch(copy.deepcopy(before), oplog.diff(before, after)), after)

    def test_a_mixed_list_keeps_id_steps(self):
        before = {"ms": [{"id": "M1", "uid": "a1"}, {"id": "M2"}]}
        after = {"ms": [{"id": "M1", "uid": "a1", "status": "done"}, {"id": "M2"}]}
        self.assertEqual(oplog.diff(before, after), [{"path": ["ms", {"id": "M1"}, "status"], "op": "=", "value": "done"}])

    def test_an_id_step_line_still_patches_a_list_with_uids(self):
        state = {"ms": [{"id": "M1", "uid": "a1", "status": "todo"}]}
        ops = [{"path": ["ms", {"id": "M1"}, "status"], "op": "=", "value": "done"}]
        self.assertEqual(oplog.patch(state, ops), {"ms": [{"id": "M1", "uid": "a1", "status": "done"}]})


class ValueAt(unittest.TestCase):
    STATE = {"epics": [{"id": "e", "milestones": [{"id": "M1", "uid": "u1", "phase": "spec", "note": None}]}]}

    def test_a_key_path_reads_the_value_and_says_it_is_there(self):
        self.assertEqual(oplog.value_at(self.STATE, ["epics"]), (True, self.STATE["epics"]))

    def test_id_and_uid_steps_reach_the_same_field(self):
        for step in ({"id": "M1"}, {"uid": "u1"}):
            with self.subTest(step=step):
                self.assertEqual(oplog.value_at(self.STATE, ["epics", {"id": "e"}, "milestones", step, "phase"]),
                                 (True, "spec"))

    def test_an_item_step_reads_the_whole_item(self):
        self.assertEqual(oplog.value_at(self.STATE, ["epics", {"id": "e"}, "milestones", {"uid": "u1"}])[1]["id"], "M1")

    def test_a_null_value_is_found(self):
        self.assertEqual(oplog.value_at(self.STATE, ["epics", {"id": "e"}, "milestones", {"id": "M1"}, "note"]),
                         (True, None))

    def test_a_missing_item_or_key_is_not_found(self):
        for path in (["epics", {"id": "e"}, "milestones", {"uid": "u9"}, "phase"], ["epics", {"id": "x"}],
                     ["epics", {"id": "e"}, "milestones", {"id": "M1"}, "owner"], ["nothing"], ["epics", "e"]):
            with self.subTest(path=path):
                self.assertEqual(oplog.value_at(self.STATE, path), (False, None))

    def test_the_empty_path_is_the_whole_state(self):
        self.assertEqual(oplog.value_at(self.STATE, []), (True, self.STATE))


def micros(text):
    return oplog.micros(text)


class Clock(LogCase):
    def setUp(self):
        super().setUp()
        self.folder = self.log.folder

    def frozen(self, text):
        return unittest.mock.patch.object(oplog, "CLOCK", lambda: datetime.fromisoformat(text))

    def test_hlc_is_an_iso_utc_time_with_microseconds(self):
        with self.frozen("2026-12-08T10:00:00.000001+00:00"):
            self.log.append("ann", "set", [], {})
        self.assertEqual([x["hlc"] for x in self.log.lines("ann")],
                         ["2026-12-08T10:00:00.000001+00:00", "2026-12-08T10:00:00.000002+00:00"])

    def test_hlc_is_above_every_line_on_disk_even_when_the_clock_is_behind(self):
        with self.frozen("2026-12-08T10:00:00+00:00"):
            self.log.append("bob", "set", [], {})
        with self.frozen("2026-12-08T09:00:00+00:00"):
            self.log.append("ann", "set", [], {})
        highest = max(micros(x["hlc"]) for x in self.log.lines("bob"))
        self.assertTrue(all(micros(x["hlc"]) > highest for x in self.log.lines("ann")))

    def test_a_line_without_hlc_is_read_by_its_at(self):
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, "bob.jsonl"), "w") as f:
            f.write(json.dumps({"v": 1, "id": "bob:3", "at": "2026-12-08T11:00:00+00:00", "by": "bob", "type": "set",
                                "ops": []}) + "\n")
        with self.frozen("2026-12-08T09:00:00+00:00"):
            self.log.append("ann", "set", [], {})
        self.assertGreater(micros(self.log.lines("ann")[0]["hlc"]), micros("2026-12-08T11:00:00+00:00"))

    def test_a_line_far_in_the_future_never_stops_a_write(self):
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, "bob.jsonl"), "w") as f:
            f.write(json.dumps({"v": 1, "id": "bob:3", "at": "9999-12-31T23:59:59+00:00", "by": "bob", "type": "set",
                                "hlc": "9999-12-31T23:59:59.999999+00:00", "ops": []}) + "\n")
        with self.frozen("2026-12-08T09:00:00+00:00"):
            self.log.append("ann", "set", [], {})
        self.assertEqual(len(self.log.lines("ann")), 2)

    def test_a_line_nested_too_deep_to_read_is_skipped(self):
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, "bob.jsonl"), "w") as f:
            f.write("[" * 100000 + "\n")
        with open(os.path.join(self.folder, "genesis.json"), "w") as f:
            f.write("[" * 100000)
        self.assertEqual((self.log.everyone(), self.log.genesis()), ({"bob": []}, None))

    def test_the_clock_of_an_empty_folder_is_none(self):
        self.assertIsNone(self.log.clock())


class Readers(LogCase):
    def test_everyone_reads_every_persons_log_and_ignores_genesis(self):
        self.log.append("ann", "set", [], {})
        self.log.append("bob", "set", [], {})
        self.log.write_genesis({"v": 1, "id": "g1", "state": {}})
        found = self.log.everyone()
        self.assertEqual(sorted(found), ["ann", "bob"])
        self.assertEqual([x["id"] for x in found["bob"]], ["bob:0", "bob:1"])

    def test_genesis_reads_back_what_was_written(self):
        self.assertIsNone(self.log.genesis())
        self.log.write_genesis({"v": 1, "id": "g1", "state": {"a": 1}})
        self.assertEqual(self.log.genesis(), {"v": 1, "id": "g1", "state": {"a": 1}})

    def test_everyone_of_a_missing_folder_is_empty(self):
        self.assertEqual(self.log.everyone(), {})


if __name__ == "__main__":
    unittest.main()
