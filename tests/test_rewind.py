"""Tests for taking lines back: the compensating ops of a line's effect, through a log-synced run's fold and through
one person's own log."""
import ast
import copy
import os
import sys
import types
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import logfold, oplog, rewind  # noqa: E402
from tests.test_logfold import hlc, joined, line  # noqa: E402

STATE = {"epics": [{"id": "e", "milestones": [{"id": "M1", "uid": "u1", "phase": "spec"},
                                              {"id": "M4", "uid": "u4", "phase": "spec"}]}]}
GENESIS = {"v": 1, "id": "g1", "state": STATE}
M4 = ["epics", {"id": "e"}, "milestones", {"uid": "u4"}]
M1 = ["epics", {"id": "e"}, "milestones", {"uid": "u1"}]
MILESTONES = ["epics", {"id": "e"}, "milestones"]


def write(person, seq, second, value, field="phase", path=M4, **fields):
    return line(person, seq, second, ops=[{"path": [*path, field], "op": "=", "value": value}], **fields)


def ref(person, seq, second):
    return f"{person}:{seq}@{hlc(second)}"


def taken(person, seq, second):
    return {"id": f"{person}:{seq}", "hlc": hlc(second)}


def phase(state, path=M4):
    return oplog.value_at(state, [*path, "phase"])[1]


class Sources:
    """Builds one source kind from ann's lines after her start (seq 2 on, second 1 on) and anyone else's."""
    GENESIS_REF = None

    def source(self, mine, others=None):
        raise NotImplementedError

    def current(self, source):
        return source.state_through(len(source.lines) - 1)

    def undone(self, source, **kwargs):
        current = self.current(source)
        plan = rewind.undo(source, "ann", current, **kwargs)
        return plan, logfold.comparable(oplog.patch(copy.deepcopy(current), plan.ops))

    def refused(self, source, **kwargs):
        with self.assertRaises(rewind.Refused) as caught:
            rewind.undo(source, "ann", self.current(source), **kwargs)
        return caught.exception.lines


