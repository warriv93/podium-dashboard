"""Tests for the cutover: a run that synced podium.json becomes log-synced on its first sync by a machine that folds
logs, between real clones and a bare remote."""
import contextlib
import hashlib
import io
import json
import os
import posixpath
import sys
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import commands, cutover, legacy, sync  # noqa: E402
from podium_dashboard.files import records  # noqa: E402
from podium_dashboard.logfold import comparable, fold_run  # noqa: E402
from podium_dashboard.state import Podium  # noqa: E402
from tests.test_sync import DATA, REF, SyncCase, git  # noqa: E402

DATA_WITH_M9 = {**DATA, "epics": [{"id": "e", "milestones": [{"id": "M9", "status": "todo", "phase": "plan", "stories": []}]}]}


class Cutover(SyncCase):
    def person(self, name, person):
        os.environ["PODIUM_ME"] = person
        return self.as_(person, self.machine(name))

    def legacy_pair(self):
        """Two clones that synced podium.json before either folds logs."""
        return self.person("a", "ann"), self.person("b", "bob")

    def cut_over(self, p):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            sync.cmd_sync(p, ["cutover"])
        return out.getvalue()

    def rel(self, p, name):
        return posixpath.join(posixpath.dirname(sync.podium_json(p)), "log", name)

    def remote_json(self, p, name):
        return json.loads(self.remote_file(self.rel(p, name)))

    def state(self, p):
        return comparable(p.read())

    def add_milestone(self, p, mid):
        p.data["epics"][0]["milestones"].append({"id": mid, "status": "todo", "phase": "plan", "stories": []})
        p.save()

    def test_first_sync_writes_genesis_from_the_merged_state_with_uids_and_a_joined_line(self):
        a, b = self.legacy_pair()
        self.set_status(b, "M1", "done")
        self.assertRegex(sync.save(b), r"^SAVED ")
        legacy_tip = self.remote_tip()
        self.set_status(a, "M2", "working")

        self.assertRegex(self.cut_over(a), r"^SAVED ")

        genesis = self.remote_json(a, "genesis.json")
        state = genesis["state"]
        self.assertEqual([(m["id"], m["status"], m["uid"]) for m in state["epics"][0]["milestones"]],
                         [("M1", "done", "e/M1"), ("M2", "working", "e/M2")])
        canonical = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        self.assertEqual(genesis["id"], hashlib.sha256(canonical).hexdigest()[:16])
        self.assertEqual((genesis["from"], genesis["by"]), (legacy_tip, "ann"))
        self.assertEqual(self.state(a), state)
        joined = records(self.remote_file(self.rel(a, "ann.jsonl")).encode())[-1]
        self.assertEqual((joined["type"], joined["genesis"], joined["ops"]), ("joined", genesis["id"], []))
        self.assertIn(legacy.TRAILER, git("--git-dir", self.bare, "log", "-1", "--format=%B", REF))

    def test_the_pushed_logs_never_carry_this_machines_sync_keys(self):
        a, b = self.legacy_pair()
        self.set_status(a, "M1", "done")
        self.assertRegex(self.cut_over(a), r"^SAVED ")
        a.data["sync"]["include"] = ["marker-only-this-machine/**"]
        a.save()
        self.set_status(a, "M2", "working")
        self.assertRegex(sync.save(a), r"^SAVED ")

        pushed = self.remote_file(self.rel(a, "ann.jsonl"))
        self.assertNotIn("marker-only-this-machine", pushed)
        self.assertNotIn(self.bare, pushed)
        self.assertNotIn('"enabled"', pushed)
        with open(a.oplog.path("ann") + ".before-log-sync") as f:
            self.assertIn('"enabled"', f.read())

    def test_a_log_synced_run_meeting_a_legacy_ref_keeps_its_log(self):
        self.person("a", "ann")
        os.environ["PODIUM_ME"] = "cy"
        c = self.as_("cy", self.run_in(self.clone("c"), DATA_WITH_M9))
        cutover.start(c, None)
        c.milestone("M9")["status"] = "working"
        c.save()
        lines = c.oplog.lines("cy")

        self.assertRegex(sync.pull(c), r"^PULLED ")

        self.assertEqual(c.oplog.lines("cy")[:len(lines)], lines)

    def test_a_pull_the_watcher_keeps_changes_nothing(self):
        a, b = self.legacy_pair()
        self.assertRegex(self.cut_over(a), r"^SAVED ")
        self.assertRegex(sync.pull(b), r"^PULLED ")
        replaced = {**b.oplog.genesis(), "id": "another"}
        self.push_tree({**{rel: self.remote_file(rel) for rel in self.remote_files()},
                        self.rel(a, "genesis.json"): json.dumps(replaced)}, f"podium: save\n\n{legacy.TRAILER}")
        before = b.oplog.genesis()

        with unittest.mock.patch.object(sync, "watcher_running", return_value=True):
            self.assertRegex(sync.pull(b), r"^KEPT ")

        self.assertEqual(b.oplog.genesis(), before)

    def test_a_second_checkout_of_mine_keeps_my_earlier_lines(self):
        a, _ = self.legacy_pair()
        self.assertRegex(self.cut_over(a), r"^SAVED ")
        self.set_status(a, "M2", "working")
        self.assertRegex(sync.save(a), r"^SAVED ")
        mine = [x["id"] for x in a.oplog.lines("ann")]

        again = self.person("again", "ann")

        self.assertLessEqual(set(mine), {x["id"] for x in again.oplog.lines("ann")})

    def test_second_clone_joins_with_exactly_its_unsaved_changes(self):
        a, b = self.legacy_pair()
        self.set_status(b, "M2", "working")
        self.add_milestone(b, "M3")
        self.set_status(a, "M1", "done")
        self.assertRegex(self.cut_over(a), r"^SAVED ")
        genesis = self.remote_json(a, "genesis.json")
        a.milestone("M1")["phase"] = "verify"
        a.save()
        self.assertRegex(sync.save(a), r"^SAVED ")

        self.assertRegex(sync.save(b), r"^SAVED ")

        joined = [x for x in b.oplog.lines("bob") if x.get("type") == "joined"]
        self.assertEqual([x["genesis"] for x in joined], [genesis["id"]])
        added = next(m for m in b.read()["epics"][0]["milestones"] if m["id"] == "M3")
        self.assertNotIn(added["uid"], {"e/M3", None})
        self.assertEqual([(op["path"][3:], op["op"]) for op in joined[0]["ops"]],
                         [([{"uid": "e/M2"}, "status"], "="), ([{"uid": added["uid"]}], "=")])
        self.assertEqual(comparable(fold_run(genesis, b.oplog.everyone()).state), self.state(b))
        self.assertRegex(sync.pull(a), r"^PULLED ")
        self.assertEqual(self.state(a), self.state(b))

    def test_a_cutover_race_takes_the_refs_genesis_and_loses_nothing(self):
        a, b = self.legacy_pair()
        self.set_status(a, "M1", "done")
        self.set_status(b, "M2", "working")
        push, raced = sync.Git.push, []

        def ann_pushes_first(g, sha):
            if not raced:
                raced.append(sha)
                self.assertRegex(self.cut_over(a), r"^SAVED ")
            return push(g, sha)

        with unittest.mock.patch.object(sync.Git, "push", autospec=True, side_effect=ann_pushes_first):
            self.assertRegex(self.cut_over(b), r"^SAVED ")

        genesis = self.remote_json(b, "genesis.json")
        self.assertEqual(genesis["by"], "ann")
        self.assertEqual(b.oplog.genesis(), genesis)
        joined = [x["genesis"] for x in b.oplog.lines("bob") if x.get("type") == "joined"]
        self.assertEqual((len(joined), joined[-1]), (2, genesis["id"]))
        self.assertRegex(sync.pull(a), r"^PULLED ")
        self.assertEqual([(m["id"], m["status"]) for m in self.state(a)["epics"][0]["milestones"]],
                         [("M1", "done"), ("M2", "working")])
        self.assertEqual(self.state(a), self.state(b))

    def test_a_legacy_run_stays_legacy_across_saves_and_pulls(self):
        a, b = self.legacy_pair()
        self.set_status(a, "M1", "done")
        self.assertRegex(sync.save(a), r"^SAVED ")
        self.assertRegex(sync.pull(b), r"^PULLED ")
        self.set_status(b, "M2", "working")
        self.assertRegex(sync.save(b), r"^SAVED ")
        self.assertRegex(sync.pull(a), r"^PULLED ")

        self.assertEqual((a.log_synced(), b.log_synced()), (False, False))
        self.assertFalse([f for f in self.remote_files() if "/log/" in f or f.startswith("log/")])
        self.assertEqual([(m["id"], m["status"]) for m in a.read()["epics"][0]["milestones"]],
                         [("M1", "done"), ("M2", "working")])

    def test_after_the_cutover_the_next_save_is_log_synced(self):
        a, b = self.legacy_pair()
        self.assertRegex(self.cut_over(a), r"^SAVED ")
        self.set_status(a, "M2", "working")

        self.assertRegex(sync.save(a), r"^SAVED ")

        last = records(self.remote_file(self.rel(a, "ann.jsonl")).encode())[-1]
        self.assertIn((["epics", {"id": "e"}, "milestones", {"uid": "e/M2"}, "status"], "working"),
                      [(op["path"], op.get("value")) for op in last["ops"]])
        self.assertIn(legacy.TRAILER, git("--git-dir", self.bare, "log", "-1", "--format=%B", REF))

    def test_a_colleague_pulling_a_cut_over_run_follows_it(self):
        a, b = self.legacy_pair()
        self.set_status(a, "M1", "done")
        self.assertRegex(self.cut_over(a), r"^SAVED ")

        self.assertRegex(sync.pull(b), r"^PULLED ")

        self.assertTrue(b.log_synced())
        self.assertEqual(b.oplog.genesis(), self.remote_json(a, "genesis.json"))
        self.assertEqual(self.state(b), self.state(a))

    def test_a_fresh_run_is_log_synced_from_its_first_save(self):
        run = os.path.join(self.clone("fresh"), ".deep-plan")
        p = Podium(run)
        with contextlib.redirect_stdout(io.StringIO()):
            commands.cmd_init(p, ["--name", "o", "--command", "/o", "--extension", "o.py"])
        p.data["sync"] = {"enabled": True, "ref": REF}
        p.save()

        self.assertRegex(sync.save(p), r"^SAVED ")

        self.assertTrue(p.log_synced())
        self.assertEqual(self.remote_json(p, "genesis.json"), p.oplog.genesis())

    def test_two_people_writing_their_own_entry_at_once_keep_both(self):
        a, b = self.legacy_pair()
        self.assertRegex(self.cut_over(a), r"^SAVED ")
        self.assertRegex(sync.pull(b), r"^PULLED ")
        for p, mid in ((a, "M1"), (b, "M2")):
            p.data.setdefault("people", {})[p.me] = {"active": {"milestone": mid}}
            p.save()

        self.assertRegex(sync.save(a), r"^SAVED ")
        self.assertRegex(sync.save(b), r"^SAVED ")
        self.assertRegex(sync.pull(a), r"^PULLED ")

        people = {"ann": {"active": {"milestone": "M1"}}, "bob": {"active": {"milestone": "M2"}}}
        self.assertEqual((a.read()["people"], b.read()["people"]), (people, people))


if __name__ == "__main__":
    unittest.main()
