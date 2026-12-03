"""Tests for `podium doctor`: one line per problem, or OK."""
import json
import os
import unittest

from tests.test_cli import Cli


def milestone(mid, **extra):
    return {"id": mid, "status": "todo", **extra}


def run_data(**extra):
    return {"project": {"title": "T"}, "active": {"epic": "e", "milestone": "M1"},
            "epics": [{"id": "e", "milestones": [milestone("M1"), milestone("M2")]}], **extra}


class Doctor(Cli):
    def doctor(self, data, events=(), code=0):
        run = self.run_at(os.path.join(self.tmp, "run"), data)
        with open(os.path.join(run, "podium", "events.jsonl"), "w") as f:
            f.writelines(json.dumps(e) + "\n" for e in events)
        return self.podium("doctor", cwd=run, code=code).stdout.splitlines()

    def test_a_clean_run_prints_ok(self):
        self.assertEqual(self.doctor(run_data()), ["OK"])

    def test_the_six_problems_print_one_line_each_and_exit_1(self):
        data = run_data()
        data["epics"].append({"id": "f", "milestones": [milestone("M1")]})
        data["epics"][0]["milestones"][1].update(
            deps=["M9"], waitsFor=[{"milestone": "M8"}], prs=[1],
            repos={"api": {"pr": {"number": 5, "state": "merged"}}, "web": {"pr": {"number": 6, "state": "open"}}})
        events = [{"type": "pr", "repo": "api", "number": 5, "state": "open"}]
        self.assertEqual(self.doctor(data, events, code=1), [
            "DUPLICATE M1 in e, f",
            "MISSING M2 deps M9",
            "MISSING M2 waitsFor M8",
            "PR-DRIFT M2 api #5 field=merged event=open",
            "PR-NO-EVENT M2 web #6",
            "UNKNOWN-KEY M2 prs"])

    def test_two_milestones_sharing_a_pr_number_are_no_finding(self):
        data = run_data()
        for m in data["epics"][0]["milestones"]:
            m["repos"] = {"api": {"pr": {"number": 7, "state": "open"}}}
        self.assertEqual(self.doctor(data, [{"type": "pr", "repo": "api", "number": 7, "state": "open"}]), ["OK"])

    def test_both_event_shapes_count_and_the_last_event_wins(self):
        data = run_data()
        data["epics"][0]["milestones"][0]["repos"] = {"api": {"pr": {"number": 3, "state": "merged"}}}
        data["epics"][0]["milestones"][1]["repos"] = {"web": {"pr": {"number": 4, "state": "draft"}}}
        events = [{"type": "pr", "repo": "api", "number": 3, "state": "open"},
                  {"type": "pr", "repo": "api", "number": 3, "state": "merged"},
                  {"type": "pr", "number": 4, "state": "draft"}]
        self.assertEqual(self.doctor(data, events), ["OK"])

    def test_an_event_naming_another_repo_does_not_match(self):
        data = run_data()
        data["epics"][0]["milestones"][0]["repos"] = {"api": {"pr": {"number": 3, "state": "open"}}}
        events = [{"type": "pr", "repo": "web", "number": 3, "state": "open"}]
        self.assertEqual(self.doctor(data, events, code=1), ["PR-NO-EVENT M1 api #3"])

    def test_active_naming_no_milestone_is_missing_at_top_level_and_per_person(self):
        data = run_data(active={"epic": "e", "milestone": "M7"},
                        people={"ann": {"active": {"milestone": "M8"}}, "bob": {"active": {"milestone": "M2"}}})
        self.assertEqual(self.doctor(data, code=1), ["MISSING active active M7", "MISSING people.ann active M8"])

    def test_a_decision_affecting_no_milestone_is_missing(self):
        data = run_data(decisions=[{"id": "D1", "affects": ["M1", "M5"]}])
        self.assertEqual(self.doctor(data, code=1), ["MISSING D1 affects M5"])
