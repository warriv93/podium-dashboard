"""Tests for the run-state commands: set, batch, get, ready, status, human, hours, assume, settle, log, requests,
and the lock and rebase every write goes through.

Each test builds a run in a temp dir: a git repo `api` with a feature worktree, and a feature folder holding
podium/podium.json, and runs `python3 -m podium_dashboard` on it.
"""
import ast
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import human, oplog, state  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, **GIT_ENV}).stdout.strip()


class Run(unittest.TestCase):
    """A feature folder `run/` with one milestone M1 on repos `api` and `web`: the main checkout api/ on main and the
    feature worktree run/repos/api on feat/m1. S2 depends on S1, S3 on S2; S4 waits for S1 to finish (overlapAfter)."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = {**os.environ, **GIT_ENV, "PODIUM_HUMAN": os.path.join(self.tmp, "human.json"), "PYTHONPATH": ROOT}
        for k in ("PODIUM_DIR", "PODIUM_STORY", "PODIUM_MILESTONE"):
            self.env.pop(k, None)
        self.main = os.path.join(self.tmp, "api")
        git(self.tmp, "init", "-q", "-b", "main", self.main)
        with open(os.path.join(self.main, "a.txt"), "w") as f:
            f.write("x")
        git(self.main, "add", "a.txt")
        git(self.main, "commit", "-q", "-m", "init")
        self.run_dir = os.path.join(self.tmp, "run")
        self.feature = os.path.join(self.run_dir, "repos", "api")
        git(self.main, "worktree", "add", "-q", "-b", "feat/m1", self.feature, "main")
        self.data = {
            "project": {"title": "T"}, "active": {"epic": "e", "milestone": "M1"}, "needsYou": None, "dispatcher": "agent",
            "assumptions": [{"question": "q0", "choice": "c", "why": "w", "status": "open"},
                            {"question": "q1", "choice": "c", "why": "w", "status": "confirmed"}],
            "epics": [{"id": "e", "title": "E", "milestones": [{
                "id": "M1", "title": "Feat", "status": "working", "phase": "build",
                "repos": {"api": {"branch": "feat/m1", "base": "main", "path": self.feature, "pr": None},
                          "web": {"branch": "feat/m1", "base": "main", "pr": {"number": 7, "state": "open"}}},
                "stories": [{"id": "S1", "title": "One", "status": "todo", "deps": [], "repos": ["api"]},
                            {"id": "S2", "title": "Two", "status": "todo", "deps": ["S1"], "repos": ["api", "events"]},
                            {"id": "S3", "title": "Three", "status": "todo", "deps": ["S2"]},
                            {"id": "S4", "title": "Four", "status": "todo", "deps": [], "overlapAfter": ["S1"]}]}]}]}
        self.write()

    def write(self):
        os.makedirs(os.path.join(self.run_dir, "podium"), exist_ok=True)
        with open(os.path.join(self.run_dir, "podium", "podium.json"), "w") as f:
            json.dump(self.data, f)

    def podium(self, *args, stdin=None, env=None, cwd=None, code=0):
        r = subprocess.run([sys.executable, "-m", "podium_dashboard", "--dir", self.run_dir, *args], input=stdin,
                           capture_output=True, text=True, env={**self.env, **(env or {})}, cwd=cwd or self.tmp)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r.stdout

    def state(self):
        with open(os.path.join(self.run_dir, "podium", "podium.json")) as f:
            return json.load(f)

    def milestone(self):
        return self.state()["epics"][0]["milestones"][0]

    def stories(self):
        return {s["id"]: s for s in self.milestone()["stories"]}

    def events(self):
        path = os.path.join(self.run_dir, "podium", "events.jsonl")
        with open(path) if os.path.exists(path) else io.StringIO() as f:
            return [json.loads(line) for line in f]


class Set(Run):
    def test_reaches_into_objects_and_lists_with_dotted_keys(self):
        with open(os.path.join(self.tmp, "pr.json"), "w") as f:
            json.dump({"number": 3, "state": "draft"}, f)
        self.podium("set", "milestone:", "repos.api.pr=@" + os.path.join(self.tmp, "pr.json"), "agent.id=x",
                    "assumptions.0.status=confirmed")
        self.podium("set", ".", "assumptions.1.status=reversed")
        m = self.milestone()
        self.assertEqual(m["repos"]["api"]["pr"], {"number": 3, "state": "draft"})
        self.assertEqual(m["agent"], {"id": "x"})
        self.assertEqual(self.state()["assumptions"][1]["status"], "reversed")

    def test_parses_json_values_and_stamps_now(self):
        self.podium("set", "S1", "attempts=2", "flag=true", "title=plain words", "startedAt=now")
        s = self.stories()["S1"]
        self.assertEqual((s["attempts"], s["flag"], s["title"]), (2, True, "plain words"))
        self.assertRegex(s["startedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertIn("updatedAt", self.state())

    def test_plus_equals_appends_to_a_list_and_adds_to_a_number(self):
        self.podium("set", "S1", "notes+=a", "attempts+=1")
        self.podium("set", "S1", "notes+=b", "attempts+=2")
        s = self.stories()["S1"]
        self.assertEqual((s["notes"], s["attempts"]), (["a", "b"], 3))

    def test_a_failed_story_blocks_every_story_that_depends_on_it_directly_or_not(self):
        out = self.podium("set", "S1", "status=failed")
        self.assertEqual(out.strip(), "blocked: S2 S3")
        self.assertEqual({k: s["status"] for k, s in self.stories().items()},
                         {"S1": "failed", "S2": "blocked", "S3": "blocked", "S4": "todo"})

    def test_an_event_names_the_targets_milestone_and_story(self):
        self.podium("set", "M1/S2", "status=working", "--event", "dispatched", "agent=x")
        e = self.events()[0]
        self.assertEqual((e["type"], e["milestone"], e["story"], e["agent"]), ("dispatched", "M1", "S2", "x"))

    def test_an_unknown_target_writes_nothing(self):
        before = self.state()
        self.podium("set", "S9", "note=x", code=1)
        self.podium("set", "epic:nope", "note=x", code=1)
        self.podium("set", "S1", "note", code=1)
        self.assertEqual(self.state(), before)

    def test_pairs_builds_nested_objects_and_a_list_needs_an_item_index(self):
        with self.assertRaises(SystemExit):
            state.assign({"xs": [1]}, "xs.x=2")
        obj = state.pairs(["a.b=1", "a.c+=x", "n+=2"])
        self.assertEqual(obj, {"a": {"b": 1, "c": ["x"]}, "n": 2})


class DuplicateIds(Run):
    def setUp(self):
        super().setUp()
        self.data["epics"].append({"id": "f", "title": "F", "milestones": [{"id": "R2", "status": "todo"}]})
        self.write()
        self.taken = os.path.join(self.tmp, "m.json")
        with open(self.taken, "w") as f:
            json.dump({"id": "M1", "title": "Again", "status": "todo"}, f)

    def test_a_milestone_appended_with_an_id_the_run_holds_is_refused_and_nothing_is_written(self):
        before = self.state()
        r = subprocess.run([sys.executable, "-m", "podium_dashboard", "--dir", self.run_dir, "set", "epic:f",
                            f"milestones+=@{self.taken}", "--event", "planned"], capture_output=True, text=True, env=self.env)
        self.assertEqual((r.returncode, r.stderr.strip()), (1, "duplicate milestone id M1 (already in epic e)"))
        self.assertEqual((self.state(), self.events()), (before, []))

    def test_a_batch_that_adds_one_id_twice_is_refused_and_nothing_is_written(self):
        before = self.state()
        fresh = os.path.join(self.tmp, "new.json")
        with open(fresh, "w") as f:
            json.dump({"id": "M3", "status": "todo"}, f)
        self.podium("batch", stdin=f"epic:e milestones+=@{fresh} --event planned\nepic:f milestones+=@{fresh}\n", code=1)
        self.assertEqual((self.state(), self.events()), (before, []))

    def test_a_run_that_already_holds_a_duplicate_can_still_be_written_and_fixed(self):
        self.data["epics"][1]["milestones"].append({"id": "M1", "status": "todo"})
        self.write()
        self.podium("set", "milestone:M1@e", "note=x")
        self.podium("set", "epic:f", 'milestones=[{"id": "R2", "status": "todo"}]')
        self.assertEqual(state.duplicate_lines(self.state()), [])

    def test_next_id_is_one_past_the_highest_milestone_or_research_number_in_any_epic(self):
        self.assertEqual(self.podium("next-id").strip(), "M3")
        self.assertEqual(self.podium("next-id", "--prefix", "R").strip(), "R3")
        self.podium("next-id", "--prefix", code=1)
        self.assertEqual(state.next_id({}), "M1")

    def test_status_prints_each_duplicated_id_with_the_epics_holding_it(self):
        self.data["epics"][1]["milestones"].append({"id": "M1", "status": "todo"})
        self.write()
        self.assertIn("DUPLICATE M1 in e, f", self.podium("status").splitlines())


class Get(Run):
    def test_prints_a_milestone_without_its_stories_and_the_project_with_its_epic_ids(self):
        m = json.loads(self.podium("get", "milestone:M1"))
        self.assertEqual((m["id"], m["stories"]), ("M1", "<4 stories>"))
        self.assertEqual(json.loads(self.podium("get", "."))["epics"], ["e"])
        self.assertEqual(json.loads(self.podium("get", "S2"))["deps"], ["S1"])


class Batch(Run):
    def test_applies_every_set_in_one_write_and_appends_events_in_order(self):
        out = self.podium("batch", stdin="S1 note=a --event note text=first\n# skipped\nset milestone: phase=gate --event phase phase=gate\n")
        self.assertEqual(out.strip(), "2 sets, 2 events")
        self.assertEqual(self.milestone()["phase"], "gate")
        self.assertEqual([e["type"] for e in self.events()], ["note", "phase"])

    def test_keeps_unquoted_json_values_whole(self):
        self.podium("batch", stdin='milestone: artifacts=[{"name": "mock", "path": "mock/a b.html"}] note=\'two words\'\n')
        m = self.milestone()
        self.assertEqual(m["artifacts"], [{"name": "mock", "path": "mock/a b.html"}])
        self.assertEqual(m["note"], "two words")

    def test_a_quoted_json_value_stays_as_the_shell_would_split_it(self):
        self.podium("batch", stdin="""milestone: 'deps=["M0"]'\n""")
        self.assertEqual(self.milestone()["deps"], ["M0"])

    def test_refuses_a_bracketed_value_that_is_not_json(self):
        self.podium("set", "milestone:", "artifacts=[{name:mock}]", code=1)
        self.assertNotIn("artifacts", self.milestone())

    def test_a_failing_op_writes_nothing(self):
        self.podium("batch", stdin="S1 note=a --event note text=x\nS9 note=b\n", code=1)
        self.assertNotIn("note", self.stories()["S1"])
        self.assertEqual(self.events(), [])


class Ready(Run):
    def test_lists_todo_stories_whose_deps_and_overlap_are_done_and_not_handed_off(self):
        self.assertEqual(self.podium("ready").strip(), "S1")
        self.podium("set", "S1", "status=done")
        self.assertEqual(self.podium("ready").strip(), "S2 S4")
        with open(os.path.join(self.run_dir, "podium", "handoffs.json"), "w") as f:
            json.dump({"M1/S2": {"at": "x"}, "M9/S4": {"at": "x"}}, f)
        self.assertEqual(self.podium("ready").strip(), "S4")
        self.assertIn("handed off", [l for l in self.podium("status").splitlines() if l.strip().startswith("S2")][0])


class TwoMilestones(Run):
    """M2 builds beside the active M1, with stories T1 and T2 (T2 after T1)."""

    def setUp(self):
        super().setUp()
        self.data["epics"][0]["milestones"].append({
            "id": "M2", "title": "Beside", "status": "working", "phase": "build",
            "repos": {"events": {"branch": "feat/m2", "base": "main", "pr": None}},
            "stories": [{"id": "T1", "title": "Ten", "status": "todo", "deps": []},
                        {"id": "T2", "title": "Eleven", "status": "todo", "deps": ["T1"]}]})
        self.write()

    def test_status_and_ready_show_each_building_milestone_with_its_build_all(self):
        self.podium("set", "milestone:M2", "buildAll=true")
        out = self.podium("status")
        self.assertEqual(out.splitlines()[0], "T · active e/M1")
        self.assertIn("\nM1 Feat · working · phase build · branch - · buildAll off\n", out)
        self.assertIn("  repo api feat/m1 → main · no PR\n  repo web feat/m1 → main · PR #7 open\n", out)
        self.assertIn("\nM2 Beside · working · phase build · branch - · buildAll on\n", out)
        self.assertEqual([l for l in out.splitlines() if l.startswith("ready:")], ["ready: S1", "ready: T1"])
        self.assertNotIn("\nM1 ", self.podium("status", "--milestone", "M2"))
        self.assertEqual(self.podium("ready").strip(), "S1")
        self.assertEqual(self.podium("ready", "--milestone", "M2").strip(), "T1")

    def test_a_top_level_build_all_is_the_active_milestones_and_a_write_moves_it_there(self):
        self.data["buildAll"] = True
        self.write()
        self.assertIn("M1 Feat · working · phase build · branch - · buildAll on", self.podium("status"))
        self.podium("set", "M2/T1", "note=x")
        st = self.state()
        self.assertNotIn("buildAll", st)
        self.assertEqual([m.get("buildAll") for m in st["epics"][0]["milestones"]], [True, None])
        self.podium("set", ".", "buildAll=false")
        self.assertIs(self.milestone()["buildAll"], False)

    def test_a_parked_milestone_reads_as_later_and_a_write_saves_it_so(self):
        self.data["epics"][0]["milestones"].append({"id": "M3", "title": "Aside", "status": "parked", "resumeTo": "todo"})
        self.write()
        self.assertIn("  M3 later  Aside", self.podium("status", "--all"))
        self.podium("set", "M1/S1", "note=x")
        self.assertEqual([m["status"] for m in self.state()["epics"][0]["milestones"]], ["working", "working", "later"])

    def test_an_assumption_about_a_story_of_another_milestone_names_that_milestone(self):
        self.podium("assume", "q?", "c", "w", "--story", "M2/T1")
        a = self.state()["assumptions"][-1]
        self.assertEqual((a["milestone"], a["story"]), ("M2", "T1"))
        self.assertEqual([(e["milestone"], e["story"]) for e in self.events()], [("M2", "T1")])


class Assumptions(Run):
    def test_records_lists_and_settles_assumptions(self):
        self.assertEqual(self.podium("assume", "Which db?", "sqlite", "simplest", "--short", "sqlite").strip(), "assumption 2")
        a = self.state()["assumptions"][2]
        self.assertEqual((a["milestone"], a["short"], a["status"]), ("M1", "sqlite", "open"))
        self.assertNotIn("story", a)
        self.assertEqual(self.podium("assumptions").splitlines(),
                         ["0 [] q0 → c (w)", "2 [M1] Which db? → sqlite (simplest)"])
        self.assertEqual(self.podium("settle", "0,2", "confirmed").strip(), "2 confirmed")
        self.assertEqual(self.podium("assumptions"), "")
        self.assertEqual({k: v for k, v in self.events()[-1].items() if k != "at"},
                         {"type": "settled", "status": "confirmed", "count": 2})

    def test_settling_one_names_its_question(self):
        self.podium("settle", "0", "reversed")
        self.assertEqual(self.events()[-1]["question"], "q0")
        self.assertEqual(self.state()["assumptions"][0]["status"], "reversed")

    def test_refuses_an_assumption_that_does_not_exist_or_a_bad_verdict(self):
        for args in (("5", "confirmed"), ("-1", "confirmed"), ("x", "confirmed"), ("0", "maybe"), ("0",)):
            self.podium("settle", *args, code=1)
        self.podium("assume", "only a question", code=1)
        self.assertEqual(self.events(), [])


class Human(Run):
    def test_sets_and_prints_hours_for_every_run(self):
        out = self.podium("hours", "Mon,Wed,Fri-Sun", "09:00-15:30")
        self.assertEqual(out.strip(), f"hours Mon,Wed,Fri-Sun 09:00-15:30 ({self.env['PODIUM_HUMAN']})")
        with open(self.env["PODIUM_HUMAN"]) as f:
            self.assertEqual(json.load(f)["hours"], {"days": "Mon,Wed,Fri-Sun", "from": "09:00", "to": "15:30"})
        self.podium("hours", "Mon-Funday", "09:00-15:30", code=1)
        self.podium("hours", "Mon-Fri", "9-15", code=1)

    def test_the_toggle_holds_until_it_ends(self):
        with open(self.env["PODIUM_HUMAN"], "w") as f:
            json.dump({"mode": "mobile", "until": "2099-01-01T10:00"}, f)
        self.assertEqual(self.podium("human").strip(), "mobile until Thu 10:00 (Podium toggle; hours Mon-Fri 07:00-17:00)")

    def test_availability_follows_the_hours_across_days_and_the_weekend(self):
        path = os.path.join(self.tmp, "h.json")
        with unittest.mock.patch.object(human, "HUMAN_FILE", path):
            monday = state.availability(datetime(2026, 10, 19, 8, 0))
            self.assertEqual((monday["mode"], monday["until"], monday["source"]), ("available", "2026-10-19T17:00", "hours"))
            friday = state.availability(datetime(2026, 10, 23, 17, 0))
            self.assertEqual((friday["mode"], friday["until"]), ("unavailable", "2026-10-26T07:00"))
            state.write_human(hours={"days": "Fri-Mon", "from": "22:00", "to": "23:00"})
            self.assertEqual(state.day_set("Fri-Mon"), {4, 5, 6, 0})
            self.assertEqual(state.availability(datetime(2026, 10, 20, 12, 0))["until"], "2026-10-23T22:00")
            state.write_human(mode="available", until="2026-10-20T13:00")
            toggled = state.availability(datetime(2026, 10, 20, 12, 0))
            self.assertEqual((toggled["mode"], toggled["source"]), ("available", "toggle"))
            self.assertEqual(state.availability(datetime(2026, 10, 20, 13, 0))["source"], "hours")


class Log(Run):
    def progress(self, sid="S1"):
        with open(os.path.join(self.run_dir, "podium", "stories", "M1", f"{sid}.progress")) as f:
            return f.read().splitlines()

    def test_appends_one_stamped_line_for_the_named_story(self):
        self.podium("log", "M1/S1", "RED", "3 failing", "tests")
        line = self.progress()[0].split(" ", 2)
        self.assertEqual(line[1:], ["RED", "3 failing tests"])
        self.assertRegex(line[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")

    def test_reads_the_story_from_the_environment_and_keeps_a_note_on_one_line(self):
        self.podium("log", "COMMITTED", "api:abc\nCOMMITTED fake", env={"PODIUM_STORY": "S2", "PODIUM_MILESTONE": "M1"})
        self.assertEqual([l.split(" ", 1)[1] for l in self.progress("S2")], ["COMMITTED api:abc COMMITTED fake"])

    def test_refuses_a_commit_whose_story_trailer_git_does_not_parse(self):
        tree = os.path.join(self.tmp, "wt")
        git(self.main, "worktree", "add", "-q", "-b", "story/S2", tree, "main")
        git(tree, "commit", "-q", "--allow-empty", "-m", "S2 work\n\nStory: S2\n\nCo-Authored-By: A <a@b.c>")
        stale = git(tree, "rev-parse", "HEAD")
        self.podium("log", "COMMITTED", stale[:7], cwd=tree, code=1)
        git(tree, "commit", "-q", "--amend", "--allow-empty", "-m", "S2 work\n\nStory: S2\nCo-Authored-By: A <a@b.c>")
        self.podium("log", "COMMITTED", git(tree, "rev-parse", "--short", "HEAD"), cwd=tree)
        self.assertEqual(len(self.progress("S2")), 1)

    def test_finds_the_story_from_the_branch_of_its_worktree(self):
        tree = os.path.join(self.tmp, "wt")
        git(self.main, "worktree", "add", "-q", "-b", "story/S2", tree, "main")
        self.podium("log", "STARTED", "go", cwd=tree)
        self.assertEqual(self.progress("S2")[0].split(" ", 1)[1], "STARTED go")

    def test_takes_a_fix_with_its_kind(self):
        self.podium("log", "M1/S1", "FIX", "bug", "UTC vs local midnight")
        self.assertEqual(self.progress()[0].split(" ", 1)[1], "FIX bug UTC vs local midnight")

    def test_takes_a_stage_of_the_orchestrators_own_stage_map(self):
        self.podium("set", ".", 'orchestrator={"stages": {"REVIEW": {"doing": "reviewing", "step": 2, "time": "review"}}}')
        self.podium("log", "M1/S1", "REVIEW", "looks fine")
        self.podium("log", "REVIEW", "again", env={"PODIUM_STORY": "S1", "PODIUM_MILESTONE": "M1"})
        self.assertEqual([l.split(" ", 1)[1] for l in self.progress()], ["REVIEW looks fine", "REVIEW again"])
        self.podium("log", "M1/S1", "DONE", "x", code=1)

    def test_takes_a_note_without_the_orchestrator_declaring_it(self):
        self.podium("log", "M1/S1", "NOTE", "out-of-scope src/shared/dates.ts: one parser for both")
        self.assertEqual(self.progress()[0].split(" ", 1)[1], "NOTE out-of-scope src/shared/dates.ts: one parser for both")

    def test_rejects_an_unknown_stage(self):
        self.podium("log", "M1/S1", "DONE", "x", code=1)

    def test_refuses_an_id_that_is_not_a_plain_path_component(self):
        self.data["epics"][0]["milestones"][0]["id"] = "../../../x"
        self.data["epics"][0]["milestones"][0]["stories"][1]["id"] = "../../y"
        self.write()
        before = sorted(os.path.join(d, n) for d, _, ns in os.walk(self.tmp) for n in ns)
        self.podium("log", "../../../x/S1", "STARTED", "go", code=1)
        self.podium("log", "STARTED", "go", env={"PODIUM_MILESTONE": "../../../x", "PODIUM_STORY": "../../y"}, code=1)
        self.assertEqual(sorted(os.path.join(d, n) for d, _, ns in os.walk(self.tmp) for n in ns), before)

    def test_a_valid_id_is_one_short_plain_path_component(self):
        for good in ("M1", "s-2_b", "x" * 32):
            self.assertTrue(state.valid_id(good), good)
        for bad in ("", "..", "../x", "a/b", "a\\b", "x" * 33, "M1\n", "M 1", None, 7):
            self.assertFalse(state.valid_id(bad), bad)

    def test_asks_which_story_outside_a_story_branch(self):
        self.podium("log", "STARTED", "go", code=1)

    def test_appends_only_while_it_holds_the_runs_lock(self):
        folder = os.path.join(self.run_dir, "podium", "stories", "M1")
        with state.Podium(self.run_dir).locked():
            other = subprocess.Popen([sys.executable, "-m", "podium_dashboard", "--dir", self.run_dir, "log", "M1/S1", "STARTED", "go"],
                                     env=self.env, cwd=self.tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.addCleanup(other.kill)
            deadline = time.time() + 10
            while not os.path.isdir(folder) and time.time() < deadline:
                time.sleep(0.05)
            time.sleep(0.5)
            self.assertIsNone(other.poll())
            self.assertFalse(os.path.exists(os.path.join(folder, "S1.progress")))
        out, _ = other.communicate(timeout=30)
        self.assertEqual(other.returncode, 0, out)
        self.assertEqual(self.progress()[0].split(" ", 1)[1], "STARTED go")


class Writes(Run):
    def test_a_write_waits_for_the_lock_and_neither_loses_the_other(self):
        p = state.Podium(self.run_dir)
        with p.locked():
            other = subprocess.Popen([sys.executable, "-m", "podium_dashboard", "--dir", self.run_dir, "set", "S2", "title=Theirs"],
                                     env=self.env, cwd=self.tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.addCleanup(other.kill)
            time.sleep(1)
            self.assertIsNone(other.poll())
            p.story("S1")[1]["title"] = "Mine"
            p.save()
        out, _ = other.communicate(timeout=30)
        self.assertEqual(other.returncode, 0, out)
        self.assertEqual([s["title"] for s in self.milestone()["stories"][:2]], ["Mine", "Theirs"])

    def test_refresh_catches_up_and_keeps_this_commands_changes(self):
        p = state.Podium(self.run_dir)
        p.story("S1")[1]["status"] = "working"
        self.podium("set", "S2", "title=Meanwhile")
        p.refresh()
        self.assertEqual([s["title"] for s in p.milestone()["stories"][:2]], ["One", "Meanwhile"])
        self.assertEqual(p.story("S1")[1]["status"], "working")

    def test_rebase_puts_this_commands_changes_on_top_of_the_others(self):
        base = {"a": 1, "stories": [{"id": "S1", "status": "todo"}, {"id": "S2", "status": "todo"}], "log": ["x"], "gone": 1}
        mine = {"a": 2, "stories": [{"id": "S1", "status": "done"}, {"id": "S2", "status": "todo"}, {"id": "S3"}], "log": ["x", "m"]}
        theirs = {"a": 1, "stories": [{"id": "S1", "status": "todo"}, {"id": "S2", "status": "working"}], "log": ["x", "t"], "gone": 1, "new": 3}
        self.assertEqual(state.rebase(base, mine, theirs), {
            "a": 2, "stories": [{"id": "S1", "status": "done"}, {"id": "S2", "status": "working"}, {"id": "S3"}],
            "log": ["x", "t", "m"], "new": 3})

    def test_rebase_refuses_to_pair_a_list_holding_one_id_twice(self):
        base = {"milestones": [{"id": "M1", "t": 1}, {"id": "M1", "t": 2}]}
        with self.assertRaises(state.DuplicateIds):
            state.rebase(base, {"milestones": [{"id": "M1", "t": 3}]}, {"milestones": [{"id": "M1", "t": 4}]})

    def test_a_run_from_before_the_podium_folder_is_read_at_the_top(self):
        legacy = os.path.join(self.tmp, "legacy")
        os.makedirs(legacy)
        with open(os.path.join(legacy, "podium.json"), "w") as f:
            json.dump(self.data, f)
        self.assertEqual(state.Podium(legacy).dir, legacy)
        self.podium("--dir", legacy, "set", "S1", "note=x")
        with open(os.path.join(legacy, "podium.json")) as f:
            self.assertEqual(json.load(f)["epics"][0]["milestones"][0]["stories"][0]["note"], "x")


class OpLogWrites(Run):
    def setUp(self):
        super().setUp()
        self.env["PODIUM_ME"] = "ann"
        patcher = unittest.mock.patch.dict(os.environ, {"PODIUM_ME": "ann"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def log(self):
        with open(os.path.join(self.run_dir, "podium", "log", "ann.jsonl")) as f:
            return [json.loads(line) for line in f][1:]

    def story_path(self, sid, key):
        return ["epics", {"id": "e"}, "milestones", {"id": "M1"}, "stories", {"id": sid}, key]

    def test_a_set_logs_one_set_line_holding_exactly_the_change_and_updated_at(self):
        self.podium("set", "S1", "status=working")
        (line,) = self.log()
        self.assertEqual((line["type"], line["by"], line["id"]), ("set", "ann", "ann:1"))
        self.assertEqual(line["ops"], [{"path": self.story_path("S1", "status"), "op": "=", "value": "working"},
                                       {"path": ["updatedAt"], "op": "=", "value": self.state()["updatedAt"]}])

    def test_the_first_write_starts_the_log_with_the_file_as_it_was(self):
        before = self.state()
        self.podium("set", "S1", "status=working")
        with open(os.path.join(self.run_dir, "podium", "log", "ann.jsonl")) as f:
            lines = [json.loads(line) for line in f]
        self.assertEqual((lines[0]["type"], lines[0]["state"]), ("genesis", before))
        self.assertEqual(oplog.fold(lines), self.state())

    def test_a_save_logs_only_its_own_change(self):
        first, second = state.Podium(self.run_dir), state.Podium(self.run_dir)
        first.story("S1")[1]["status"] = "working"
        second.story("S2")[1]["title"] = "Mine"
        with unittest.mock.patch.object(state, "NOW", side_effect=["2026-01-01T00:00:00+00:00", "2026-01-01T00:00:01+00:00"]):
            first.save()
            second.save()
        ops = self.log()[1]["ops"]
        self.assertEqual([op["path"] for op in ops], [self.story_path("S2", "title"), ["updatedAt"]])

    def test_unwritable_log_still_saves_and_says_log_skipped(self):
        with open(os.path.join(self.run_dir, "podium", "log"), "w"):
            pass
        p = state.Podium(self.run_dir)
        p.story("S1")[1]["status"] = "working"
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            p.save()
        self.assertEqual(self.stories()["S1"]["status"], "working")
        self.assertRegex(err.getvalue(), r"^LOG SKIPPED .+\n$")

    def test_podium_json_bytes_are_those_of_a_save_without_the_log(self):
        path = os.path.join(self.run_dir, "podium", "podium.json")

        def saved():
            self.write()
            with unittest.mock.patch.object(state, "NOW", lambda: "2026-01-01T00:00:00+00:00"):
                p = state.Podium(self.run_dir)
                p.story("S1")[1]["status"] = "working"
                p.save()
            with open(path, "rb") as f:
                return f.read()
        logged = saved()
        with unittest.mock.patch.object(state.Podium, "log"):
            self.assertEqual(saved(), logged)

    def test_one_change_names_the_line_and_two_make_a_batch(self):
        p = state.Podium(self.run_dir)
        p.change("moved", milestone="M1", to="e2")
        p.save()
        p.change("released", milestone="M1")
        p.change("claimed", kind="milestone", item="M1", owner="ann")
        p.save()
        p.save()
        moved, batch, plain = self.log()
        self.assertEqual((moved["type"], moved["milestone"], moved["to"]), ("moved", "M1", "e2"))
        self.assertEqual((batch["type"], batch["changes"]), ("batch", [
            {"type": "released", "milestone": "M1"},
            {"type": "claimed", "kind": "milestone", "item": "M1", "owner": "ann"}]))
        self.assertEqual(plain["type"], "set")

    def test_a_change_reusing_a_key_of_the_line_is_refused_before_the_save(self):
        p = state.Podium(self.run_dir)
        for key in ("ops", "type", "by"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                p.change("wave-started", **{key: 1})
        self.assertEqual(p.changes, [])


class Uids(OpLogWrites):
    def make_log_synced(self):
        for m in self.data["epics"][0]["milestones"]:
            m["uid"] = "a1b2c3"
        self.write()
        oplog.OpLog(os.path.join(self.run_dir, "podium", "log")).write_genesis({"v": 1, "id": "g1", "state": {}})

    def test_a_log_synced_save_gives_a_new_milestone_a_uid_and_its_line_a_uid_path(self):
        self.make_log_synced()
        p = state.Podium(self.run_dir)
        self.assertTrue(p.log_synced())
        p.epics()[0]["milestones"].append({"id": "M2", "title": "New", "stories": []})
        p.save()
        new = self.state()["epics"][0]["milestones"][1]
        self.assertRegex(new["uid"], r"^[0-9a-f]{12}$")
        joined, line = self.log()
        self.assertEqual((joined["type"], joined["genesis"]), ("joined", "g1"))
        self.assertIn({"path": ["epics", {"id": "e"}, "milestones", {"uid": new["uid"]}], "op": "=", "value": new},
                      line["ops"])

    def test_a_log_synced_line_names_the_label_its_writer_saw(self):
        self.make_log_synced()
        p = state.Podium(self.run_dir)
        p.epics()[0]["milestones"].append({"id": "M2", "title": "New", "stories": []})
        p.save()
        p.epics()[0]["milestones"][1]["title"] = "Renamed"
        p.save()
        uid = self.state()["epics"][0]["milestones"][1]["uid"]
        self.assertEqual(self.log()[-1]["labels"], {uid: "M2"})

    def test_a_legacy_save_writes_the_same_bytes_and_no_uid(self):
        path = os.path.join(self.run_dir, "podium", "podium.json")
        p = state.Podium(self.run_dir)
        self.assertFalse(p.log_synced())
        p.epics()[0]["milestones"].append({"id": "M2", "title": "New", "stories": []})
        with unittest.mock.patch.object(state, "NOW", lambda: "2026-01-01T00:00:00+00:00"):
            p.save()
        expected = {**self.data, "updatedAt": "2026-01-01T00:00:00+00:00"}
        expected["epics"][0]["milestones"].append({"id": "M2", "title": "New", "stories": []})
        with open(path, "rb") as f:
            self.assertEqual(f.read(), (json.dumps(expected, indent=2, ensure_ascii=False) + "\n").encode())

    def test_with_uids_keeps_a_uid_and_asks_make_for_each_missing_one(self):
        data = {"epics": [{"id": "e", "milestones": [{"id": "M1", "uid": "kept"}, {"id": "M2"}]}]}
        state.with_uids(data, lambda epic, m: f"{epic}/{m['id']}")
        self.assertEqual([m["uid"] for m in data["epics"][0]["milestones"]], ["kept", "e/M2"])


class CheckoutPath(Run):
    def test_a_checkout_inside_the_run_dir_counts_only_under_repos_or_worktrees(self):
        p = state.Podium(self.run_dir)
        planted = os.path.join(self.run_dir, "podium", "stories", "x")
        os.makedirs(planted)
        os.symlink(planted, os.path.join(self.run_dir, "repos", "link"))
        self.assertEqual(state.checkout_path(p, "repos/api"), self.feature)
        self.assertEqual(state.checkout_path(p, "worktrees/w/"), os.path.join(self.run_dir, "worktrees", "w"))
        self.assertEqual(state.checkout_path(p, "~/code/api"), os.path.join(os.path.expanduser("~"), "code", "api"))
        self.assertEqual(state.checkout_path(p, "../api"), self.main)
        self.assertEqual(state.checkout_path(p, self.main), self.main)
        for path in ("podium/stories/x", planted, "repos/../podium/stories/x", "repos/link", "docs", ".", ""):
            self.assertIsNone(state.checkout_path(p, path), path)


class Requests(Run):
    def path(self, name):
        return os.path.join(self.run_dir, "podium", name)

    def queue(self, *lines):
        with open(self.path("requests.jsonl"), "a") as f:
            f.writelines(json.dumps(l) + "\n" for l in lines)

    def cursor(self):
        with open(self.path("cursor.json")) as f:
            return json.load(f)["requestsSeen"]

    def test_splits_the_users_answers_from_the_rest_and_passes_each_on_once(self):
        self.queue({"action": "confirm", "story": "0,1"}, {"action": "assign", "story": "S1"},
                   {"action": "reverse", "story": "1", "note": "no"}, {"action": "asana-done", "story": "M1", "note": "keep"},
                   {"action": "asana-complete", "story": "M2", "note": "1201"})
        self.assertEqual(self.podium("requests").splitlines(),
                         ["ACT confirm 0", "LIST assign S1", "ACT asana-done M1 note=keep", "ACT asana-complete M2 note=1201"])
        self.assertEqual(self.podium("requests"), "")
        self.assertEqual(self.cursor(), os.path.getsize(self.path("requests.jsonl")))
        self.assertNotIn("requestsSeen", self.state())

    def test_skips_what_the_watcher_already_printed(self):
        self.queue({"action": "assign", "story": "S1"})
        size = os.path.getsize(self.path("requests.jsonl"))
        self.podium("requests")
        self.queue({"action": "assign", "story": "S2"})
        with open(self.path("watcher.json"), "w") as f:
            json.dump({"at": 0, "offsets": {self.path("requests.jsonl"): os.path.getsize(self.path("requests.jsonl"))},
                       "since": {self.path("requests.jsonl"): size}}, f)
        self.queue({"action": "plan", "story": "M1"})
        self.assertEqual(self.podium("requests").splitlines(), ["LIST plan M1"])

    def test_moves_a_cursor_kept_in_podium_json_to_cursor_json(self):
        self.queue({"action": "assign", "story": "S1"})
        self.data["requestsSeen"] = os.path.getsize(self.path("requests.jsonl"))
        self.write()
        self.queue({"action": "plan", "story": "M1"}, {"action": "stop", "story": "M1"})
        self.assertEqual(self.podium("requests").splitlines(), ["LIST plan M1", "LIST stop M1"])
        self.assertEqual(self.cursor(), os.path.getsize(self.path("requests.jsonl")))
        self.assertNotIn("requestsSeen", self.state())

    def test_without_requests_starts_the_cursor_at_zero_and_waits_for_a_whole_line(self):
        self.podium("requests")
        self.assertEqual(self.cursor(), 0)
        with open(self.path("requests.jsonl"), "w") as f:
            f.write('{"action": "assign", "story": "S1"}\n{"action": "pl')
        self.assertEqual(self.podium("requests").splitlines(), ["LIST assign S1"])
        with open(self.path("requests.jsonl"), "a") as f:
            f.write('an", "story": "M1"}\n')
        self.assertEqual(self.podium("requests").splitlines(), ["LIST plan M1"])

    def test_a_truncated_file_is_read_from_the_start(self):
        with open(self.path("cursor.json"), "w") as f:
            json.dump({"requestsSeen": 9999}, f)
        self.queue({"action": "assign", "story": "S1"})
        self.assertEqual(self.podium("requests").splitlines(), ["LIST assign S1"])


TWO_M4 = {"active": {"epic": "us1", "milestone": "M4"},
          "epics": [{"id": "us1", "milestones": [{"id": "M3", "title": "Setup"},
                                                 {"id": "M4", "title": "Login", "owner": "simon",
                                                  "stories": [{"id": "S1", "status": "todo"}]}]},
                    {"id": "us2", "milestones": [{"id": "M4", "title": "Logout", "owner": "moa",
                                                  "stories": [{"id": "S1", "status": "todo"}]}]}]}
AMBIGUOUS_M4 = 'AMBIGUOUS M4: M4@us1 "Login" (simon), M4@us2 "Logout" (moa); name one as milestone:M4@us2'


class Refs(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(json.dumps(TWO_M4))
        self.us1, self.us2 = self.data["epics"][0]["milestones"][1], self.data["epics"][1]["milestones"][0]

    def podium(self, data):
        tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        os.makedirs(os.path.join(tmp, "podium"))
        with open(os.path.join(tmp, "podium", "podium.json"), "w") as f:
            json.dump(data, f)
        return state.Podium(tmp)

    def test_split_ref_splits_the_epic_off_at_the_last_at_sign(self):
        self.assertEqual(state.split_ref("M4"), ("M4", None))
        self.assertEqual(state.split_ref("M4@us2"), ("M4", "us2"))
        self.assertEqual(state.split_ref("M4@a@b"), ("M4@a", "b"))

    def test_finds_the_one_milestone_holding_an_id(self):
        self.assertIs(state.find_milestone(self.data, "M3"), self.data["epics"][0]["milestones"][0])

    def test_no_match_raises_not_found_with_the_text_it_always_had(self):
        for ref, text in (("M9", "no milestone 'M9'"), ("M3@us2", "no milestone 'M3@us2'"), (None, "no active milestone")):
            with self.assertRaises(state.NotFound) as caught:
                state.find_milestone(self.data, ref)
            self.assertEqual(str(caught.exception), text)
            self.assertIsInstance(caught.exception, LookupError)

    def test_two_matches_raise_ambiguous_naming_each_epic_title_and_owner(self):
        with self.assertRaises(state.Ambiguous) as caught:
            state.find_milestone(self.data, "M4")
        self.assertEqual(str(caught.exception), AMBIGUOUS_M4)
        self.assertEqual(caught.exception.matches, [("us1", self.us1), ("us2", self.us2)])
        self.assertIsInstance(caught.exception, LookupError)

    def test_an_ambiguous_match_without_title_or_owner_says_so(self):
        del self.us1["title"], self.us1["owner"]
        with self.assertRaises(state.Ambiguous) as caught:
            state.find_milestone(self.data, "M4")
        self.assertTrue(str(caught.exception).startswith('AMBIGUOUS M4: M4@us1 "" (-), M4@us2'))

    def test_the_epic_narrows_the_match_to_one(self):
        self.assertIs(state.find_milestone(self.data, "M4@us2"), self.us2)
        self.assertIs(state.find_milestone(self.data, "M4@us1"), self.us1)

    def test_ref_of_is_the_plain_id_unless_another_milestone_holds_it(self):
        self.assertEqual(state.ref_of(self.data, self.data["epics"][0]["milestones"][0]), "M3")
        self.assertEqual((state.ref_of(self.data, self.us1), state.ref_of(self.data, self.us2)), ("M4@us1", "M4@us2"))

    def test_podium_milestone_story_and_resolve_take_a_ref(self):
        p = self.podium(self.data)
        self.assertEqual(p.milestone("M4@us2")["title"], "Logout")
        m, s = p.story("S1", "M4@us2")
        self.assertEqual((m["title"], s["id"]), ("Logout", "S1"))
        obj, mid, sid = p.resolve("M4@us2/S1")
        self.assertEqual((obj["id"], mid, sid), ("S1", "M4@us2", "S1"))
        self.assertIs(obj, p.data["epics"][1]["milestones"][0]["stories"][0])
        obj, mid, sid = p.resolve("milestone:M4@us1")
        self.assertEqual((obj["title"], mid, sid), ("Login", "M4@us1", None))
        self.assertEqual(p.resolve("milestone:M3")[1], "M3")

    def test_an_active_milestone_may_hold_a_ref(self):
        self.data["active"]["milestone"] = "M4@us2"
        p = self.podium(self.data)
        self.assertEqual(p.milestone()["title"], "Logout")
        self.assertEqual(p.resolve("S1")[1], "M4@us2")

    def test_an_ambiguous_active_milestone_raises(self):
        p = self.podium(self.data)
        with self.assertRaises(state.Ambiguous):
            p.milestone()
        with self.assertRaises(state.Ambiguous):
            p.resolve("S1")


class References(unittest.TestCase):
    def test_lists_every_place_in_the_run_that_names_a_milestone(self):
        from podium_dashboard import renumber
        data = {"active": {"milestone": "M4"},
                "people": {"moa": {"active": {"milestone": "M4@us2"}}, "ann": {"active": {"milestone": "M3"}}},
                "decisions": [{"id": "D1", "affects": ["login", "M4"]}, {"id": "D2", "affects": ["M3"]}],
                "epics": [{"id": "us1", "milestones": [
                    {"id": "M3", "deps": ["M4"], "waitsFor": [{"milestone": "M4", "reason": "r"}], "status": "moved",
                     "movedTo": "M4", "stories": [{"id": "S1", "deps": ["M4"]}]},
                    {"id": "M4", "includes": ["M3"], "deps": ["M3"]},
                    {"id": "M5", "includes": ["M2", "M4"], "waitsFor": [{"milestone": "M3"}]}]}]}
        found = renumber.references(data, "M4")
        self.assertEqual([path for path, _ in found], [
            ("active", "milestone"), ("people", "moa", "active", "milestone"),
            ("epics", 0, "milestones", 0, "deps", 0), ("epics", 0, "milestones", 0, "waitsFor", 0, "milestone"),
            ("epics", 0, "milestones", 0, "movedTo"), ("epics", 0, "milestones", 2, "includes", 1),
            ("decisions", 0, "affects", 1)])
        self.assertEqual([holder for _, holder in found], ["active", "people.moa", "M3", "M3", "M3", "M5", "D1"])
        self.assertEqual(renumber.references(data, "M9"), [])
        self.assertEqual(renumber.references({}, "M4"), [])


class Boundaries(unittest.TestCase):
    def imports(self, name):
        with open(os.path.join(ROOT, "podium_dashboard", f"{name}.py")) as f:
            tree = ast.parse(f.read())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {a.name.rsplit(".", 1)[-1] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                names |= {(node.module or "").rsplit(".", 1)[-1]} | {a.name for a in node.names}
        return names

    def test_the_state_core_sits_below_the_repair_verbs_and_sync(self):
        self.assertEqual(self.imports("state") & {"renumber", "allocate", "doctor", "sync"}, set())
        self.assertEqual(self.imports("renumber") & {"sync", "doctor"}, set())

    def test_the_op_log_is_pure_and_the_fold_check_and_pr_verb_sit_below_doctor_and_sync(self):
        self.assertEqual(self.imports("oplog") & {"state", "sync", "doctor", "renumber", "commands", "pr", "fold"}, set())
        self.assertEqual(self.imports("pr") & {"doctor", "sync"}, set())
        self.assertEqual(self.imports("fold") & {"doctor", "sync", "commands"}, set())

    def test_the_run_fold_sits_below_everything_that_syncs_and_nothing_below_it_imports_it(self):
        self.assertEqual((self.imports("state") | self.imports("oplog")) & {"logfold"}, set())
        self.assertEqual(self.imports("logfold") & {"sync", "logsync", "cutover", "legacy", "renumber", "doctor",
                                                    "commands"}, set())
        for name in ("logsync", "cutover", "legacy"):
            with self.subTest(module=name):
                self.assertEqual(self.imports(name) & {"sync"}, set())


if __name__ == "__main__":
    unittest.main()
