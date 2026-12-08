"""Tests for the fold's rules: which of two milestones holding one id keeps it, and who keeps a contested claim."""
import itertools
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import logfold  # noqa: E402
from podium_dashboard.logfold import Relabel  # noqa: E402
from tests.test_logfold import line  # noqa: E402


def genesis(*milestones):
    return {"v": 1, "id": "g1", "state": {"epics": [{"id": "e", "milestones": [dict(m) for m in milestones]}]}}


def joined(person, second=0):
    return line(person, 0, second, "joined", genesis="g1")


def at_milestone(uid, *rest):
    return ["epics", {"id": "e"}, "milestones", {"uid": uid}, *rest]


def added(person, seq, second, mid, uid):
    return line(person, seq, second, "added", [{"path": at_milestone(uid), "op": "=", "value": {"id": mid, "uid": uid}}])


def wrote(person, seq, second, uid, title, seen="M4"):
    return line(person, seq, second, ops=[{"path": at_milestone(uid, "title"), "op": "=", "value": title}],
                labels={uid: seen})


def claimed(person, seq, second, uid, before=None):
    ops = [{"path": at_milestone(uid, "owner"), "op": "=", "value": person},
           {"path": at_milestone(uid, "note"), "op": "=", "value": f"{person} claimed"}]
    return line(person, seq, second, "claimed", ops, kind="milestone", item="M5", owner=person,
                **({"from": before} if before else {}))


def given(person, seq, second, uid, to):
    return line(person, seq, second, "given", [{"path": at_milestone(uid, "owner"), "op": "=", "value": to}],
                milestone="M5", to=to)


def claim_lost(person, seq, second, lost_id):
    return line(person, seq, second, "claim-lost", **{"line": lost_id})


def ids_by_uid(state):
    return {m["uid"]: m["id"] for m in state["epics"][0]["milestones"]}


def milestone(state, uid):
    return next(m for m in state["epics"][0]["milestones"] if m["uid"] == uid)


class Labels(unittest.TestCase):
    def test_earlier_add_keeps_the_label_and_the_other_takes_the_next_free_id(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "M4", "ua")],
                "bob": [joined("bob"), added("bob", 1, 2, "M4", "ub")]}
        result = logfold.fold_run(genesis({"id": "M3", "uid": "u3"}), logs)
        self.assertEqual(ids_by_uid(result.state), {"u3": "M3", "ua": "M4", "ub": "M5"})
        self.assertEqual(result.relabelled, [Relabel("ub", "M4", "M5", "bob", "ann")])

    def test_a_label_another_person_wrote_to_keeps_it_over_an_earlier_add(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "M4", "ua")],
                "bob": [joined("bob"), added("bob", 1, 2, "M4", "ub")],
                "cat": [joined("cat"), wrote("cat", 1, 3, "ub", "Bob's")]}
        result = logfold.fold_run(genesis(), logs)
        self.assertEqual(ids_by_uid(result.state), {"ua": "M5", "ub": "M4"})
        self.assertEqual(result.relabelled, [Relabel("ua", "M4", "M5", "ann", "bob")])

    def test_a_write_to_a_milestone_its_writer_saw_relabelled_does_not_pin_it(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "M4", "ua")],
                "bob": [joined("bob"), added("bob", 1, 2, "M4", "ub")],
                "cat": [joined("cat"), wrote("cat", 1, 3, "ub", "Bob's", seen="M5")]}
        self.assertEqual(ids_by_uid(logfold.fold_run(genesis(), logs).state), {"ua": "M4", "ub": "M5"})

    def test_the_adder_writing_to_their_own_milestone_does_not_pin_it(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "M4", "ua")],
                "bob": [joined("bob"), added("bob", 1, 2, "M4", "ub"), wrote("bob", 2, 3, "ub", "Mine")]}
        self.assertEqual(ids_by_uid(logfold.fold_run(genesis(), logs).state), {"ua": "M4", "ub": "M5"})

    def test_milestones_and_research_share_the_sequence(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "M4", "ua")],
                "bob": [joined("bob"), added("bob", 1, 2, "M4", "ub")]}
        result = logfold.fold_run(genesis({"id": "R6", "uid": "r6"}), logs)
        self.assertEqual(milestone(result.state, "ub")["id"], "M7")

    def test_a_research_clash_keeps_its_prefix(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "R4", "ua")],
                "bob": [joined("bob"), added("bob", 1, 2, "R4", "ub")]}
        self.assertEqual(milestone(logfold.fold_run(genesis(), logs).state, "ub")["id"], "R5")

    def test_three_clashing_adds_take_consecutive_ids_in_rank_order(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 3, "M4", "ua")],
                "bob": [joined("bob"), added("bob", 1, 1, "M4", "ub")],
                "cat": [joined("cat"), added("cat", 1, 2, "M4", "uc")]}
        result = logfold.fold_run(genesis(), logs)
        self.assertEqual(ids_by_uid(result.state), {"ub": "M4", "uc": "M5", "ua": "M6"})
        self.assertEqual([(r.uid, r.new, r.keeper) for r in result.relabelled], [("uc", "M5", "bob"), ("ua", "M6", "bob")])

    def test_a_genesis_milestone_keeps_its_id_over_a_later_add(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "M4", "ua")]}
        result = logfold.fold_run(genesis({"id": "M4", "uid": "g4", "owner": "old"}), logs)
        self.assertEqual(ids_by_uid(result.state), {"g4": "M4", "ua": "M5"})
        self.assertEqual(result.relabelled, [Relabel("ua", "M4", "M5", "ann", "old")])

    def test_one_id_in_two_epics_clashes_run_wide(self):
        second = {"path": ["epics", {"id": "f"}], "op": "=",
                  "value": {"id": "f", "milestones": [{"id": "M4", "uid": "ub"}]}}
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "M4", "ua")],
                "bob": [joined("bob"), line("bob", 1, 2, "added", [second])]}
        state = logfold.fold_run(genesis(), logs).state
        self.assertEqual(state["epics"][1]["milestones"][0]["id"], "M5")


