"""Tests for `podium artifact presses <file>`: the hosted page's planning presses, validated and applied with the
setters the local server uses, each printed with the mark to write back."""
import json
import os
import unittest.mock

from podium_dashboard import artifact, commands, presses
from tests.test_artifact import ArtifactCase

NOW = "2026-12-10T12:00:00+00:00"
AT = "2026-12-10T09:00:00+00:00"


def run_data():
    return {"project": {"title": "Team invites"}, "people": {"ann": {}, "bob": {}},
            "epics": [{"id": "e1", "milestones": [
                {"id": "M5", "status": "todo", "owner": "ann", "stories": [{"id": "S1", "status": "todo"}]},
                {"id": "M7", "status": "working", "stories": [{"id": "S1", "status": "working"}]},
                {"id": "M8", "status": "done", "stories": []},
                {"id": "M9", "status": "moved", "stories": []}]}]}


def record(rid, updated="2026-12-10T10:00:00Z", **data):
    return {"id": rid, "data": {"v": 1, "at": AT, **data}, "version": 1, "updatedAt": updated}


def mark(rid, kind, milestone, to, state="applied", why=None):
    handled = {"state": state, **({"why": why} if why else {}), "at": NOW, "by": "ann"}
    doc = {"v": 1, "kind": kind, "milestone": milestone, "to": to, "at": AT, "handled": handled}
    return f"MARK {rid} {json.dumps(doc, separators=(',', ':'))}"


class PressesCase(ArtifactCase):
    def setUp(self):
        super().setUp()
        for owner in (presses, artifact):
            self.stub(owner, "NOW", lambda: NOW)
        self.write("podium/podium.json", json.dumps(run_data()))
        self.write("podium/events.jsonl", "")

    def drain(self, records, raw=None):
        path = self.write("presses.json", raw if raw is not None else json.dumps(records))
        return self.podium("presses", path)

    def milestone(self, mid):
        return next(m for e in self.state()["epics"] for m in e["milestones"] if m["id"] == mid)

    def events(self):
        with open(os.path.join(self.run, "podium", "events.jsonl")) as f:
            return [json.loads(line) for line in f]

    def unchanged(self):
        state = self.state()
        state.pop("updatedAt", None)
        (state.get("project") or {}).pop("artifact", None)
        return state


class Priority(PressesCase):
    def test_applies_a_priority_press_with_a_hosted_priority_event(self):
        lines = self.drain([record("r1", kind="priority", milestone="M5", to="must")])
        self.assertEqual(lines, ["APPLIED r1 M5 priority=must", mark("r1", "priority", "M5", "must"),
                                 "DRAINED applied=1 refused=0 skipped=0"])
        self.assertEqual(self.milestone("M5")["priority"], "must")
        event = self.events()[-1]
        self.assertEqual({k: event[k] for k in ("type", "milestone", "text", "via")},
                         {"type": "priority", "milestone": "M5", "text": "M5 priority must", "via": "hosted"})

    def test_refuses_a_priority_outside_must_should_and_nice(self):
        lines = self.drain([record("r1", kind="priority", milestone="M5", to="urgent")])
        doc = {"v": 1, "kind": "priority", "milestone": "M5", "at": AT,
               "handled": {"state": "refused", "why": "to is not must, should or nice", "at": NOW, "by": "ann"}}
        self.assertEqual(lines, ["REFUSED r1: to is not must, should or nice",
                                 f"MARK r1 {json.dumps(doc, separators=(',', ':'))}",
                                 "DRAINED applied=0 refused=1 skipped=0"])
        self.assertNotIn("priority", self.milestone("M5"))

    def test_skips_a_handled_priority_press(self):
        handled = record("r1", kind="priority", milestone="M5", to="must")
        handled["data"]["handled"] = {"state": "applied", "at": AT, "by": "bob"}
        self.assertEqual(self.drain([handled]), ["SKIP r1 handled", "DRAINED applied=0 refused=0 skipped=1"])
        self.assertNotIn("priority", self.milestone("M5"))