class Undo(Sources):
    def test_undo_sets_back_what_the_line_changed(self):
        mine = [line("ann", 2, 1, ops=[{"path": [*M4, "phase"], "op": "=", "value": "build"},
                                       {"path": [*M4, "note"], "op": "=", "value": "x"}])]
        plan, state = self.undone(self.source(mine))
        self.assertEqual(plan.ops, [{"path": [*M4, "phase"], "op": "=", "value": "spec"},
                                    {"path": [*M4, "note"], "op": "del"}])
        self.assertEqual(state, STATE)
        self.assertEqual((plan.reverts, dict(plan.authors)), ([taken("ann", 2, 1)], {}))

    def test_a_key_added_under_a_new_dict_is_taken_back_with_the_dict(self):
        mine = [write("ann", 2, 1, "x", path=["people", "ann", "needsYou"], field="reason")]
        _, state = self.undone(self.source(mine))
        self.assertEqual(state, STATE)

    def test_undo_two_over_two_writes_to_one_path_ends_at_the_older_value(self):
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build")])
        plan, state = self.undone(source, count=2)
        self.assertEqual(phase(state), "spec")
        self.assertEqual(plan.reverts, [taken("ann", 3, 2), taken("ann", 2, 1)])

    def test_count_undoes_my_last_writes_only(self):
        plan, state = self.undone(self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build")]))
        self.assertEqual((phase(state), plan.reverts), ("plan", [taken("ann", 3, 2)]))

    def test_repeated_undo_steps_back_past_a_reverted_line_and_its_targets(self):
        back = write("ann", 4, 3, "plan", type_="reverted", reverts=[taken("ann", 3, 2)])
        plan, state = self.undone(self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build"), back]))
        self.assertEqual((phase(state), plan.reverts), ("spec", [taken("ann", 2, 1)]))

    def test_undoing_a_reverted_line_redoes(self):
        back = write("ann", 4, 3, "plan", type_="reverted", reverts=[taken("ann", 3, 2)])
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build"), back])
        plan, state = self.undone(source, refs=["ann:4"])
        self.assertEqual((phase(state), plan.reverts), ("build", [taken("ann", 4, 3)]))

    def test_a_line_taken_back_is_not_undoable_until_its_undo_is_undone(self):
        back = write("ann", 3, 2, "spec", type_="reverted", reverts=[taken("ann", 2, 1)])
        lines = self.refused(self.source([write("ann", 2, 1, "plan"), back]), refs=["ann:2"])
        self.assertEqual(lines, [f"NOT UNDOABLE {ref('ann', 2, 1)} reverted by {ref('ann', 3, 2)}"])

    def test_snapshot_and_pulled_lines_are_not_undoable_and_count_skips_them(self):
        after = copy.deepcopy(STATE)
        after["epics"][0]["milestones"][1]["phase"] = "plan"
        mine = [write("ann", 2, 1, "plan"), line("ann", 3, 2, "snapshot", state=after),
                line("ann", 4, 3, "pulled", ops=[{"path": [], "op": "=", "value": after}])]
        source = self.source(mine)
        self.assertEqual(self.refused(source, refs=["ann:3", "ann:4"]),
                         [f"NOT UNDOABLE {ref('ann', 3, 2)} snapshot", f"NOT UNDOABLE {ref('ann', 4, 3)} pulled"])
        plan, state = self.undone(source)
        self.assertEqual((phase(state), plan.reverts), ("spec", [taken("ann", 2, 1)]))

    def test_the_runs_genesis_is_not_undoable(self):
        self.assertEqual(self.refused(self.source([write("ann", 2, 1, "plan")]), refs=[self.GENESIS_REF.split("@")[0]]),
                         [f"NOT UNDOABLE {self.GENESIS_REF} genesis"])

    def test_nothing_of_mine_left_is_nothing_to_undo(self):
        self.assertEqual(self.refused(self.source([])), ["NOTHING TO UNDO"])

    def test_a_ref_no_line_holds_is_refused(self):
        self.assertEqual(self.refused(self.source([write("ann", 2, 1, "plan")]), refs=["ann:9"]), ["NO SUCH LINE ann:9"])

    def test_a_later_write_is_a_conflict_and_force_overrides_it(self):
        source = self.source([write("ann", 2, 1, "build"), write("ann", 3, 2, "done")])
        self.assertEqual(self.refused(source, refs=["ann:2"]),
                         [f"CONFLICT epics/e/milestones/M4/phase changed by {ref('ann', 3, 2)}"])
        _, state = self.undone(source, refs=["ann:2"], force=True)
        self.assertEqual(phase(state), "spec")

    def test_nothing_comparable_drops_is_set_back(self):
        mine = [line("ann", 2, 1, ops=[{"path": ["updatedAt"], "op": "=", "value": "now"},
                                       {"path": ["sync"], "op": "=", "value": {"enabled": True, "remote": "r"}},
                                       {"path": ["orchestrator", "extension"], "op": "=", "value": "x.py"},
                                       {"path": [*M4, "phase"], "op": "=", "value": "build"}])]
        plan, _ = self.undone(self.source(mine))
        self.assertEqual(plan.ops, [{"path": [*M4, "phase"], "op": "=", "value": "spec"}])


    def test_a_shared_key_added_with_the_sync_block_is_taken_back_alone(self):
        mine = [line("ann", 2, 1, ops=[{"path": ["sync"], "op": "=", "value": {"enabled": True, "shared": 1}}])]
        plan, _ = self.undone(self.source(mine))
        self.assertEqual(plan.ops, [{"path": ["sync", "shared"], "op": "del"}])


    def test_a_dict_one_line_added_whole_is_taken_back_whole(self):
        mine = [line("ann", 2, 1, ops=[{"path": [*M4, "meta", "a"], "op": "=", "value": 1},
                                       {"path": [*M4, "meta", "b"], "op": "=", "value": 2}])]
        _, state = self.undone(self.source(mine))
        self.assertEqual(state, STATE)

    def test_a_key_a_later_line_added_beside_mine_under_a_new_dict_stays(self):
        mine = [write("ann", 2, 1, "x", field="mine", path=["notes"]), write("ann", 3, 2, "y", field="theirs", path=["notes"])]
        _, state = self.undone(self.source(mine), refs=["ann:2"])
        self.assertEqual(state["notes"], {"theirs": "y"})

    def test_undoing_a_value_set_back_and_forth_ends_where_it_started(self):
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "spec"), write("ann", 4, 3, "plan")])
        _, state = self.undone(source, count=3)
        self.assertEqual(phase(state), "spec")

    def test_count_skips_my_lines_that_changed_nothing(self):
        stamp = line("ann", 3, 2, ops=[{"path": ["updatedAt"], "op": "=", "value": "now"}])
        source = self.source([write("ann", 2, 1, "plan"), stamp, line("ann", 4, 3)])
        plan, state = self.undone(source)
        self.assertEqual((phase(state), plan.reverts), ("spec", [taken("ann", 2, 1)]))

    def test_one_line_named_twice_is_taken_back_once(self):
        plan, state = self.undone(self.source([write("ann", 2, 1, "plan")]), refs=["ann:2", ref("ann", 2, 1)])
        self.assertEqual((phase(state), plan.reverts), ("spec", [taken("ann", 2, 1)]))

    def test_malformed_reverts_from_a_colleague_take_nothing_back_and_break_nothing(self):
        odd = [line("ann", 3, 2, "reverted", reverts=5), line("ann", 4, 3, "reverted", reverts=[{"id": [1]}])]
        source = self.source([write("ann", 2, 1, "plan"), *odd])
        self.assertEqual([e.reverted_by for e in rewind.entries(source, 3)], [None, None, None])
        self.assertEqual(self.undone(source)[1], STATE)


