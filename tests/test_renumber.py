"""Tests for `podium renumber` and `podium rm`: a milestone moved to a free id, or taken out of the run, by command."""
import json
import os
import subprocess
import sys
import unittest
import unittest.mock

from podium_dashboard import renumber, state
from tests.test_cli import ROOT, Cli, op_log
from tests.test_sync import REF, SyncCase

HISTORY = '{"at": "2026-01-01T00:00:00+00:00", "type": "status", "milestone": "M4", "status": "todo"}\n'
NEEDS_YOU = "Look at M4 and spec-brief-m4.md before M4@us2 builds"


def two_m4s():
    return {"project": {"title": "T"}, "active": {"epic": "us2", "milestone": "M4@us2"},
            "needsYou": NEEDS_YOU,
            "people": {"moa": {"active": {"epic": "us2", "milestone": "M4@us2"}}},
            "decisions": [{"id": "D1", "affects": ["login", "M4@us2"]}, {"id": "D2", "affects": ["M4@us1"]}],
            "epics": [
                {"id": "us1", "milestones": [
                    {"id": "M4", "title": "Login", "status": "todo", "stories": []},
                    {"id": "M30", "status": "todo", "deps": ["M4"], "stories": []}]},
                {"id": "us2", "milestones": [
                    {"id": "M4", "title": "Logout", "status": "todo", "spec": "spec/m4/spec.md",
                     "artifacts": [{"path": "spec-brief-m4.md"}], "mock": {"path": "mock/m4/index.html"},
                     "stories": [{"id": "S1", "status": "todo", "brief": "podium/stories/M4/S1.md"}]},
                    {"id": "M5", "status": "todo", "deps": ["M4"], "waitsFor": [{"milestone": "M4@us2", "reason": "r"}],
                     "stories": []},
                    {"id": "M6", "status": "moved", "movedTo": "M4@us2", "stories": []},
                    {"id": "M7", "status": "todo", "includes": ["M4@us2"], "stories": []}]}]}


class Repair(Cli):
    def setUp(self):
        super().setUp()
        self.run = self.run_at(os.path.join(self.tmp, "run"), two_m4s())
        self.write("podium/events.jsonl", HISTORY)
        self.write("podium/handoffs.json", json.dumps({"M4/S1": {"at": "t"}, "M30/S2": {"at": "t"}}))
        self.write("podium/stories/M4/S1.md", "Story S1 of M4\n")
        self.write("spec-brief-m4.md", "# M4 brief\n")
        self.write("spec/m4/spec.md", "# M4 spec\n")
        self.write("spec-brief-m40.md", "# M40 brief\n")
        self.write("spec/m40/spec.md", "# M40 spec\n")

    def path(self, rel):
        return os.path.join(self.run, rel)

    def write(self, rel, text):
        os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
        with open(self.path(rel), "w") as f:
            f.write(text)

    def read(self, rel):
        with open(self.path(rel)) as f:
            return f.read()

    def snapshot(self):
        found = {}
        for d, _, files in os.walk(self.run):
            for name in files:
                full = os.path.join(d, name)
                with open(full, "rb") as f:
                    found[os.path.relpath(full, self.run)] = f.read()
        return found

    def milestones(self, epic):
        e = next(e for e in self.state(self.run)["epics"] if e["id"] == epic)
        return {m["id"]: m for m in e["milestones"]}

    def new_events(self):
        return [json.loads(line) for line in self.read("podium/events.jsonl")[len(HISTORY):].splitlines()]

    def renumber(self, *args, code=0):
        return self.podium("--dir", self.run, "renumber", *args, code=code)

    def rm(self, *args, code=0):
        return self.podium("--dir", self.run, "rm", *args, code=code)

    def assert_refused(self, call, why):
        before = self.snapshot()
        self.assertIn(why, call(code=1).stderr)
        self.assertEqual(self.snapshot(), before)


