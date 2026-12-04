"""Tests for `podium pr`: a milestone's PR field and its `pr` event, in one write."""
import json
import os
import unittest

from tests.test_cli import Cli

URL = "https://github.com/o/core/pull/12"


def run_with(*milestones):
    return {"project": {"title": "T"}, "epics": [{"id": "e1", "milestones": list(milestones)}]}


class Record(Cli):
    def setUp(self):
        super().setUp()
        self.env["PODIUM_ME"] = "simon"

    def at(self, *milestones):
        self.run = self.run_at(os.path.join(self.tmp, "run"), run_with(*milestones))
        return self.run

    def pr(self, *args, code=0):
        return self.podium("--dir", self.run, "pr", *args, code=code)

    def lines(self, name):
        path = os.path.join(self.run, "podium", name)
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def milestone(self):
        return self.state(self.run)["epics"][0]["milestones"][0]

    def test_url_sets_repo_pr_and_event(self):
        self.at({"id": "M3", "status": "building", "stories": []})
        r = self.pr("M3", "core", URL, "open")
        self.assertEqual(r.stdout.strip(), "PR M3 core #12 open")
        self.assertEqual(self.milestone()["repos"]["core"]["pr"], {"number": 12, "url": URL, "state": "open"})
        (event,) = self.lines("events.jsonl")
        self.assertEqual((event["type"], event["milestone"], event["number"], event["state"], event["repo"]),
                         ("pr", "M3", 12, "open", "core"))
        self.assertEqual(self.lines(os.path.join("log", "simon.jsonl"))[-1]["type"], "pr")
        self.assertEqual(self.podium("--dir", self.run, "doctor").stdout.strip(), "OK")

    def test_bare_number_without_a_repo_sets_pr(self):
        self.at({"id": "M3", "stories": []})
        self.assertEqual(self.pr("M3", "12", "draft").stdout.strip(), "PR M3 #12 draft")
        self.assertEqual(self.milestone()["pr"], {"number": 12, "state": "draft"})
        self.assertNotIn("repo", self.lines("events.jsonl")[0])

    def test_an_existing_pr_keeps_its_other_keys(self):
        self.at({"id": "M3", "stories": [], "pr": {"number": 12, "url": URL, "state": "draft", "checks": "green"}})
        self.pr("M3", "12", "merged")
        self.assertEqual(self.milestone()["pr"], {"number": 12, "url": URL, "state": "merged", "checks": "green"})

    def test_ambiguous_milestone_writes_nothing(self):
        self.run = self.run_at(os.path.join(self.tmp, "run"), {"project": {"title": "T"}, "epics": [
            {"id": "a", "milestones": [{"id": "M3", "stories": []}]},
            {"id": "b", "milestones": [{"id": "M3", "stories": []}]}]})
        before = self.state(self.run)
        r = self.pr("M3", "12", "open", code=1)
        self.assertIn("AMBIGUOUS M3", r.stdout + r.stderr)
        self.assertEqual(self.state(self.run), before)
        self.assertEqual(self.lines("events.jsonl"), [])

    def test_an_epic_qualified_ref_names_one_of_two(self):
        self.run = self.run_at(os.path.join(self.tmp, "run"), {"project": {"title": "T"}, "epics": [
            {"id": "a", "milestones": [{"id": "M3", "stories": []}]},
            {"id": "b", "milestones": [{"id": "M3", "stories": []}]}]})
        self.pr("M3@b", "12", "open")
        a, b = (e["milestones"][0] for e in self.state(self.run)["epics"])
        self.assertNotIn("pr", a)
        self.assertEqual(b["pr"]["number"], 12)

    def test_unknown_state_is_a_usage_error(self):
        self.at({"id": "M3", "stories": []})
        r = self.pr("M3", "12", "shipped", code=2)
        self.assertIn("draft open merged closed", r.stderr)
        self.assertNotIn("pr", self.milestone())
        self.assertEqual(self.lines("events.jsonl"), [])

    def test_a_value_that_is_no_number_or_pull_url_is_a_usage_error(self):
        self.at({"id": "M3", "stories": []})
        self.pr("M3", "https://github.com/o/core/issues/12", "open", code=2)
        self.pr("M3", "open", code=2)

    def test_someone_elses_milestone_is_refused(self):
        self.at({"id": "M3", "owner": "moa", "stories": []})
        r = self.pr("M3", "12", "open", code=1)
        self.assertIn("M3 is owned by moa", r.stderr)
        self.assertNotIn("pr", self.milestone())
        self.assertEqual(self.lines("events.jsonl"), [])


if __name__ == "__main__":
    unittest.main()
