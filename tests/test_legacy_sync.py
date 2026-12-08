"""Tests for an older podium sharing a log-synced ref: its writes reach log-synced machines as `absorbed` lines."""
import json
import os
import unittest

from podium_dashboard import legacy, logfold, state, sync
from podium_dashboard.state import Podium
from tests.older import Older
from tests.test_sync import DATA, REF, SyncCase

GENESIS = {"v": 1, "id": "g1", "state": state.with_uids(json.loads(json.dumps(DATA)), lambda epic, m: f"u-{m['id']}")}
JOINED_AT = "2026-01-01T00:00:00.000000+00:00"


def joined(person):
    return {"v": 1, "id": f"{person}:1", "at": JOINED_AT, "hlc": JOINED_AT, "by": person, "type": "joined",
            "genesis": GENESIS["id"]}


def m1_done(person):
    return {**joined(person), "id": f"{person}:2", "type": "set",
            "ops": [{"path": ["epics", {"id": "e"}, "milestones", {"uid": "u-M1"}, "status"], "op": "=", "value": "done"}]}


def text(data):
    return json.dumps(data, indent=2) + "\n"


class LegacySync(SyncCase):
    def setUp(self):
        super().setUp()
        self.ann = [joined("ann"), m1_done("ann")]
        self.push_tree({"podium/log/genesis.json": text(GENESIS),
                        "podium/log/ann.jsonl": "".join(json.dumps(line) + "\n" for line in self.ann),
                        "podium/podium.json": text(self.folded())},
                       f"podium: save\n\n{legacy.TRAILER}")

    def log_synced(self, person):
        """A machine of `person` on the shared run: its run dir holds the ref's genesis and its own joined line."""
        os.environ["PODIUM_ME"] = person
        run = os.path.join(self.clone(person), ".deep-plan")
        self.write(os.path.join(run, "podium", "log", "genesis.json"), text(GENESIS))
        self.write(os.path.join(run, "podium", "log", f"{person}.jsonl"), json.dumps(joined(person)) + "\n")
        self.write(os.path.join(run, "podium", "podium.json"),
                   text({**self.folded(), "sync": {"enabled": True, "ref": REF}}))
        p = Podium(run)
        self.assertEqual(p.me, person)
        return p

    def older_run(self):
        """An older podium's run dir after it pulled the ref, and a call running it there."""
        older, run = Older(self), os.path.join(self.clone("older"), ".deep-plan")
        self.write(os.path.join(run, "podium", "podium.json"), text({"sync": {"enabled": True, "ref": REF}}))
        os.environ["PODIUM_ME"] = "olga"
        older.podium(run, "sync", "pull")
        return run, lambda *args: older.podium(run, *args)

    def older_saves(self, *sets, message=None):
        """An older podium pulls the ref, sets each of `sets` and saves; its run dir."""
        run, podium = self.older_run()
        for target, *changes in sets:
            podium("set", target, *changes)
        self.assertRegex(podium("sync", "save", *([message] if message else [])), r"^SAVED ")
        return run

    def absorb(self, p, tip=None):
        g, _ = sync.open_git(p)
        found, _ = g.remote_tip()
        legacy.absorb(p, g, tip or found)

    def absorbed(self, p):
        return [line for line in p.oplog.lines(p.me) if line["type"] == "absorbed"]

    def ref_logs(self):
        return {rel: self.remote_file(rel) for rel in self.remote_files() if "/log/" in rel}

    def ref_state(self):
        return json.loads(self.remote_file("podium/podium.json"))

    def folded(self, *machines):
        logs = {"ann": self.ann, **{p.me: p.oplog.lines(p.me) for p in machines}}
        return logfold.fold_run(GENESIS, logs).state

    def m2(self, data):
        return next(m for m in data["epics"][0]["milestones"] if m["id"] == "M2")

    def test_a_trailerless_tip_becomes_one_absorbed_line(self):
        self.older_saves(("milestone:M2", "status=working"))
        bob = self.log_synced("bob")
        self.absorb(bob)
        self.absorb(bob)
        lines = self.absorbed(bob)
        self.assertEqual([(line["sha"], line["ops"]) for line in lines], [(self.remote_tip(), [
            {"path": ["epics", {"id": "e"}, "milestones", {"uid": "u-M2"}, "status"], "op": "=", "value": "working"}])])
        self.assertEqual(logfold.comparable(self.folded(bob)), logfold.comparable(self.ref_state()))
        self.assertEqual(self.m2(self.folded(bob))["status"], "working")

    def test_two_older_saves_each_bring_only_their_own_change(self):
        run, podium = self.older_run()
        podium("set", "milestone:M2", "status=working")
        self.assertRegex(podium("sync", "save"), r"^SAVED ")
        bob = self.log_synced("bob")
        self.absorb(bob)
        bob.milestone("M2")["status"] = "done"
        bob.save()
        podium("set", "milestone:M2", "phase=build")
        self.assertRegex(podium("sync", "save"), r"^SAVED ")

        self.absorb(bob)

        self.assertEqual([op["path"][-1] for line in self.absorbed(bob) for op in line["ops"]], ["status", "phase"])
        self.assertEqual({k: self.m2(self.folded(bob))[k] for k in ("status", "phase")}, {"status": "done", "phase": "build"})

    def test_an_older_save_putting_a_value_back_is_absorbed(self):
        run, podium = self.older_run()
        podium("set", "milestone:M2", "status=done")
        self.assertRegex(podium("sync", "save"), r"^SAVED ")
        bob = self.log_synced("bob")
        self.absorb(bob)
        podium("set", "milestone:M2", "status=todo")
        self.assertRegex(podium("sync", "save"), r"^SAVED ")

        self.absorb(bob)

        self.assertEqual(self.m2(self.folded(bob))["status"], "todo")

    def test_a_milestone_an_older_client_adds_stays_apart_from_one_i_added_first(self):
        run, podium = self.older_run()
        data = json.loads(self.read(os.path.join(run, "podium", "podium.json")))
        data["epics"][0]["milestones"].append({"id": "M3", "status": "todo", "phase": "plan", "stories": []})
        self.write(os.path.join(run, "podium", "podium.json"), text(data))
        self.assertRegex(podium("sync", "save"), r"^SAVED ")
        bob, cy = self.log_synced("bob"), self.log_synced("cy")
        bob.data["epics"][0]["milestones"].append({"id": "M3", "status": "working", "phase": "plan", "stories": []})
        bob.save()

        self.absorb(bob)
        self.absorb(cy)

        milestones = self.folded(bob, cy)["epics"][0]["milestones"]
        self.assertEqual(sorted((m["id"], m["status"]) for m in milestones if m["id"] in ("M3", "M4")),
                         [("M3", "working"), ("M4", "todo")])
        self.assertEqual([x["ops"] for x in self.absorbed(bob)], [x["ops"] for x in self.absorbed(cy)])

    def test_an_older_message_naming_the_trailer_is_still_absorbed(self):
        self.older_saves(("milestone:M2", "status=working"), message=f"mentions {legacy.TRAILER} in passing")
        bob = self.log_synced("bob")
        self.absorb(bob)
        self.assertEqual(self.m2(self.folded(bob))["status"], "working")

    def test_a_save_over_an_older_tip_with_my_unsaved_lines_leaves_no_remote_copy(self):
        bob = self.log_synced("bob")
        self.assertRegex(sync.pull(bob), r"^PULLED ")
        self.older_saves(("milestone:M2", "status=working"))
        os.environ["PODIUM_ME"] = "bob"
        bob.refresh()
        bob.milestone("M1")["phase"] = "verify"
        bob.save()

        self.assertRegex(sync.save(bob), r"^SAVED ")

        self.assertEqual([n for _, _, names in os.walk(bob.root) for n in names if n.endswith(".remote")], [])
        self.assertEqual(self.m2(bob.read())["status"], "working")

    def test_a_tip_with_the_trailer_absorbs_nothing(self):
        self.push_tree({**self.ref_logs(), "podium/podium.json": text({**self.ref_state(), "needsYou": "x"})},
                       f"podium: save\n\n{legacy.TRAILER}")
        bob = self.log_synced("bob")
        self.absorb(bob)
        self.assertEqual(self.absorbed(bob), [])

    def test_a_trailerless_tip_equal_to_its_fold_absorbs_nothing(self):
        sync_keys = {"enabled": True, "ref": REF, "remote": "origin"}
        self.push_tree({**self.ref_logs(), "podium/podium.json": text(
            {**self.ref_state(), "updatedAt": "2026-12-08T10:00:00+00:00", "sync": sync_keys})}, "podium: save")
        bob = self.log_synced("bob")
        self.absorb(bob)
        self.assertEqual(self.absorbed(bob), [])

    def test_two_machines_absorbing_one_tip_apply_it_once(self):
        self.older_saves(("milestone:M2", "status=working"))
        bob, cy = self.log_synced("bob"), self.log_synced("cy")
        self.absorb(bob)
        cy.milestone("M2")["status"] = "done"
        cy.save()
        self.absorb(cy)
        self.assertEqual(len(self.absorbed(cy)), 1)
        self.assertEqual(self.m2(self.folded(bob, cy))["status"], "done")

    def test_an_older_save_dropping_the_logs_loses_none_of_them(self):
        logged, logs = self.remote_tip(), self.ref_logs()
        bob = self.log_synced("bob")
        for rel, content in logs.items():
            self.write(os.path.join(bob.root, *rel.split("/")), content)
        self.older_saves(("milestone:M2", "status=working"))
        self.assertEqual([rel for rel in self.ref_logs() if rel.endswith(".jsonl")], [])
        g, _ = sync.open_git(bob)
        older, _ = g.remote_tip()
        out, gone = sync.merged(bob, g, logged, logged, older)
        sync.apply(bob, out, gone)
        for rel, content in logs.items():
            self.assertEqual(self.read(os.path.join(bob.root, *rel.split("/"))), content)
        self.assertLessEqual(set(logs), set(sync.synced_files(bob)))


if __name__ == "__main__":
    unittest.main()