class Renumber(Repair):
    def test_gives_the_named_milestone_the_next_free_id_and_leaves_its_namesake_alone(self):
        self.assertEqual(self.renumber("M4@us2").stdout, "RENUMBERED M4@us2 -> M31 (3 files)\n")
        self.assertEqual(self.milestones("us1")["M4"]["title"], "Login")
        self.assertEqual(self.milestones("us2")["M31"]["title"], "Logout")
        self.assertNotIn("M4", self.milestones("us2"))

    def test_rewrites_every_reference_to_it_and_none_to_its_namesake(self):
        self.renumber("M4@us2")
        data, us1, us2 = self.state(self.run), self.milestones("us1"), self.milestones("us2")
        self.assertEqual((data["active"]["milestone"], data["people"]["moa"]["active"]["milestone"]), ("M31", "M31"))
        self.assertEqual((us2["M5"]["deps"], us2["M5"]["waitsFor"][0]["milestone"]), (["M31"], "M31"))
        self.assertEqual((us2["M6"]["movedTo"], us2["M7"]["includes"]), ("M31", ["M31"]))
        self.assertEqual([d["affects"] for d in data["decisions"]], [["login", "M31"], ["M4@us1"]])
        self.assertEqual(us1["M30"]["deps"], ["M4"])

    def test_rewrites_the_handoff_keys_on_disk(self):
        self.renumber("M4@us2")
        self.assertEqual(json.loads(self.read("podium/handoffs.json")), {"M31/S1": {"at": "t"}, "M30/S2": {"at": "t"}})

    def test_moves_its_epic_named_handoff_keys_and_gives_the_namesake_its_keys_bare(self):
        self.write("podium/handoffs.json", json.dumps({"M4@us2/S1": {"at": "t"}, "M4@us1/S9": {"at": "u"}}))
        self.renumber("M4@us2")
        self.assertEqual(json.loads(self.read("podium/handoffs.json")), {"M31/S1": {"at": "t"}, "M4/S9": {"at": "u"}})

    def test_the_run_is_clean_for_doctor_after(self):
        self.renumber("M4@us2")
        self.assertEqual(self.podium("--dir", self.run, "doctor").stdout, "OK\n")

    def test_an_id_unsafe_as_a_path_is_refused_and_nothing_moves(self):
        data = self.state(self.run)
        for e in data["epics"]:
            e["milestones"].append({"id": "../../outside", "status": "todo", "stories": []})
        with open(self.path("podium/podium.json"), "w") as f:
            json.dump(data, f)
        self.write("outside/secret", "keep\n")
        self.assert_refused(lambda code: self.renumber("../../outside@us2", code=code), "no milestone id")

    def test_moves_the_files_named_for_it_and_the_paths_pointing_at_them(self):
        self.renumber("M4@us2")
        self.assertEqual(self.read("podium/stories/M31/S1.md"), "Story S1 of M4\n")
        self.assertEqual(self.read("spec-brief-m31.md"), "# M4 brief\n")
        self.assertEqual(self.read("spec/m31/spec.md"), "# M4 spec\n")
        for gone in ("podium/stories/M4", "spec-brief-m4.md", "spec/m4"):
            self.assertFalse(os.path.exists(self.path(gone)), gone)
        m = self.milestones("us2")["M31"]
        self.assertEqual((m["spec"], m["artifacts"][0]["path"], m["stories"][0]["brief"]),
                         ("spec/m31/spec.md", "spec-brief-m31.md", "podium/stories/M31/S1.md"))

    def test_moves_its_mock_plan_page_and_contract_logs_too(self):
        self.write("mock/m4/index.html", "<p>mock</p>")
        self.write("plan-m4.html", "<p>plan</p>")
        self.write("contract-x-m4.logs/checks.log", "ok\n")
        self.assertEqual(self.renumber("M4@us2", "M9").stdout, "RENUMBERED M4@us2 -> M9 (6 files)\n")
        self.assertEqual((self.read("mock/m9/index.html"), self.read("plan-m9.html"), self.read("contract-x-m9.logs/checks.log")),
                         ("<p>mock</p>", "<p>plan</p>", "ok\n"))
        self.assertEqual(self.milestones("us2")["M9"]["mock"]["path"], "mock/m9/index.html")

    def test_never_touches_files_named_for_an_id_it_prefixes(self):
        self.renumber("M4@us2")
        self.assertEqual((self.read("spec-brief-m40.md"), self.read("spec/m40/spec.md")), ("# M40 brief\n", "# M40 spec\n"))

    def test_keeps_document_text_needs_you_and_history_as_they_were_and_appends_the_event(self):
        self.renumber("M4@us2")
        self.assertEqual((self.read("spec-brief-m31.md"), self.state(self.run)["needsYou"]), ("# M4 brief\n", NEEDS_YOU))
        self.assertTrue(self.read("podium/events.jsonl").startswith(HISTORY))
        [event] = self.new_events()
        self.assertEqual({k: event[k] for k in ("type", "from", "to", "epic")},
                         {"type": "renumbered", "from": "M4", "to": "M31", "epic": "us2"})
        self.assertEqual(sorted(event["moved"]), [["podium/stories/M4", "podium/stories/M31"],
                                                  ["spec-brief-m4.md", "spec-brief-m31.md"], ["spec/m4", "spec/m31"]])

    def test_takes_a_given_free_id(self):
        self.assertEqual(self.renumber("M4@us2", "M12").stdout, "RENUMBERED M4@us2 -> M12 (3 files)\n")
        self.assertIn("M12", self.milestones("us2"))

    def test_refuses_a_taken_id_and_changes_nothing(self):
        self.assert_refused(lambda code: self.renumber("M4@us2", "M30", code=code), "M30")

    def test_refuses_an_id_that_is_no_path_component(self):
        self.assert_refused(lambda code: self.renumber("M4@us2", "../M9", code=code), "../M9")

    def test_refuses_a_file_at_a_destination_and_changes_nothing(self):
        self.write("spec/m31/other.md", "someone else's\n")
        self.assert_refused(lambda code: self.renumber("M4@us2", code=code), "spec/m31")

    def test_refuses_an_ambiguous_ref_and_changes_nothing(self):
        self.assert_refused(lambda code: self.renumber("M4", code=code), "AMBIGUOUS M4")