class Claims(unittest.TestCase):
    G = genesis({"id": "M5", "uid": "u5"})

    def test_the_later_of_two_claims_from_nobody_is_skipped_whole_and_listed_lost(self):
        later = claimed("bob", 1, 2, "u5")
        logs = {"ann": [joined("ann"), claimed("ann", 1, 1, "u5")], "bob": [joined("bob"), later]}
        result = logfold.fold_run(self.G, logs)
        self.assertEqual(milestone(result.state, "u5"), {"id": "M5", "uid": "u5", "owner": "ann", "note": "ann claimed"})
        self.assertEqual(result.lost, [later])

    def test_a_claim_lost_line_of_its_author_clears_it(self):
        logs = {"ann": [joined("ann"), claimed("ann", 1, 1, "u5")],
                "bob": [joined("bob"), claimed("bob", 1, 2, "u5"), claim_lost("bob", 2, 3, "bob:1")]}
        self.assertEqual(logfold.fold_run(self.G, logs).lost, [])

    def test_a_claim_lost_line_of_someone_else_leaves_it_lost(self):
        logs = {"ann": [joined("ann"), claimed("ann", 1, 1, "u5"), claim_lost("ann", 2, 3, "bob:1")],
                "bob": [joined("bob"), claimed("bob", 1, 2, "u5")]}
        self.assertEqual([x["id"] for x in logfold.fold_run(self.G, logs).lost], ["bob:1"])

    def test_a_claim_from_the_current_owner_applies(self):
        logs = {"ann": [joined("ann"), claimed("ann", 1, 1, "u5")],
                "bob": [joined("bob"), claimed("bob", 1, 2, "u5", before="ann")]}
        result = logfold.fold_run(self.G, logs)
        self.assertEqual(milestone(result.state, "u5")["owner"], "bob")
        self.assertEqual(result.lost, [])

    def test_a_re_claim_by_the_owner_applies(self):
        logs = {"ann": [joined("ann"), claimed("ann", 1, 1, "u5"), claimed("ann", 2, 2, "u5")]}
        result = logfold.fold_run(self.G, logs)
        self.assertEqual((milestone(result.state, "u5")["owner"], result.lost), ("ann", []))

    def test_an_empty_owner_counts_as_nobody(self):
        result = logfold.fold_run(genesis({"id": "M5", "uid": "u5", "owner": ""}),
                                  {"bob": [joined("bob"), claimed("bob", 1, 1, "u5")]})
        self.assertEqual((milestone(result.state, "u5")["owner"], result.lost), ("bob", []))

    def test_a_given_line_always_applies(self):
        logs = {"ann": [joined("ann"), claimed("ann", 1, 1, "u5")], "bob": [joined("bob"), given("bob", 1, 2, "u5", "cat")]}
        self.assertEqual(milestone(logfold.fold_run(self.G, logs).state, "u5")["owner"], "cat")


class Agreement(unittest.TestCase):
    def test_the_result_is_equal_for_every_permutation_of_the_input_logs(self):
        logs = {"ann": [joined("ann"), added("ann", 1, 1, "M4", "ua"), claimed("ann", 2, 4, "u5")],
                "bob": [joined("bob"), added("bob", 1, 2, "M4", "ub"), claimed("bob", 2, 5, "u5")],
                "cat": [joined("cat"), wrote("cat", 1, 3, "ub", "Bob's"), added("cat", 2, 6, "M4", "uc")]}
        g = genesis({"id": "M5", "uid": "u5"})
        first = logfold.fold_run(g, logs)
        for people in itertools.permutations(logs):
            with self.subTest(order=people):
                result = logfold.fold_run(g, {person: logs[person] for person in people})
                self.assertEqual((result.state, result.relabelled, result.lost),
                                 (first.state, first.relabelled, first.lost))


if __name__ == "__main__":
    unittest.main()
