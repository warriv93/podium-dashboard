"""Tests for a log-synced run's exchange: every person's log travels, and every pull rebuilds podium.json from them."""
import contextlib
import copy
import io
import json
import os
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import legacy, logfold, logsync, renumber, sync  # noqa: E402
from podium_dashboard.files import records  # noqa: E402
from podium_dashboard.oplog import OpLog, stamp  # noqa: E402
from tests.test_sync import DATA, REF, SyncCase, git  # noqa: E402

GENESIS_ID = "g1"


def with_uids(data):
    out = copy.deepcopy(data)
    for epic in out["epics"]:
        for m in epic["milestones"]:
            m["uid"] = f"{epic['id']}/{m['id']}"
    return out


STATE = with_uids(DATA)
GENESIS = {"v": 1, "id": GENESIS_ID, "state": logfold.comparable(STATE)}


def line(person, seq, second, **fields):
    return {"v": 1, "id": f"{person}:{seq}", "hlc": f"2026-12-08T10:00:{second:02d}.000000+00:00", "by": person,
            "type": "set", "ops": [], **fields}


def jsonl(*lines):
    return b"".join(json.dumps(x).encode() + b"\n" for x in lines)


class LogSynced(SyncCase):
    def setUp(self):
        super().setUp()
        absorb = unittest.mock.patch.object(legacy, "absorb")
        absorb.start()
        self.addCleanup(absorb.stop)

    def joined(self, name, person, extension=None):
        """A clone of the run holding the genesis and `person`'s `joined` line naming it."""
        data = copy.deepcopy(STATE)
        if extension:
            data["orchestrator"] = {"extension": extension}
        p = self.as_(person, self.run_in(self.clone(name), data))
        p.oplog.write_genesis(GENESIS)
        with open(p.oplog.path(person), "wb") as f:
            f.write(OpLog.encode(person, 1, "joined", stamp(p.oplog.next_hlc()), genesis=GENESIS_ID, ops=[]))
        return p

    def ann_and_bob(self, bob_extension=None):
        a = self.joined("a", "ann")
        self.assertRegex(sync.save(a), r"^SAVED ")
        b = self.joined("b", "bob", bob_extension)
        self.assertRegex(self.pull(b), r"^PULLED ")
        return a, b

    def pull(self, p):
        os.environ["PODIUM_ME"] = p.me
        return sync.pull(p)

    def save(self, p):
        os.environ["PODIUM_ME"] = p.me
        return sync.save(p)

    def change(self, p, mid, **fields):
        p.refresh()
        p.milestone(mid).update(fields)
        p.save()

    def on_disk(self, p):
        with open(p.path, "rb") as f:
            return f.read()

    def assert_the_fold_of_its_logs(self, p):
        data = logfold.comparable(json.loads(self.on_disk(p)))
        if data.get("orchestrator") == {}:
            data.pop("orchestrator")
        self.assertEqual(data, json.loads(logsync.projection(p.oplog.genesis(), p.oplog.everyone())))

    def remote_copies(self, *runs):
        return [n for p in runs for _, _, names in os.walk(p.root) for n in names if n.endswith(".remote")]


class Exchange(LogSynced):
    def test_pull_brings_the_other_log_and_refolds_with_my_keys_kept(self):
        a, b = self.ann_and_bob(bob_extension="ext.py")
        self.change(a, "M2", status="working")
        self.assertRegex(self.save(a), r"^SAVED ")
        self.assertRegex(self.pull(b), r"^PULLED ")
        self.assertEqual(b.oplog.lines("ann"), a.oplog.lines("ann"))
        self.assert_the_fold_of_its_logs(b)
        data = json.loads(self.on_disk(b))
        self.assertEqual(b.milestone("M2")["status"], "working")
        self.assertEqual(data["sync"], {"enabled": True, "ref": REF})
        self.assertEqual(data["orchestrator"], {"extension": "ext.py"})
        self.assertIn("podium/podium.json", b.rewritten)
        self.assertNotIn("pulled", [x["type"] for x in b.oplog.lines("bob")])

    def test_a_joining_machine_takes_the_extension_the_ref_carries(self):
        a = self.joined("a", "ann", extension="ext.py")
        self.assertRegex(sync.save(a), r"^SAVED ")
        b = self.joined("b", "bob")

        self.assertRegex(self.pull(b), r"^PULLED ")

        self.assertEqual(json.loads(self.on_disk(b))["orchestrator"], {"extension": "ext.py"})

    def test_a_document_both_changed_keeps_its_needs_you_line_after_the_refold(self):
        a, b = self.ann_and_bob()
        self.write(os.path.join(a.root, "notes.md"), "ann's\n")
        self.assertRegex(self.save(a), r"^SAVED ")
        self.write(os.path.join(b.root, "notes.md"), "bob's\n")

        self.assertRegex(self.pull(b), r"^PULLED ")

        self.assertEqual(self.remote_copies(b), ["notes.md.remote"])
        self.assertIn("notes.md", b.needs_you()["reason"])
        self.assert_the_fold_of_its_logs(b)

    def test_both_change_one_field_offline_and_end_equal_with_the_later_write(self):
        a, b = self.ann_and_bob()
        self.change(a, "M1", status="done")
        self.change(b, "M1", status="review")
        self.assertRegex(self.save(a), r"^SAVED ")
        self.assertRegex(self.save(b), r"^SAVED ")
        self.assertRegex(self.pull(a), r"^PULLED ")
        self.assertEqual(logfold.comparable(json.loads(self.on_disk(a))),
                         logfold.comparable(json.loads(self.on_disk(b))))
        self.assertEqual(a.milestone("M1")["status"], "review")
        self.assertEqual(self.remote_copies(a, b), [])

    def test_every_commit_carries_the_projection_of_its_logs_and_says_it_is_log_synced(self):
        a, b = self.ann_and_bob()
        self.change(a, "M1", status="done")
        self.change(b, "M2", status="working")
        self.save(a)
        self.save(b)
        for sha in git("--git-dir", self.bare, "rev-list", REF).split():
            files = git("--git-dir", self.bare, "ls-tree", "-r", "--name-only", sha).split()
            show = lambda rel: git("--git-dir", self.bare, "show", f"{sha}:{rel}").encode()
            logs = {os.path.basename(rel)[:-len(".jsonl")]: records(show(rel)) for rel in files if rel.endswith(".jsonl")}
            self.assertEqual(show("podium/podium.json"),
                             logsync.projection(json.loads(show("podium/log/genesis.json")), logs))
            self.assertIn(legacy.TRAILER, git("--git-dir", self.bare, "log", "-1", "--format=%B", sha))