class Remove(Repair):
    def test_refuses_while_anything_references_it_naming_each_and_writes_nothing(self):
        before = self.snapshot()
        err = self.rm("M4@us2", code=1).stderr
        self.assertEqual(self.snapshot(), before)
        for holder in ("active", "people.moa", "M5", "M6", "M7", "D1"):
            self.assertIn(holder, err)
        self.assertNotIn("M30", err)
        self.assertEqual(err.count("\n"), 1)

    def test_removes_an_unreferenced_milestone_with_the_event(self):
        self.assertEqual(self.rm("M7").stdout, "REMOVED M7@us2\n")
        self.assertNotIn("M7", self.milestones("us2"))
        [event] = self.new_events()
        self.assertEqual({k: event[k] for k in ("type", "milestone", "epic")}, {"type": "removed", "milestone": "M7", "epic": "us2"})

    def test_force_strips_the_references_and_keeps_its_files(self):
        self.assertEqual(self.rm("M4@us2", "--force").stdout, "REMOVED M4@us2\n")
        data, us1, us2 = self.state(self.run), self.milestones("us1"), self.milestones("us2")
        self.assertNotIn("milestone", data["active"])
        self.assertNotIn("milestone", data["people"]["moa"]["active"])
        self.assertEqual((us2["M5"]["deps"], us2["M5"]["waitsFor"], us2["M7"]["includes"]), ([], [], []))
        self.assertNotIn("movedTo", us2["M6"])
        self.assertEqual([d["affects"] for d in data["decisions"]], [["login"], ["M4@us1"]])
        self.assertEqual((us1["M30"]["deps"], list(us2)), (["M4"], ["M5", "M6", "M7"]))
        self.assertEqual(self.read("podium/stories/M4/S1.md"), "Story S1 of M4\n")
        self.assertEqual(self.new_events()[0]["type"], "removed")