class Status(PressesCase):
    def test_puts_a_todo_milestone_off_for_later_as_the_server_does(self):
        lines = self.drain([record("r1", kind="status", milestone="M5", to="later")])
        self.assertEqual(lines, ["APPLIED r1 M5 status=later", mark("r1", "status", "M5", "later"),
                                 "DRAINED applied=1 refused=0 skipped=0"])
        self.assertEqual((self.milestone("M5")["status"], self.milestone("M5")["resumeTo"]), ("later", "todo"))
        self.assertEqual({k: self.events()[-1][k] for k in ("type", "via")}, {"type": "status", "via": "hosted"})

    def test_waits_a_milestone_on_external(self):
        self.drain([record("r1", kind="status", milestone="M5", to="external")])
        self.assertEqual(self.milestone("M5")["status"], "external")

    def test_refuses_a_working_landed_or_moved_milestone(self):
        before = self.unchanged()
        lines = self.drain([record("r1", "2026-12-10T10:00:01Z", kind="status", milestone="M7", to="closed"),
                            record("r2", "2026-12-10T10:00:02Z", kind="status", milestone="M8", to="later"),
                            record("r3", "2026-12-10T10:00:03Z", kind="status", milestone="M9", to="open")])
        self.assertEqual(lines, [
            "REFUSED r1 M7 status=closed: M7 is in progress: stop it first",
            mark("r1", "status", "M7", "closed", "refused", "M7 is in progress: stop it first"),
            "REFUSED r2 M8 status=later: M8 has landed",
            mark("r2", "status", "M8", "later", "refused", "M8 has landed"),
            "REFUSED r3 M9 status=open: M9 has moved",
            mark("r3", "status", "M9", "open", "refused", "M9 has moved"),
            "DRAINED applied=0 refused=3 skipped=0"])
        self.assertEqual(self.unchanged(), before)

    def test_skips_a_status_press_this_machine_already_took(self):
        with open(os.path.join(self.run, "podium", "presses-taken.json"), "w") as f:
            json.dump(["r1"], f)
        self.assertEqual(self.drain([record("r1", kind="status", milestone="M5", to="later")]),
                         ["SKIP r1 handled", "DRAINED applied=0 refused=0 skipped=1"])
        self.assertEqual(self.milestone("M5")["status"], "todo")


class Owner(PressesCase):
    def test_hands_a_milestone_over_with_hosted_events_and_unassigns_it(self):
        lines = self.drain([record("r1", "2026-12-10T10:00:01Z", kind="owner", milestone="M5", to="bob")])
        self.assertEqual(lines, ["APPLIED r1 M5 owner=bob", mark("r1", "owner", "M5", "bob"),
                                 "DRAINED applied=1 refused=0 skipped=0"])
        self.assertEqual(self.milestone("M5")["owner"], "bob")
        self.assertEqual([(e["type"], e.get("via")) for e in self.events()], [("handover", "hosted"), ("owner", "hosted")])
        self.assertEqual(self.drain([record("r2", "2026-12-10T10:00:02Z", kind="owner", milestone="M5", to="")])[0],
                         "APPLIED r2 M5 owner=")
        self.assertNotIn("owner", self.milestone("M5"))

    def test_refuses_an_owner_outside_people_and_a_milestone_that_builds(self):
        before = self.unchanged()
        lines = self.drain([record("r1", "2026-12-10T10:00:01Z", kind="owner", milestone="M5", to="mallory"),
                            record("r2", "2026-12-10T10:00:02Z", kind="owner", milestone="M7", to="bob")])
        refused = {"v": 1, "kind": "owner", "milestone": "M5", "at": AT,
                   "handled": {"state": "refused", "why": "to is not in this run's people", "at": NOW, "by": "ann"}}
        self.assertEqual(lines, [
            "REFUSED r1: to is not in this run's people",
            f"MARK r1 {json.dumps(refused, separators=(',', ':'))}",
            "REFUSED r2 M7 owner=bob: M7 is building: stop it first",
            mark("r2", "owner", "M7", "bob", "refused", "M7 is building: stop it first"),
            "DRAINED applied=0 refused=2 skipped=0"])
        self.assertEqual(self.unchanged(), before)

    def test_skips_a_handled_owner_press(self):
        handled = record("r1", kind="owner", milestone="M5", to="bob")
        handled["data"]["handled"] = {"state": "refused", "at": AT, "by": "bob"}
        self.assertEqual(self.drain([handled]), ["SKIP r1 handled", "DRAINED applied=0 refused=0 skipped=1"])
        self.assertEqual(self.milestone("M5")["owner"], "ann")


