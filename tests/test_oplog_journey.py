"""Journeys through the op log: a page action lands as a line like a CLI write, and a whole session of writes folds
back to podium.json."""
import json
import os
import shutil
import subprocess
import sys
import unittest
import unittest.mock

from podium_dashboard import fold, state
from tests.test_server import DATA, ROOT, Server
from tests.test_sync import REF

SAMPLE = os.path.join(ROOT, "sample")


class PageActions(Server):
    def lines(self):
        path = os.path.join(self.pod, "log", "ann.jsonl")
        with open(path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_give_logs_a_given_line(self):
        self.serve({**DATA, "people": {"ann": {}, "bob": {}}})

        self.assertEqual(self.call("POST", "/owner/M2?to=bob")[0], 200)

        line = self.lines()[-1]
        self.assertEqual((line["type"], line["milestone"], line["to"]), ("given", "M2", "bob"))
        self.assertIn({"path": ["epics", {"id": "e"}, "milestones", {"id": "M2"}, "owner"], "op": "=", "value": "bob"},
                      line["ops"])


class Session(Server):
    def setUp(self):
        super().setUp()
        shutil.copytree(SAMPLE, self.run_dir, dirs_exist_ok=True)
        self.env["GIT_AUTHOR_NAME"] = self.env["GIT_COMMITTER_NAME"] = "t"
        self.env["GIT_AUTHOR_EMAIL"] = self.env["GIT_COMMITTER_EMAIL"] = "t@t"
        self.bare = os.path.join(self.tmp, "remote.git")
        self.git("init", "-q", "--bare", self.bare)

    def podium(self, *args, run_dir=None, me="ann", stdin=None):
        r = subprocess.run([sys.executable, "-m", "podium_dashboard", "--dir", run_dir or self.run_dir, *args],
                           capture_output=True, text=True, input=stdin, timeout=100, env={**self.env, "PODIUM_ME": me}, cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def colleague_saves_a_change(self):
        run = os.path.join(self.tmp, "colleague")
        shutil.copytree(SAMPLE, run)
        self.podium("sync", "on", "--remote", self.bare, "--ref", REF, run_dir=run, me="bob")
        self.podium("set", "milestone:M5", "phase=plan", run_dir=run, me="bob")
        self.assertRegex(self.podium("sync", "save", run_dir=run, me="bob"), r"^SAVED ")

    def test_every_kind_of_write_folds_back_to_podium_json(self):
        self.podium("set", "milestone:M3", "phase=plan")
        self.podium("batch", stdin="milestone:M3 status=todo\nmilestone:M4 note=parked\n")
        self.podium("assume", "Which cache?", "Redis", "already running", "--story", "M2/S1")
        self.podium("claim", "M3")
        self.podium("pr", "M3", "core", "12", "open")
        self.podium("release", "M3")
        new = self.podium("add", "team-workspace", '{"title":"Added","status":"todo"}').strip()
        self.podium("move", new, "--to", "M5")
        self.podium("renumber", "M5")
        self.podium("rm", "M6")
        self.serve(json.loads(self.read("podium.json")))
        self.assertEqual(self.call("POST", "/owner/M4?to=sam")[0], 200)
        self.assertEqual(self.call("POST", "/priority/M4?level=must")[0], 200)
        self.podium("sync", "on", "--remote", self.bare, "--ref", REF)
        self.colleague_saves_a_change()
        self.assertRegex(self.podium("sync", "pull"), r"^PULLED ")

        with unittest.mock.patch.dict(os.environ, {**self.env, "PODIUM_ME": "ann"}):
            report = fold.check(state.Podium(self.run_dir))

        self.assertEqual(report.drift, [])
        self.assertGreaterEqual(report.events, 12)

    def read(self, name):
        with open(os.path.join(self.pod, name)) as f:
            return f.read()