class Merge(unittest.TestCase):
    def test_merge_log_keeps_both_sides_lines_once_each_in_seq_order(self):
        one, two, three = line("ann", 1, 1), line("ann", 2, 2), line("ann", 3, 3)
        self.assertEqual(logsync.merge_log(jsonl(one, three), jsonl(one, two)), jsonl(one, two, three))

    def test_one_persons_log_forked_on_two_machines_keeps_both_branches_and_continues_past_them(self):
        one, here, there = line("ann", 1, 1), line("ann", 2, 3), line("ann", 2, 2)
        merged = logsync.merge_log(jsonl(one, here), jsonl(one, there))
        self.assertEqual(merged, jsonl(one, there, here))
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "ann.jsonl"), "wb") as f:
                f.write(merged)
            OpLog(folder).write("ann", "set", ops=[])
            self.assertEqual(OpLog(folder).lines("ann")[-1]["id"], "ann:3")


class Claims(LogSynced):
    def claim(self, p, mid):
        p.refresh()
        p.milestone(mid)["owner"] = p.me
        p.change("claimed", kind="milestone", item=mid, owner=p.me)
        p.save()

    def test_a_lost_claim_is_told_once(self):
        a, b = self.ann_and_bob()
        self.claim(a, "M2")
        self.assertRegex(self.save(a), r"^SAVED ")
        self.claim(b, "M2")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertRegex(self.pull(b), r"^PULLED ")
        self.assertEqual(out.getvalue(), "CLAIM LOST M2@e to ann\n")
        self.assertEqual(b.milestone("M2")["owner"], "ann")
        self.assertIn("M2@e", b.needs_you()["reason"])
        lines = b.oplog.lines("bob")
        claimed = [x["id"] for x in lines if x["type"] == "claimed"]
        self.assertEqual([x["line"] for x in lines if x["type"] == "claim-lost"], claimed)
        self.change(a, "M1", status="done")
        self.assertRegex(self.save(a), r"^SAVED ")
        again = io.StringIO()
        with contextlib.redirect_stdout(again):
            self.assertRegex(self.pull(b), r"^PULLED ")
        self.assertEqual(again.getvalue(), "")


class Relabels(LogSynced):
    def add_with_story_file(self, p, mid, text):
        p.refresh()
        p.data["epics"][0]["milestones"].append({"id": mid, "status": "todo", "phase": "plan", "stories": []})
        p.save()
        os.makedirs(os.path.join(p.dir, "stories", mid), exist_ok=True)
        with open(os.path.join(p.dir, "stories", mid, "S1.md"), "w") as f:
            f.write(text)

    def files(self, p):
        found = {}
        for folder, _, names in os.walk(p.root):
            if "/.git" not in folder + "/":
                for name in names:
                    with open(os.path.join(folder, name), "rb") as f:
                        found[os.path.relpath(os.path.join(folder, name), p.root)] = f.read()
        return found

    def test_my_relabelled_milestone_moves_before_the_others_files_arrive(self):
        a, b = self.ann_and_bob()
        self.add_with_story_file(a, "M3", "ann's")
        self.assertRegex(self.save(a), r"^SAVED ")
        self.add_with_story_file(b, "M3", "bob's")

        self.assertRegex(self.pull(b), r"^PULLED ")

        stories = os.path.join(b.dir, "stories")
        with open(os.path.join(stories, "M3", "S1.md")) as f, open(os.path.join(stories, "M4", "S1.md")) as g:
            self.assertEqual((f.read(), g.read()), ("ann's", "bob's"))
        self.assertEqual([x for x in self.files(b) if x.endswith(".remote")], [])
        self.assertIn("M3 is now M4: ann added M3 first", b.needs_you()["reason"])
        self.assertRegex(self.save(b), r"^SAVED ")
        self.assertRegex(self.pull(a), r"^(PULLED|UP-TO-DATE)")
        with open(os.path.join(a.dir, "stories", "M3", "S1.md")) as f:
            self.assertEqual(f.read(), "ann's")

    def test_a_live_relabel_fails_the_pull_and_changes_nothing_here(self):
        a, b = self.ann_and_bob()
        self.add_with_story_file(a, "M3", "ann's")
        self.assertRegex(self.save(a), r"^SAVED ")
        self.add_with_story_file(b, "M3", "bob's")
        with open(os.path.join(b.dir, "stories", "M3", "S1.progress"), "w") as f:
            f.write("STARTED\n")
        before = self.files(b)

        self.assertEqual(self.pull(b), "FAILED M3 clashes with ann's M3 but M3 has a story in progress:"
                                       f" {os.path.relpath(os.path.join(b.dir, 'stories', 'M3', 'S1.progress'), b.root)}:"
                                       " run podium renumber M3@e once it is free")
        self.assertEqual(self.files(b), before)

if __name__ == "__main__":
    unittest.main()