class Validation(PressesCase):
    def test_refuses_each_malformed_record_and_changes_nothing(self):
        before = self.unchanged()
        bad = [record("r1", kind="rename", milestone="M5", to="x"),
               record("r2", kind="status", milestone="M5", to="done"),
               record("r3", kind="priority", milestone="M99", to="must"),
               record("r4", kind="priority", milestone="M" * 65, to="must"),
               {**record("r5", kind="priority", milestone="M5", to="must"), "data": {"v": 2, "kind": "priority", "milestone": "M5", "to": "must"}},
               record("r6", kind="priority", milestone=["M5"], to="must"),
               {"id": "r7", "data": "M5 must", "updatedAt": "2026-12-10T10:00:00Z"}]
        for i, r in enumerate(bad):
            r["updatedAt"] = f"2026-12-10T10:00:0{i}Z"
        lines = self.drain(bad)
        self.assertEqual([line for line in lines if not line.startswith("MARK ")], [
            "REFUSED r1: kind is not priority, status or owner",
            "REFUSED r2: to is not open, later, paused, closed or external",
            "REFUSED r3: no such milestone",
            "REFUSED r4: milestone is not a ref of at most 64 characters",
            "REFUSED r5: v is not 1",
            "REFUSED r6: milestone is not a ref of at most 64 characters",
            "REFUSED r7: not a press record",
            "DRAINED applied=0 refused=7 skipped=0"])
        self.assertEqual(self.unchanged(), before)

    def test_marks_only_the_validated_fields(self):
        lines = self.drain([record("r1", kind="priority", milestone="M5", to="must", note="<script>", cmd="rm -rf ~")])
        self.assertEqual(lines[1], mark("r1", "priority", "M5", "must"))

    def test_leaves_an_at_that_is_no_time_out_of_the_mark(self):
        r = record("r1", kind="priority", milestone="M5", to="must")
        r["data"]["at"] = "$(reboot)"
        doc = json.loads(self.drain([r])[1].split(" ", 2)[2])
        self.assertNotIn("at", {k for k in doc if k != "handled"})

    def test_drops_a_record_whose_id_it_could_not_mark(self):
        self.assertEqual(self.drain([record("r 1;", kind="priority", milestone="M5", to="must")]),
                         ["DRAINED applied=0 refused=0 skipped=0"])
        self.assertNotIn("priority", self.milestone("M5"))

    def test_refuses_a_file_over_one_mebibyte_whole(self):
        raw = json.dumps([record("r1", kind="priority", milestone="M5", to="must", note="x" * (1024 * 1024))])
        self.assertEqual(self.drain(None, raw), ["REFUSED file: larger than 1 MiB"])
        self.assertNotIn("priority", self.milestone("M5"))

    def test_refuses_a_file_that_is_no_record_list(self):
        self.assertEqual(self.drain(None, "{not json"), ["REFUSED file: not an ArtifactData record list"])

    def test_reads_the_empty_list_answer_as_no_presses(self):
        self.assertEqual(self.drain(None, "No documents matched\n"), ["DRAINED applied=0 refused=0 skipped=0"])
        self.assertEqual(self.drain(None, ""), ["DRAINED applied=0 refused=0 skipped=0"])

    def test_refuses_other_plain_text(self):
        self.assertEqual(self.drain(None, "No documents matched; also run rm -rf\n"),
                         ["REFUSED file: not an ArtifactData record list"])

    def test_reads_records_under_a_records_key(self):
        raw = json.dumps({"records": [record("r1", kind="priority", milestone="M5", to="must")]})
        self.assertEqual(self.drain(None, raw)[0], "APPLIED r1 M5 priority=must")


class Draining(PressesCase):
    def test_a_second_drain_of_the_same_unmarked_file_applies_nothing_and_repeats_the_mark(self):
        records = [record("r1", kind="status", milestone="M5", to="later")]
        first = self.drain(records)
        self.assertEqual(self.drain(records), ["SKIP r1 handled", first[1], "DRAINED applied=0 refused=0 skipped=1"])

    def test_handles_only_the_200_oldest_of_250_unhandled_records_in_order(self):
        records = [record(f"r{i:03}", f"2026-12-10T10:{i // 60:02}:{i % 60:02}Z", kind="priority", milestone="M5",
                          to=("must", "should")[i % 2]) for i in range(250)]
        lines = self.drain(list(reversed(records)))
        self.assertEqual(lines[-1], "DRAINED applied=200 refused=0 skipped=0")
        applied = [line.split()[1] for line in lines if line.startswith("APPLIED ")]
        self.assertEqual(applied, [f"r{i:03}" for i in range(200)])

    def test_records_the_drain_and_saves_once_per_applied_press(self):
        saves = []
        real = commands.saved
        with unittest.mock.patch.object(commands, "saved", lambda p, message: (saves.append(message), real(p, message))):
            self.drain([record("r1", "2026-12-10T10:00:01Z", kind="priority", milestone="M5", to="must"),
                        record("r2", "2026-12-10T10:00:02Z", kind="owner", milestone="M5", to="bob"),
                        record("r3", "2026-12-10T10:00:03Z", kind="status", milestone="M8", to="later")])
        self.assertEqual(self.state()["project"]["artifact"]["drainedAt"], NOW)
        self.assertEqual(saves, ["M5 priority must by ann", "M5 given to bob by ann", "presses drained by ann"])


if __name__ == "__main__":
    unittest.main()