class Rewind(Sources):
    def test_a_ref_whose_id_holds_an_at_sign_names_its_line(self):
        source = self.source([write("ann", 2, 1, "plan", id="ann@x.se:2"), write("ann", 3, 2, "build")])
        for until in ("ann@x.se:2", f"ann@x.se:2@{hlc(1)}"):
            self.assertEqual(rewind.state_at(source, until)[1]["id"], "ann@x.se:2")

    def test_restore_to_before_a_shared_key_of_the_orchestrator_keeps_its_extension(self):
        source = self.source([write("ann", 2, 1, "o", field="name", path=["orchestrator"])])
        current = {**self.current(source), "orchestrator": {"name": "o", "extension": "x.py"}}
        plan, _ = self.restored(source, self.GENESIS_REF, current)
        self.assertEqual(plan.ops, [{"path": ["orchestrator", "name"], "op": "del"}])


    def test_a_ref_names_the_state_through_its_line(self):
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build")])
        for until in ("ann:2", ref("ann", 2, 1)):
            state, point = rewind.state_at(source, until)
            self.assertEqual((phase(state), point["id"]), ("plan", "ann:2"))

    def test_a_time_names_the_last_line_whose_key_is_at_or_before_it(self):
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build")])
        state, point = rewind.state_at(source, "2026-12-08T10:00:01.500000+00:00")
        self.assertEqual((phase(state), point["id"]), ("plan", "ann:2"))
        state, point = rewind.state_at(source, hlc(2))
        self.assertEqual((phase(state), point["id"]), ("build", "ann:3"))

    def test_an_unknown_ref_or_a_time_before_the_first_line_is_no_such_point(self):
        source = self.source([write("ann", 2, 1, "plan")])
        for until in ("ann:9", "2026-12-08T09:00:00+00:00"):
            with self.assertRaises(rewind.Refused) as caught:
                rewind.state_at(source, until)
            self.assertEqual(caught.exception.lines, [f"NO SUCH POINT {until}"])

    def restored(self, source, until, current=None, **kwargs):
        current = self.current(source) if current is None else current
        plan = rewind.restore(source, until, "ann", current, **kwargs)
        return plan, logfold.comparable(oplog.patch(copy.deepcopy(current), plan.ops))

    def test_restore_sets_the_run_back_to_the_state_at_the_point(self):
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build"),
                              write("ann", 4, 3, "x", path=M1, field="note")])
        plan, state = self.restored(source, "ann:2")
        self.assertEqual(state, rewind.state_at(source, "ann:2")[0])
        self.assertEqual((plan.reverts, dict(plan.authors)), ([taken("ann", 4, 3), taken("ann", 3, 2)], {}))

    def test_restore_to_the_last_line_changes_nothing(self):
        plan, _ = self.restored(self.source([write("ann", 2, 1, "plan")]), "ann:2")
        self.assertEqual((plan.ops, plan.reverts), ([], []))

    def test_restore_keeps_the_machines_own_keys(self):
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build")])
        current = {**self.current(source), "updatedAt": "now", "sync": {"enabled": True, "remote": "r"}}
        plan, _ = self.restored(source, "ann:2", current)
        self.assertEqual(plan.ops, [{"path": [*M4, "phase"], "op": "=", "value": "plan"}])

    def test_entries_are_the_last_lines_with_their_refs_paths_and_who_took_them_back(self):
        back = write("ann", 4, 3, "plan", type_="reverted", reverts=[taken("ann", 3, 2)])
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 3, 2, "build"), back])
        entries = rewind.entries(source, 2)
        self.assertEqual([(e.ref, e.at, e.by, e.type, e.paths, e.reverted_by) for e in entries], [
            (ref("ann", 3, 2), hlc(2)[:19] + "+00:00", "ann", "set", ["epics/e/milestones/M4/phase"], ref("ann", 4, 3)),
            (ref("ann", 4, 3), hlc(3)[:19] + "+00:00", "ann", "reverted", ["epics/e/milestones/M4/phase"], None)])

    def test_entries_stop_at_the_first_line(self):
        source = self.source([write("ann", 2, 1, "plan")])
        self.assertEqual([e.ref for e in rewind.entries(source, 50)], [rewind.ref(x) for x in source.lines])


