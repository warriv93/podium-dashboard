"""Tests for the `podium` command: run discovery, --version, init, and an orchestrator extension's verbs."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import __version__  # noqa: E402

DATA = {"project": {"title": "T"}, "active": {"epic": "e", "milestone": "M1"},
        "epics": [{"id": "e", "milestones": [{"id": "M1", "status": "working", "phase": "build",
                                               "stories": [{"id": "S1", "status": "todo", "deps": []},
                                                           {"id": "S2", "status": "todo", "deps": ["S1"]}]}]}]}


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f]


def op_log(run_dir, me="ann"):
    return read_jsonl(os.path.join(run_dir, "podium", "log", f"{me}.jsonl"))[1:]


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = {**os.environ, "PODIUM_HUMAN": os.path.join(self.tmp, "human.json"), "PYTHONPATH": ROOT, "HOME": self.tmp}
        self.env.pop("PODIUM_DIR", None)

    def run_at(self, run_dir, data=DATA):
        os.makedirs(os.path.join(run_dir, "podium"), exist_ok=True)
        with open(os.path.join(run_dir, "podium", "podium.json"), "w") as f:
            json.dump(data, f)
        return run_dir

    def podium(self, *args, cwd=None, env=None, code=0):
        r = subprocess.run([sys.executable, "-m", "podium_dashboard", *args], capture_output=True, text=True,
                           env={**self.env, **(env or {})}, cwd=cwd or self.tmp)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r

    def state(self, run_dir):
        with open(os.path.join(run_dir, "podium", "podium.json")) as f:
            return json.load(f)


class DomainChanges(Cli):
    def setUp(self):
        super().setUp()
        self.env["PODIUM_ME"] = "ann"
        self.run = self.run_at(os.path.join(self.tmp, "run"), {
            "project": {"title": "T"}, "active": {"epic": "e", "milestone": "M1"},
            "decisions": [{"id": "D1", "epic": "e", "question": "q", "status": "open", "affects": []}],
            "epics": [{"id": "e", "milestones": [{"id": "M1", "status": "todo", "stories": []},
                                                 {"id": "M2", "status": "todo", "owner": "bob", "stories": []}]}]})

    def last(self):
        return op_log(self.run)[-1]

    def test_claim_logs_claimed(self):
        self.podium("--dir", self.run, "claim", "M1")
        line = self.last()
        self.assertEqual({k: line[k] for k in ("type", "kind", "item", "owner")},
                         {"type": "claimed", "kind": "milestone", "item": "M1", "owner": "ann"})
        self.assertNotIn("from", line)

    def test_a_forced_claim_names_the_owner_it_took_from(self):
        self.podium("--dir", self.run, "claim", "M2", "--force")
        self.assertEqual((self.last()["type"], self.last()["from"]), ("claimed", "bob"))

    def test_decision_claim_logs_claimed_with_kind_decision(self):
        self.podium("--dir", self.run, "decision", "claim", "D1")
        line = self.last()
        self.assertEqual({k: line[k] for k in ("type", "kind", "item", "owner")},
                         {"type": "claimed", "kind": "decision", "item": "D1", "owner": "ann"})

    def test_release_logs_released(self):
        self.podium("--dir", self.run, "claim", "M1")
        self.podium("--dir", self.run, "release", "M1")
        line = self.last()
        self.assertEqual((line["type"], line["milestone"]), ("released", "M1"))

    def test_give_logs_given(self):
        from podium_dashboard import commands, state
        p = state.Podium(self.run)
        with unittest.mock.patch.dict(os.environ, {"PODIUM_ME": "ann"}):
            commands.give_milestone(p, "M2", "cy")
        line = self.last()
        self.assertEqual((line["type"], line["milestone"], line["to"], line["from"]), ("given", "M2", "cy", "bob"))

    def test_a_set_with_an_event_logs_set_and_no_narrative_fields(self):
        self.podium("--dir", self.run, "set", "milestone:M1", "phase=build", "--event", "phase", "to=build")
        line = self.last()
        self.assertEqual(line["type"], "set")
        self.assertEqual(set(line) & {"to", "milestone", "item", "kind"}, set())


class Discovery(Cli):
    def test_finds_a_feature_folder_run_from_a_folder_inside_it(self):
        run = self.run_at(os.path.join(self.tmp, "feature"))
        inner = os.path.join(run, "podium", "stories")
        os.makedirs(inner)
        self.assertEqual(self.podium("ready", cwd=inner).stdout.strip(), "S1")

    def test_finds_a_repos_deep_plan_run_from_a_subfolder_of_the_repo(self):
        repo = os.path.join(self.tmp, "api")
        self.run_at(os.path.join(repo, ".deep-plan"))
        os.makedirs(os.path.join(repo, "src", "lib"))
        self.assertEqual(self.podium("ready", cwd=os.path.join(repo, "src", "lib")).stdout.strip(), "S1")

    def test_podium_dir_names_the_run_and_dir_overrides_it(self):
        run = self.run_at(os.path.join(self.tmp, "named"))
        other = self.run_at(os.path.join(self.tmp, "other"), {**DATA, "active": {"milestone": "M9"}})
        self.assertEqual(self.podium("ready", env={"PODIUM_DIR": run}).stdout.strip(), "S1")
        self.podium("--dir", other, "ready", env={"PODIUM_DIR": run}, code=1)

    def test_asks_for_a_dir_outside_any_run(self):
        r = self.podium("ready", code=2)
        self.assertIn("--dir", r.stderr)

    def test_hours_human_and_version_need_no_run(self):
        self.assertIn("hours Mon-Fri 07:00-17:00", self.podium("hours").stdout)
        self.assertRegex(self.podium("human").stdout, r"^(available|unavailable) until ")
        self.assertEqual(self.podium("--version").stdout.strip(), f"podium {__version__}")

    def test_bare_podium_lists_the_core_commands(self):
        out = self.podium().stdout
        for verb in ("status", "set", "batch", "ready", "assume", "settle", "log", "requests", "init"):
            self.assertIn(f"\n    {verb}", out)

    def test_an_unknown_command_exits_2(self):
        run = self.run_at(os.path.join(self.tmp, "run"))
        self.assertIn("unknown command 'nope'", self.podium("--dir", run, "nope", code=2).stderr)


class Init(Cli):
    def test_creates_the_run_and_then_updates_only_the_orchestrator_block(self):
        run = os.path.join(self.tmp, "feature")
        os.makedirs(run)
        out = self.podium("init", "--name", "my-skill", "--command", "/my-skill", "--extension", "~/ext.py",
                          "--phases", "plan, build,,ship", cwd=run).stdout
        self.assertEqual(out.strip(), f"created {os.path.join(run, 'podium', 'podium.json')}")
        st = self.state(run)
        self.assertEqual(st["orchestrator"], {"name": "my-skill", "command": "/my-skill", "extension": "~/ext.py",
                                              "phases": ["plan", "build", "ship"]})
        self.assertEqual((st["project"]["title"], st["epics"]), ("feature", []))
        self.podium("--dir", run, "set", ".", "orchestrator.stages={\"RED\": \"test\"}", "project.title=Mine", "epics+={\"id\": \"e\"}")
        self.podium("--dir", run, "init", "--name", "other", "--command", "/other", "--extension", "/x.py")
        st = self.state(run)
        self.assertEqual(st["orchestrator"], {"name": "other", "command": "/other", "extension": "/x.py",
                                              "phases": ["plan", "build", "ship"], "stages": {"RED": "test"}})
        self.assertEqual((st["project"]["title"], st["epics"]), ("Mine", [{"id": "e"}]))

    def test_names_a_deep_plan_run_after_its_repo(self):
        run = os.path.join(self.tmp, "api", ".deep-plan")
        self.podium("--dir", run, "init", "--name", "n", "--command", "/n", "--extension", "x.py")
        self.assertEqual(self.state(run)["project"]["title"], "api")

    def test_stores_a_path_typed_relative_to_the_cwd_relative_to_podium_json(self):
        repo = os.path.join(self.tmp, "api")
        os.makedirs(os.path.join(repo, "tools"))
        with open(os.path.join(repo, "tools", "ext.py"), "w") as f:
            f.write("COMMANDS = {'hi': lambda p, args: print('hi')}\n")
        self.podium("--dir", ".deep-plan", "init", "--name", "n", "--command", "/n", "--extension", "tools/ext.py", cwd=repo)
        run = os.path.join(repo, ".deep-plan")
        self.assertEqual(self.state(run)["orchestrator"]["extension"], "../../tools/ext.py")
        self.assertEqual(self.podium("hi", cwd=os.path.join(repo, "tools")).stdout, "hi\n")

    def test_a_run_at_the_repo_root_loads_an_extension_beside_podium(self):
        repo = os.path.join(self.tmp, "api")
        os.makedirs(repo)
        with open(os.path.join(repo, "ext.py"), "w") as f:
            f.write("COMMANDS = {'hi': lambda p, args: print('hi')}\n")
        self.podium("init", "--name", "n", "--command", "/n", "--extension", "./ext.py", cwd=repo)
        self.assertEqual(self.state(repo)["orchestrator"]["extension"], "../ext.py")
        self.assertEqual(self.podium("hi", cwd=repo).stdout, "hi\n")

    def test_refuses_missing_or_unknown_flags(self):
        for args in (("--name", "n", "--command", "/n"), ("--name", "n", "--command", "/n", "--extension"),
                     ("--name", "n", "--command", "/n", "--extension", "x.py", "--colour", "red")):
            self.podium("--dir", self.tmp, "init", *args, code=1)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "podium", "podium.json")))


class Extension(Cli):
    def extension(self, text, name="ext.py"):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as f:
            f.write(textwrap.dedent(text))
        return path

    def run_with(self, extension):
        return self.run_at(os.path.join(self.tmp, "run"), {**DATA, "orchestrator": {"name": "my-skill", "command": "/my-skill",
                                                                                     "extension": extension}})

    def test_dispatches_a_verb_the_core_does_not_know_to_the_extension(self):
        self.extension("""
            from podium_dashboard.state import Podium, building


            def hello(p, args):
                \"\"\"Greet the active milestone.\"\"\"
                print("hello", p.milestone()["id"], building(p.milestone()), *args)


            def status(p, args):
                print("shadowed")


            COMMANDS = {"hello": hello, "status": status}
            """)
        run = self.run_with("~/ext.py")
        self.assertEqual(self.podium("--dir", run, "hello", "a", "b").stdout, "hello M1 True a b\n")
        self.assertNotIn("shadowed", self.podium("--dir", run, "status").stdout)
        listed = self.podium(cwd=run).stdout
        self.assertIn(f"MY-SKILL COMMANDS ({self.tmp}/ext.py)\n    hello\n        Greet the active milestone.\n", listed)

    def test_a_relative_extension_path_is_relative_to_podium_json(self):
        self.extension("COMMANDS = {'hi': lambda p, args: print('hi')}\n")
        run = self.run_with("../../ext.py")
        self.assertEqual(self.podium("--dir", run, "hi").stdout, "hi\n")

    def test_an_unloadable_extension_leaves_the_core_working_and_its_verbs_exit_2(self):
        broken = self.extension("COMMANDS = {'hello': \n", name="broken.py")
        run = self.run_with(broken)
        self.assertEqual(self.podium("--dir", run, "ready").stdout.strip(), "S1")
        self.podium("--dir", run, "status")
        r = self.podium("--dir", run, "hello", code=2)
        self.assertTrue(r.stderr.startswith(f"podium: extension {broken} not loadable: SyntaxError"), r.stderr)
        self.assertIn(f"extension {broken} not loadable", self.podium("--dir", run).stdout)

    def test_only_a_py_file_loads(self):
        for name in ("ext.so", "ext.pyc", "ext.txt", "ext.PY"):
            run = self.run_with(self.extension("COMMANDS = {'hello': print}\n", name=name))
            r = self.podium("--dir", run, "hello", code=2)
            self.assertEqual(r.stderr.strip(), f"podium: extension {self.tmp}/{name} not loadable: not a .py file")

    def test_the_samples_extension_beside_the_run_loads(self):
        self.assertIn("MINIMAL COMMANDS (", self.podium("--dir", os.path.join(ROOT, "sample")).stdout)

    def test_a_missing_extension_says_so(self):
        run = self.run_with("~/gone.py")
        r = self.podium("--dir", run, "hello", code=2)
        self.assertEqual(r.stderr.strip(), f"podium: extension {self.tmp}/gone.py not loadable: no such file")

    def test_an_extension_that_exits_while_loading_is_unloadable(self):
        run = self.run_with(self.extension("import sys\nsys.exit('no')\n"))
        self.assertIn("not loadable: SystemExit: no", self.podium("--dir", run, "hello", code=2).stderr)


LS_DATA = {"project": {"title": "T"}, "active": {"epic": "e", "milestone": "M2"},
           "epics": [{"id": "e", "milestones": [
               {"id": "M1", "status": "done", "phase": "land", "stories": []},
               {"id": "M2", "status": "working", "phase": "build", "owner": "ann", "deps": ["M1"],
                "stories": [{"id": "S1", "status": "done", "deps": [], "repos": ["api"]},
                            {"id": "S2", "status": "working", "deps": ["S1"], "wave": 2, "repos": ["api", "web"],
                             "agent": {"id": "a1"}, "title": "Add the form"}]}]}]}


class Ls(Cli):
    def lines(self, *args):
        run = self.run_at(os.path.join(self.tmp, "feature"), LS_DATA)
        return self.podium("--dir", run, "ls", *args).stdout.splitlines()

    def test_lists_the_active_milestones_stories_with_their_default_fields(self):
        self.assertEqual(self.lines("stories"), ["S1 done repos=api", "S2 working deps=S1 wave=2 repos=api,web"])

    def test_lists_the_named_milestones_stories(self):
        self.assertEqual(self.lines("stories", "--milestone", "M1"), [])

    def test_lists_every_milestone_with_its_default_fields(self):
        self.assertEqual(self.lines("milestones"), ["M1 done phase=land", "M2 working phase=build owner=ann deps=M1"])

    def test_fields_pick_the_items_keys_with_a_dash_for_a_missing_one(self):
        self.assertEqual(self.lines("stories", "--fields", "status,wave,agent,title"),
                         ["S1 status=done wave=- agent=- title=-",
                          'S2 status=working wave=2 agent={"id":"a1"} title="Add the form"'])

    def test_fields_on_milestones_count_the_stories(self):
        self.assertEqual(self.lines("milestones", "--fields", "owner,stories"), ["M1 owner=- stories=0", "M2 owner=ann stories=2"])

    def test_refuses_a_bad_kind_or_flag_and_a_missing_milestone(self):
        run = self.run_at(os.path.join(self.tmp, "feature"), LS_DATA)
        for args in ([], ["tasks"], ["stories", "extra"], ["stories", "--fields"], ["milestones", "--milestone", "M1"]):
            self.assertIn("ls <stories|milestones>", self.podium("--dir", run, "ls", *args, code=1).stderr)
        self.assertIn("no milestone 'M9'", self.podium("--dir", run, "ls", "stories", "--milestone", "M9", code=1).stderr)

    def test_asks_for_a_run_outside_one(self):
        self.assertIn("--dir", self.podium("ls", "stories", code=2).stderr)


class HumanSet(Cli):
    def human_file(self):
        with open(self.env["PODIUM_HUMAN"]) as f:
            return json.load(f)

    def test_each_mode_writes_the_toggle_and_prints_the_human_line(self):
        for mode in ("available", "mobile", "unavailable"):
            out = self.podium("human", "set", mode).stdout
            self.assertEqual(self.human_file()["mode"], mode)
            self.assertEqual(out, self.podium("human").stdout)
            self.assertRegex(out, rf"^{mode} until .*\(Podium toggle; hours ")

    def test_until_holds_the_mode_to_that_time(self):
        out = self.podium("human", "set", "mobile", "--until", "23:59").stdout
        self.assertIn("T23:59", self.human_file()["until"])
        self.assertRegex(out, r"^mobile until \w{3} 23:59 \(Podium toggle; ")

    def test_auto_clears_the_toggle_and_keeps_the_hours(self):
        self.podium("hours", "Mon-Fri", "09:00-15:30")
        self.podium("human", "set", "unavailable")
        out = self.podium("human", "set", "auto").stdout
        self.assertEqual(self.human_file(), {"hours": {"days": "Mon-Fri", "from": "09:00", "to": "15:30"}})
        self.assertNotIn("Podium toggle", out)

    def test_refuses_bad_input_and_writes_nothing(self):
        for args in (["set"], ["set", "away"], ["set", "mobile", "--until"], ["set", "mobile", "--until", "9:00"],
                     ["set", "mobile", "--until", "24:00x"], ["set", "auto", "--until", "10:00"], ["mobile"],
                     ["set", "mobile", "extra"]):
            self.assertIn("human [set <available|mobile|unavailable|auto>", self.podium("human", *args, code=1).stderr)
        self.assertFalse(os.path.exists(self.env["PODIUM_HUMAN"]))

    def test_records_no_event_in_a_run(self):
        run = self.run_at(os.path.join(self.tmp, "feature"))
        self.podium("--dir", run, "human", "set", "mobile")
        self.assertFalse(os.path.exists(os.path.join(run, "podium", "events.jsonl")))


class SyncDefaults(Cli):
    def defaults_file(self):
        with open(os.path.join(self.tmp, "sync.json")) as f:
            return json.load(f)

    def test_prints_none_for_each_list_until_set_and_needs_no_run(self):
        self.assertEqual(self.podium("sync", "defaults").stdout, "DEFAULTS include none exclude none\n")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "sync.json")))

    def test_sets_both_lists_beside_human_json_and_clears_one_with_an_empty_value(self):
        out = self.podium("sync", "defaults", 'include=["podium/**", "*.md"]', 'exclude=["draft-*"]').stdout
        self.assertEqual(out, 'DEFAULTS include ["podium/**", "*.md"] exclude ["draft-*"]\n')
        self.assertEqual(self.defaults_file(), {"include": ["podium/**", "*.md"], "exclude": ["draft-*"]})
        self.assertEqual(self.podium("sync", "defaults", "include=").stdout, 'DEFAULTS include none exclude ["draft-*"]\n')
        self.assertEqual(self.defaults_file(), {"exclude": ["draft-*"]})

    def test_refuses_anything_but_a_json_list_of_strings_and_writes_nothing(self):
        for arg in ('include={"a": 1}', "include=[1]", "include=*.md", 'exclude="x"'):
            self.assertIn("must be a JSON list of strings", self.podium("sync", "defaults", arg, code=1).stderr)
        for args in (["bogus=[]"], ["include"], ["include=[]", "include=[]"]):
            self.assertIn("sync on", self.podium("sync", "defaults", *args, code=1).stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "sync.json")))

    def test_a_run_without_lists_shows_the_default_as_its_source(self):
        run = self.run_at(os.path.join(self.tmp, "feature"), {**DATA, "sync": {"exclude": ["x"]}})
        self.podium("sync", "defaults", 'include=["podium/**"]')
        out = self.podium("--dir", run, "sync", "status").stdout.splitlines()
        self.assertEqual(out[1], 'include ["podium/**"] (default) exclude ["x"] (run)')


class StatusWaiting(Cli):
    def milestone_lines(self, m10="draft", **fields):
        m = {"id": "M12", "title": "Upload", "status": "working", "phase": "build", "stories": [], **fields}
        data = {**DATA, "active": {"epic": "e", "milestone": "M12"},
                "epics": [{"id": "e", "milestones": [{"id": "M10", "status": m10}, {"id": "M11", "status": "done"}, m]}]}
        out = self.podium("--dir", self.run_at(os.path.join(self.tmp, "run"), data), "status", "--all").stdout.splitlines()
        return [line for line in out if "M12" in line and "active" not in line]

    def test_a_waiting_milestone_says_what_it_waits_for(self):
        lines = self.milestone_lines(waitsFor=[{"milestone": "M10", "reason": "login first"}])
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(line.endswith(" · waiting for M10") for line in lines), lines)

    def test_an_acked_milestone_says_it_goes_ahead_without_it(self):
        lines = self.milestone_lines(waitsFor=[{"milestone": "M10", "reason": "r"}], waitsForAck=True)
        self.assertTrue(all(line.endswith(" · going ahead without M10") for line in lines), lines)

    def test_a_milestone_waiting_for_nothing_or_already_landed_says_nothing(self):
        for fields in ({}, {"waitsFor": []}, {"waitsFor": "M10"}, {"waitsFor": [{"milestone": "M10"}], "status": "done"}):
            self.assertFalse(any("M10" in line for line in self.milestone_lines(**fields)), fields)

    def test_a_landed_or_dropped_awaited_milestone_counts_as_met(self):
        for m10 in ("done", "dropped"):
            lines = self.milestone_lines(m10, waitsFor=[{"milestone": "M10", "reason": "r"}])
            self.assertFalse(any("waiting" in line for line in lines), lines)

    def test_only_the_open_awaited_milestones_are_named(self):
        lines = self.milestone_lines(waitsFor=[{"milestone": "M11"}, {"milestone": "M10"}, {"milestone": ["x"]}])
        self.assertTrue(all(line.endswith(" · waiting for M10, ['x']") for line in lines), lines)


class State(Cli):
    def test_state_external_with_a_reason_stops_a_working_milestone_and_open_restores_it(self):
        run = self.run_at(os.path.join(self.tmp, "run"))
        out = self.podium("--dir", run, "state", "M1", "external", "--reason", "Payments team API key").stdout
        self.assertEqual(out, "M1 external\n")
        m = self.state(run)["epics"][0]["milestones"][0]
        self.assertEqual({k: m.get(k) for k in ("status", "resumeTo", "waitingOn")},
                         {"status": "external", "resumeTo": "working", "waitingOn": "Payments team API key"})
        self.assertEqual(self.podium("--dir", run, "state", "M1", "open").stdout, "M1 working\n")
        self.assertNotIn("waitingOn", self.state(run)["epics"][0]["milestones"][0])

    def test_state_refuses_later_on_a_working_milestone_and_a_reason_for_anything_but_external(self):
        run = self.run_at(os.path.join(self.tmp, "run"))
        self.assertIn("M1 is in progress: stop it first", self.podium("--dir", run, "state", "M1", "later", code=1).stderr)
        self.assertIn("state <milestone>", self.podium("--dir", run, "state", "M1", "later", "--reason", "x", code=1).stderr)
        self.assertIn("state <milestone>", self.podium("--dir", run, "state", "M1", "gone", code=1).stderr)
        self.assertEqual(self.state(run)["epics"][0]["milestones"][0]["status"], "working")


TWO_M4 = {"project": {"title": "T"}, "active": {"epic": "us1", "milestone": "M4"},
          "epics": [{"id": "us1", "milestones": [{"id": "M4", "title": "Login", "owner": "simon", "status": "working",
                                                  "stories": [{"id": "S1", "status": "todo", "deps": []}]}]},
                    {"id": "us2", "milestones": [{"id": "M4", "title": "Logout", "owner": "moa", "status": "working",
                                                  "stories": [{"id": "S1", "status": "todo", "deps": []},
                                                              {"id": "S2", "status": "todo", "deps": ["S1"]}]}]}]}
AMBIGUOUS_M4 = 'AMBIGUOUS M4: M4@us1 "Login" (simon), M4@us2 "Logout" (moa); name one as milestone:M4@us2'


class Refs(Cli):
    def setUp(self):
        super().setUp()
        self.run = self.run_at(os.path.join(self.tmp, "run"), TWO_M4)
        self.env["PODIUM_ME"] = "moa"

    def files(self):
        folder = os.path.join(self.run, "podium")
        return {name: open(os.path.join(folder, name)).read() for name in sorted(os.listdir(folder))
                if os.path.isfile(os.path.join(folder, name))}

    def ambiguous(self, *args):
        before = self.files()
        self.assertEqual(self.podium("--dir", self.run, *args, code=1).stderr.strip(), AMBIGUOUS_M4)
        self.assertEqual(self.files(), before)

    def us2(self):
        return self.state(self.run)["epics"][1]["milestones"][0]

    def test_setting_a_milestone_two_hold_names_both_and_writes_nothing(self):
        self.ambiguous("set", "milestone:M4", "status=done", "--event", "landed")

    def test_the_epic_picks_one(self):
        self.podium("--dir", self.run, "set", "milestone:M4@us2", "status=done")
        self.assertEqual([m["status"] for e in self.state(self.run)["epics"] for m in e["milestones"]], ["working", "done"])
        self.podium("--dir", self.run, "set", "M4@us2/S1", "status=done")
        self.assertEqual(self.us2()["stories"][0]["status"], "done")
        self.assertEqual(self.state(self.run)["epics"][0]["milestones"][0]["stories"][0]["status"], "todo")

    def test_a_missing_milestone_says_so_as_before(self):
        self.assertEqual(self.podium("--dir", self.run, "get", "milestone:M9", code=1).stderr.strip(), "no milestone 'M9'")

    def test_an_extension_command_asking_for_a_milestone_two_hold_names_both(self):
        with open(os.path.join(self.tmp, "ext.py"), "w") as f:
            f.write("COMMANDS = {'title': lambda p, args: print(p.milestone(args[0])['title'])}\n")
        self.run_at(self.run, {**TWO_M4, "orchestrator": {"name": "n", "command": "/n", "extension": "../../ext.py"}})
        self.ambiguous("title", "M4")
        self.assertEqual(self.podium("--dir", self.run, "title", "M4@us2").stdout, "Logout\n")

    def test_every_verb_taking_a_milestone_names_both_and_takes_a_ref(self):
        for verb in (["claim", "{}"], ["ready", "--milestone", "{}"], ["ls", "stories", "--milestone", "{}"],
                     ["log", "{}/S1", "STARTED", "go"], ["release", "{}"]):
            with self.subTest(verb=verb[0]):
                self.ambiguous(*[a.format("M4") for a in verb])
                self.podium("--dir", self.run, *[a.format("M4@us2") for a in verb])
        self.assertEqual(self.podium("--dir", self.run, "ls", "stories", "--milestone", "M4@us2").stdout,
                         "S1 todo\nS2 todo deps=S1\n")
        self.assertEqual(self.us2().get("owner"), None)

    def test_a_bare_verb_on_an_active_milestone_two_hold_names_both(self):
        self.ambiguous("ready")
        self.run_at(self.run, {**TWO_M4, "active": {"epic": "us2", "milestone": "M4@us2"}})
        self.assertEqual(self.podium("--dir", self.run, "ready").stdout, "S1\n")

    def test_a_handoff_recorded_before_the_id_was_held_twice_still_counts(self):
        self.run_at(self.run, {**TWO_M4, "active": {"epic": "us2", "milestone": "M4@us2"}})
        with open(os.path.join(self.run, "podium", "handoffs.json"), "w") as f:
            json.dump({"M4/S1": {"at": "x"}}, f)
        self.assertNotIn("S1", self.podium("--dir", self.run, "ready").stdout)

    def test_a_bug_in_a_command_keeps_its_traceback(self):
        with open(os.path.join(self.tmp, "ext.py"), "w") as f:
            f.write("COMMANDS = {'boom': lambda p, args: {}['missing']}\n")
        self.run_at(self.run, {**TWO_M4, "orchestrator": {"name": "n", "command": "/n", "extension": "../../ext.py"}})
        self.assertIn("Traceback", self.podium("--dir", self.run, "boom", code=1).stderr)

    def test_a_move_into_one_of_two_records_names_it_by_ref(self):
        data = json.loads(json.dumps(TWO_M4))
        data["epics"][0]["milestones"].append({"id": "M10", "status": "todo", "stories": []})
        self.run_at(self.run, data)
        self.podium("--dir", self.run, "move", "M10", "--to", "M4@us2")
        self.assertEqual((self.state(self.run)["epics"][0]["milestones"][1]["movedTo"], self.us2()["includes"]),
                         ("M4@us2", ["M10"]))
        self.podium("--dir", self.run, "move", "M10", "--to", "M4@us1")
        self.assertEqual(self.us2()["includes"], [])


if __name__ == "__main__":
    unittest.main()


class SetValues(Cli):
    def test_a_sha_that_reads_as_a_number_stays_text_and_the_run_stays_strict_json(self):
        run = self.run_at(os.path.join(self.tmp, "run"))
        self.podium("--dir", run, "set", "milestone:M1", "landedSha=7e59758", "note=7e59758", "count=12",
                    "--event", "landed", "sha=7355178", "number=4")
        refuse = lambda name: self.fail(f"{name} in the run's JSON")
        with open(os.path.join(run, "podium", "podium.json")) as f:
            m = json.load(f, parse_constant=refuse)["epics"][0]["milestones"][0]
        self.assertEqual((m["landedSha"], m["note"], m["count"]), ("7e59758", "7e59758", 12))
        with open(os.path.join(run, "podium", "events.jsonl")) as f:
            e = json.loads(f.read().splitlines()[-1], parse_constant=refuse)
        self.assertEqual((e["sha"], e["number"]), ("7355178", 4))

    def test_an_event_names_its_own_milestone_when_the_target_has_none(self):
        run = self.run_at(os.path.join(self.tmp, "run"))
        self.podium("--dir", run, "set", "epic:e", "title=E", "--event", "planned", "milestone=M2")
        with open(os.path.join(run, "podium", "events.jsonl")) as f:
            e = json.loads(f.read().splitlines()[-1])
        self.assertEqual((e["type"], e["milestone"]), ("planned", "M2"))

    def test_an_event_milestone_overrides_the_targets(self):
        run = self.run_at(os.path.join(self.tmp, "run"))
        self.podium("--dir", run, "set", "milestone:M1", "--event", "moved", "milestone=M2")
        with open(os.path.join(run, "podium", "events.jsonl")) as f:
            e = json.loads(f.read().splitlines()[-1])
        self.assertEqual(e["milestone"], "M2")

    def test_batch_refuses_arguments_instead_of_dropping_them(self):
        run = self.run_at(os.path.join(self.tmp, "run"))
        r = self.podium("--dir", run, "batch", "--event", "planned", "milestone=M1", code=1)
        self.assertIn("batch takes no arguments", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(run, "podium", "events.jsonl")))

    def test_a_sha_inside_a_json_value_or_under_a_sha_key_stays_text(self):
        run = self.run_at(os.path.join(self.tmp, "run"))
        self.podium("--dir", run, "set", "milestone:M1", "landedSha.api=1234567e10",
                    'commits=[{"sha": 2673459e10, "plus": 3}]', 'landed={"sha": 7355178}', "size=1e999")
        refuse = lambda name: self.fail(f"{name} in the run's JSON")
        with open(os.path.join(run, "podium", "podium.json")) as f:
            m = json.load(f, parse_constant=refuse)["epics"][0]["milestones"][0]
        self.assertEqual(m["landedSha"], {"api": "1234567e10"})
        self.assertEqual(m["commits"], [{"sha": "2673459e10", "plus": 3}])
        self.assertEqual(m["landed"], {"sha": "7355178"})
        self.assertEqual(m["size"], "1e999")