class Live(Repair):
    def calls(self):
        return {"renumber": lambda code: self.renumber("M7", code=code), "rm": lambda code: self.rm("M7", code=code),
                "renumber --force": lambda code: self.renumber("M7", "--force", code=code),
                "rm --force": lambda code: self.rm("M7", "--force", code=code)}

    def test_a_milestone_with_a_worktree_is_refused_even_with_force(self):
        self.write("repos/m7/api/README.md", "checkout\n")
        for name, call in self.calls().items():
            with self.subTest(name):
                self.assert_refused(call, "repos/m7")

    def test_a_milestone_with_a_progress_file_is_refused(self):
        self.write("podium/stories/M7/S1.progress", "2026-01-01 STARTED go\n")
        for name, call in self.calls().items():
            with self.subTest(name):
                self.assert_refused(call, "S1.progress")

    def test_force_passes_the_progress_files_of_a_done_milestone(self):
        self.write("podium/stories/M7/S1.progress", "2026-01-01 COMMITTED abc\n")
        data = two_m4s()
        data["epics"][1]["milestones"][3]["status"] = "done"
        self.run_at(self.run, data)
        self.assert_refused(lambda code: self.renumber("M7", code=code), "S1.progress")
        self.assertEqual(self.renumber("M7", "--force").stdout, "RENUMBERED M7@us2 -> M31 (1 files)\n")
        self.assertEqual(self.read("podium/stories/M31/S1.progress"), "2026-01-01 COMMITTED abc\n")


class Logged(Repair):
    def setUp(self):
        super().setUp()
        self.env["PODIUM_ME"] = "ann"

    def last(self):
        return op_log(self.run)[-1]

    def test_renumber_logs_renumbered(self):
        self.renumber("M4@us2", "M41")
        line = self.last()
        self.assertEqual({k: line[k] for k in ("type", "from", "to", "epic")},
                         {"type": "renumbered", "from": "M4", "to": "M41", "epic": "us2"})
        self.assertIn(["spec-brief-m4.md", "spec-brief-m41.md"], line["moved"])

    def test_rm_logs_removed(self):
        self.rm("M4@us2", "--force")
        line = self.last()
        self.assertEqual({k: line[k] for k in ("type", "milestone", "epic")},
                         {"type": "removed", "milestone": "M4", "epic": "us2"})

    def test_two_renumbers_in_one_save_log_one_batch(self):
        data = two_m4s()
        data["epics"][0]["milestones"][1]["id"] = "M5"
        data["epics"][0]["milestones"][1].pop("deps")
        self.run_at(self.run, data)
        with unittest.mock.patch.dict(os.environ, {"PODIUM_ME": "ann"}):
            p = state.Podium(self.run)
            renumber.renumber(p, "M4@us1")
            renumber.renumber(p, "M5@us1")
            p.save()
        lines = op_log(self.run)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["type"], "batch")
        self.assertEqual([c["type"] for c in lines[0]["changes"]], ["renumbered", "renumbered"])


class Synced(SyncCase):
    def podium(self, p, *args):
        r = subprocess.run([sys.executable, "-m", "podium_dashboard", "--dir", p.root, *args], capture_output=True,
                           text=True, env={**os.environ, "PYTHONPATH": ROOT, "PODIUM_ME": "a"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def remote_ids(self):
        data = json.loads(self.remote_file("podium/podium.json"))
        return [m["id"] for e in data["epics"] for m in e["milestones"]]

    def test_rm_and_renumber_each_push(self):
        a = self.machine("a")
        ids = self.remote_ids()
        self.assertIn("M1", ids)
        self.podium(a, "renumber", "M1", "M40")
        self.assertEqual(self.remote_ids(), ["M40", *ids[1:]])
        self.podium(a, "rm", "M40", "--force")
        self.assertEqual(self.remote_ids(), ids[1:])


if __name__ == "__main__":
    unittest.main()