class LocalSourceUndo(Undo, Rewind, unittest.TestCase):
    GENESIS_REF = f"ann:0@{hlc(0)}"

    def source(self, mine, others=None):
        return rewind.LocalSource([line("ann", 0, 0, "genesis", state=STATE), *mine])

    def test_restore_over_a_pulled_line_is_not_mine(self):
        pulled = line("ann", 3, 2, "pulled", ops=[{"path": [*M1, "phase"], "op": "=", "value": "x"}])
        source = self.source([write("ann", 2, 1, "plan"), pulled])
        with self.assertRaises(rewind.Refused) as caught:
            rewind.restore(source, "ann:2", "ann", self.current(source))
        self.assertEqual(caught.exception.lines, [f"NOT YOURS {ref('ann', 3, 2)} pulled"])
        _, state = self.restored(source, "ann:2", force=True)
        self.assertEqual(phase(state, M1), "spec")


class RunSourceUndo(Undo, Rewind, unittest.TestCase):
    GENESIS_REF = "g1"

    def source(self, mine, others=None):
        return rewind.RunSource(GENESIS, {"ann": [joined("ann", 1, 0), *mine], **(others or {})})

    def test_another_persons_line_is_not_mine_and_force_names_them(self):
        source = self.source([write("ann", 2, 1, "plan")], {"bob": [joined("bob", 1, 0), write("bob", 2, 2, "x", path=M1)]})
        self.assertEqual(self.refused(source, refs=["bob:2"]), [f"NOT YOURS {ref('bob', 2, 2)} by bob"])
        plan, state = self.undone(source, refs=["bob:2"], force=True)
        self.assertEqual((phase(state, M1), sorted(plan.authors)), ("spec", ["bob"]))

    def test_count_walks_back_my_lines_past_anyone_elses(self):
        source = self.source([write("ann", 2, 1, "plan")], {"bob": [joined("bob", 1, 0), write("bob", 2, 2, "x", path=M1)]})
        plan, state = self.undone(source)
        self.assertEqual((phase(state), phase(state, M1), plan.reverts), ("spec", "x", [taken("ann", 2, 1)]))

    def test_my_lines_forked_on_two_machines_are_both_mine_and_named_by_their_hlc(self):
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 2, 2, "x", path=M1)])
        self.assertEqual(self.refused(source, refs=["ann:2"]),
                         [f"AMBIGUOUS ann:2: {ref('ann', 2, 1)}, {ref('ann', 2, 2)}"])
        plan, state = self.undone(source, refs=[ref("ann", 2, 2)])
        self.assertEqual((phase(state), phase(state, M1), plan.reverts), ("plan", "spec", [taken("ann", 2, 2)]))
        plan, _ = self.undone(source, count=2)
        self.assertEqual(plan.reverts, [taken("ann", 2, 2), taken("ann", 2, 1)])

    def test_every_reason_is_raised_at_once(self):
        source = self.source([write("ann", 2, 1, "build"), write("ann", 3, 2, "done")],
                             {"bob": [joined("bob", 1, 0), write("bob", 2, 3, "x", path=M1)]})
        self.assertEqual(self.refused(source, refs=["bob:2", "g1", "ann:2"]), [
            f"NOT YOURS {ref('bob', 2, 3)} by bob", "NOT UNDOABLE g1 genesis",
            f"CONFLICT epics/e/milestones/M4/phase changed by {ref('ann', 3, 2)}"])

    def test_a_bare_id_two_lines_hold_is_ambiguous(self):
        source = self.source([write("ann", 2, 1, "plan"), write("ann", 2, 2, "x", path=M1)])
        with self.assertRaises(rewind.Refused) as caught:
            rewind.state_at(source, "ann:2")
        self.assertEqual(caught.exception.lines, [f"AMBIGUOUS ann:2: {ref('ann', 2, 1)}, {ref('ann', 2, 2)}"])

    def test_the_runs_genesis_is_a_point(self):
        state, point = rewind.state_at(self.source([write("ann", 2, 1, "plan")]), "g1")
        self.assertEqual((state, point["type"]), (STATE, "genesis"))

    def test_restore_over_another_persons_line_is_not_yours_and_force_names_them(self):
        source = self.source([write("ann", 2, 1, "plan")], {"bob": [joined("bob", 1, 0), write("bob", 2, 2, "x", path=M1)]})
        with self.assertRaises(rewind.Refused) as caught:
            rewind.restore(source, "ann:2", "ann", self.current(source))
        self.assertEqual(caught.exception.lines, [f"NOT YOURS {ref('bob', 2, 2)} by bob"])
        plan, state = self.restored(source, "ann:2", force=True)
        self.assertEqual((phase(state), phase(state, M1), sorted(plan.authors)), ("plan", "spec", ["bob"]))
        self.assertEqual(plan.reverts, [taken("bob", 2, 2)])

    def refolds(self, logs, plan, person, seq, second):
        back = line(person, seq, second, "reverted", ops=plan.ops, reverts=plan.reverts)
        logs = {**logs, person: [*logs[person], back]}
        return logfold.fold_run(GENESIS, logs).state

    def test_an_undone_claim_folds_back_and_frees_the_milestone_for_the_next_claim(self):
        claim = line("ann", 2, 1, "claimed", item="M4", owner="ann", **{"from": None},
                     ops=[{"path": [*M4, "owner"], "op": "=", "value": "ann"}])
        logs = {"ann": [joined("ann", 1, 0), claim]}
        plan = rewind.undo(rewind.RunSource(GENESIS, logs), "ann", logfold.fold_run(GENESIS, logs).state)
        self.assertEqual(logfold.comparable(self.refolds(logs, plan, "ann", 3, 2)), STATE)
        bob = line("bob", 2, 3, "claimed", item="M4", owner="bob", **{"from": None},
                   ops=[{"path": [*M4, "owner"], "op": "=", "value": "bob"}])
        logs = {"ann": [*logs["ann"], line("ann", 3, 2, "reverted", ops=plan.ops, reverts=plan.reverts)],
                "bob": [joined("bob", 1, 0), bob]}
        self.assertEqual(oplog.value_at(logfold.fold_run(GENESIS, logs).state, [*M4, "owner"]), (True, "bob"))

    def test_an_undone_milestone_add_gives_its_label_back_through_the_label_rule(self):
        def add(person, uid, second):
            return line(person, 2, second, ops=[{"path": [*MILESTONES, {"uid": uid}], "op": "=",
                                                 "value": {"id": "M5", "uid": uid}}])
        logs = {"ann": [joined("ann", 1, 0), add("ann", "a5", 1)], "bob": [joined("bob", 1, 0), add("bob", "b5", 2)]}
        folded = logfold.fold_run(GENESIS, logs).state
        self.assertEqual(oplog.value_at(folded, [*MILESTONES, {"uid": "b5"}, "id"]), (True, "M6"))
        plan = rewind.undo(rewind.RunSource(GENESIS, logs), "ann", folded)
        state = self.refolds(logs, plan, "ann", 3, 3)
        self.assertEqual(oplog.value_at(state, [*MILESTONES, {"uid": "a5"}]), (False, None))
        self.assertEqual(oplog.value_at(state, [*MILESTONES, {"uid": "b5"}, "id"]), (True, "M5"))


