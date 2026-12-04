"""Tests for `podium add`: a milestone appended to an epic under the next free id, pulled first when the run syncs."""
import contextlib
import io
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import allocate, cli, sync  # noqa: E402
from tests.test_cli import Cli, op_log  # noqa: E402
from tests.test_sync import SyncCase  # noqa: E402

RUN = {"project": {"title": "T"}, "epics": [
    {"id": "us1", "milestones": [{"id": "M3", "status": "done"}]},
    {"id": "us2", "milestones": [{"id": "M30", "status": "todo"}, {"id": "R12", "status": "done"}]}]}


def events(run_dir):
    path = os.path.join(run_dir, "podium", "events.jsonl")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f]


class Add(Cli):
    def setUp(self):
        super().setUp()
        self.run = self.run_at(os.path.join(self.tmp, "run"), RUN)

    def add(self, *args, code=0):
        return self.podium("--dir", self.run, "add", *args, code=code)

    def test_prints_only_the_id_one_past_the_highest_in_any_epic(self):
        self.assertEqual(self.add("us1", '{"title":"X","status":"todo"}').stdout, "M31\n")

    def test_appends_the_milestone_to_the_epic_under_that_id(self):
        self.add("us1", '{"title":"X","status":"todo"}')
        self.assertEqual(self.state(self.run)["epics"][0]["milestones"][-1], {"id": "M31", "title": "X", "status": "todo"})

    def test_appends_an_added_event(self):
        self.add("us1", '{"title":"X"}')
        self.assertEqual([(e["type"], e["milestone"], e["epic"]) for e in events(self.run)], [("added", "M31", "us1")])

    def test_add_logs_milestone_added(self):
        self.env["PODIUM_ME"] = "ann"
        self.add("us1", '{"title":"X"}')
        line = op_log(self.run)[-1]
        self.assertEqual({k: line[k] for k in ("type", "milestone", "epic")},
                         {"type": "milestone-added", "milestone": "M31", "epic": "us1"})

    def test_a_prefix_follows_the_shared_milestone_and_research_sequence(self):
        self.assertEqual(self.add("us2", '{"title":"Look"}', "--prefix", "R").stdout, "R31\n")

    def test_json_carrying_an_id_exits_1_and_writes_nothing(self):
        self.assertIn("id", self.add("us1", '{"id":"M99","title":"X"}', code=1).stderr)
        self.assertNothingWritten()

    def test_an_unknown_epic_exits_1_and_writes_nothing(self):
        self.assertIn("nope", self.add("nope", '{"title":"X"}', code=1).stderr)
        self.assertNothingWritten()

    def test_invalid_json_exits_1_and_writes_nothing(self):
        self.add("us1", '{"title":', code=1)
        self.add("us1", "plain words", code=1)
        self.add("us1", '["a list"]', code=1)
        self.assertNothingWritten()

    def test_wrong_arguments_exit_1_with_the_usage(self):
        self.assertIn("add <epic>", self.add("us1", code=1).stderr)
        self.assertIn("add <epic>", self.add("us1", "{}", "--prefix", "R2", code=1).stderr)
        self.assertNothingWritten()

    def assertNothingWritten(self):
        self.assertEqual(self.state(self.run), RUN)
        self.assertEqual(events(self.run), [])


class AddWhileSyncing(SyncCase):
    def add(self, p, epic, raw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            allocate.cmd_add(p, [epic, raw])
        return out.getvalue()

    def test_pulls_first_so_an_id_another_machine_took_is_skipped(self):
        a = self.run_in(self.clone("a"), RUN)
        self.assertRegex(sync.save(a), r"^SAVED ")
        b = self.run_in(self.clone("b"), None)
        self.assertRegex(sync.pull(b), r"^PULLED ")
        a.data["epics"][1]["milestones"].append({"id": "M31", "status": "todo"})
        a.save()
        self.assertRegex(sync.save(a), r"^SAVED ")
        self.assertEqual(self.add(b, "us1", '{"title":"X"}'), "M32\n")
        self.assertEqual([m["id"] for m in b.data["epics"][0]["milestones"]], ["M3", "M32"])

    def test_the_command_prints_only_the_id_and_its_save_line_goes_to_stderr(self):
        p = self.run_in(self.clone("a"), RUN)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            cli.main(["--dir", p.root, "add", "us1", '{"title":"X"}'])
        self.assertEqual(out.getvalue(), "M31\n")
        self.assertRegex(err.getvalue(), r"^SAVED \w+ M31 added")

    def test_allocates_from_this_machine_when_the_remote_does_not_answer(self):
        p = self.run_in(self.clone("a"), RUN, remote="nowhere")
        self.assertEqual(self.add(p, "us1", '{"title":"X"}'), "M31\n")
        self.assertEqual(p.read()["epics"][0]["milestones"][-1]["id"], "M31")


if __name__ == "__main__":
    unittest.main()