class SourceOf(unittest.TestCase):
    def podium(self, synced):
        log = types.SimpleNamespace(genesis=lambda: GENESIS, everyone=lambda: {"ann": [joined("ann", 1, 0)]},
                                    lines=lambda person: [line(person, 0, 0, "genesis", state=STATE)])
        return types.SimpleNamespace(oplog=log, me="ann", log_synced=lambda: synced)

    def test_a_log_synced_run_folds_everyone_and_any_other_run_my_own_log(self):
        self.assertIsInstance(rewind.source_of(self.podium(True)), rewind.RunSource)
        self.assertIsInstance(rewind.source_of(self.podium(False)), rewind.LocalSource)


class Imports(unittest.TestCase):
    def test_it_reads_the_package_only_through_the_op_log_and_its_fold(self):
        with open(os.path.join(ROOT, "podium_dashboard", "rewind.py")) as f:
            tree = ast.parse(f.read())
        used = {a.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module == "podium_dashboard"
                for a in node.names}
        used |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                 and (node.module or "").startswith("podium_dashboard.")}
        used |= {a.name for node in ast.walk(tree) if isinstance(node, ast.Import) for a in node.names
                 if a.name.startswith("podium_dashboard")}
        self.assertEqual(used, {"logfold", "oplog"})


if __name__ == "__main__":
    unittest.main()
