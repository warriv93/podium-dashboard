"""Journey of a shared run through the CLI: two colleagues who sync logs and an older podium share one bare remote."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from podium_dashboard import logfold, logsync, state
from podium_dashboard.state import Podium
from tests.older import Older

REF = "refs/heads/podium-run/api"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EPIC = "e"


def milestones(*ids):
    return [{"id": mid, "status": "todo", "phase": "plan", "stories": []} for mid in ids]


class Journey(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {**os.environ, "HOME": self.tmp, "GIT_CONFIG_NOSYSTEM": "1", "PODIUM_HUMAN": os.path.join(self.tmp, "human.json"),
                    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        self.older_podium = Older(self)
        self.bare = os.path.join(self.tmp, "remote.git")
        self.git(self.tmp, "init", "-q", "--bare", "-b", "main", self.bare)
        seed = os.path.join(self.tmp, "seed")
        self.git(self.tmp, "init", "-q", "-b", "main", seed)
        self.write(os.path.join(seed, "README.md"), "api\n")
        self.git(seed, "add", "README.md")
        self.git(seed, "commit", "-q", "-m", "init")
        self.git(seed, "push", "-q", self.bare, "HEAD:refs/heads/main")
        self.output = []

    def git(self, cwd, *args):
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def clone(self, name):
        path = os.path.join(self.tmp, name)
        self.git(self.tmp, "clone", "-q", self.bare, path)
        return os.path.join(path, ".deep-plan")

    def podium(self, run, me, *args, ok=True):
        r = subprocess.run([sys.executable, "-m", "podium_dashboard", "--dir", run, *args], capture_output=True, text=True,
                           cwd=ROOT, env={**self.env, "PODIUM_ME": me}, timeout=100)
        if ok:
            self.assertEqual(r.returncode, 0, f"{me} podium {' '.join(args)}: {r.stdout}{r.stderr}")
        self.output.append(r.stdout)
        return r.stdout.strip()

    def older(self, run, *args):
        out = self.older_podium.podium(run, *args)
        self.output.append(out)
        return out

    def fold_ok(self, *runs):
        for run, me in runs:
            self.assertRegex(self.podium(run, me, "doctor", "--fold"), r"^FOLD OK ")

    def json(self, run):
        with open(os.path.join(run, "podium", "podium.json")) as f:
            return json.load(f)

    def milestones(self, run):
        return {m["id"]: m for m in self.json(run)["epics"][0]["milestones"]}

    def joined_run(self, run, me):
        self.write(os.path.join(run, "podium", "podium.json"), "{}")
        self.podium(run, me, "sync", "on", "--remote", self.bare, "--ref", REF)
        self.assertRegex(self.podium(run, me, "sync", "pull"), r"^PULLED ")

    def remote_files(self):
        return self.git(self.bare, "ls-tree", "-r", "--name-only", REF).split()

    def test_two_colleagues_and_an_older_one_share_a_run(self):
        legacy = self.clone("older")
        self.write(os.path.join(legacy, "podium", "podium.json"), json.dumps(
            {"project": {"title": "T"}, "epics": [{"id": EPIC, "milestones": milestones("M1", "M2", "M3")}]}))
        self.older(legacy, "sync", "on", "--remote", self.bare, "--ref", REF)
        self.assertRegex(self.older(legacy, "sync", "save"), r"^SAVED ")
        a, b = self.clone("a"), self.clone("b")
        self.joined_run(a, "ann")
        self.joined_run(b, "bob")

        self.assertRegex(self.podium(a, "ann", "sync", "cutover"), r"^SAVED ")
        self.fold_ok((a, "ann"))
        self.assertRegex(self.podium(b, "bob", "sync", "pull"), r"^PULLED ")
        self.assertRegex(self.podium(b, "bob", "sync", "save"), r"^(SAVED|UNCHANGED)")
        self.fold_ok((a, "ann"), (b, "bob"))

        self.older(legacy, "set", "milestone:M1", "status=done")
        self.assertRegex(self.older(legacy, "sync", "save"), r"^SAVED ")
        for run, me in ((a, "ann"), (b, "bob")):
            self.assertRegex(self.podium(run, me, "sync", "pull"), r"^PULLED ")
        self.fold_ok((a, "ann"), (b, "bob"))

        for run, me in ((a, "ann"), (b, "bob")):
            self.podium(run, me, "sync", "off")
        self.podium(a, "ann", "add", EPIC, '{"title":"Ann adds","status":"todo"}')
        self.podium(b, "bob", "add", EPIC, '{"title":"Bob adds","status":"todo"}')
        self.write(os.path.join(b, "podium", "stories", "M4", "notes.md"), "bob's notes\n")
        self.podium(a, "ann", "claim", "M3")
        self.podium(b, "bob", "claim", "M3")
        for run, me in ((a, "ann"), (b, "bob")):
            self.podium(run, me, "sync", "on", "--remote", self.bare, "--ref", REF)

        for run, me in ((a, "ann"), (b, "bob"), (a, "ann"), (b, "bob")):
            self.podium(run, me, "sync", "save")
            self.podium(run, me, "sync", "pull")
            self.fold_ok((run, me))
        self.older(legacy, "sync", "pull")
        self.older(legacy, "set", "milestone:M2", "note=from the older one")
        self.assertRegex(self.older(legacy, "sync", "save"), r"^SAVED ")
        for run, me in ((a, "ann"), (b, "bob")):
            self.podium(run, me, "sync", "pull")
            self.fold_ok((run, me))

        self.assertEqual(logfold.comparable(self.json(a)), logfold.comparable(self.json(b)))
        shared = self.milestones(a)
        self.assertEqual([shared[mid]["title"] for mid in ("M4", "M5")], ["Ann adds", "Bob adds"])
        self.assertEqual(len({m["uid"] for m in shared.values()}), len(shared))
        self.assertEqual(shared["M3"]["owner"], "ann")
        self.assertEqual((shared["M1"]["status"], shared["M2"]["note"]), ("done", "from the older one"))
        self.assertFalse([f for run in (a, b, legacy) for _, _, names in os.walk(run) for f in names if f.endswith(".remote")])
        self.assertNotIn("FAILED", "".join(self.output))
        self.assertNotIn("RENUMBERED", "".join(self.output))
        self.assertNotIn("CLAIM LOST M3 to bob", "".join(self.output))

        bobs = [x for x in Podium(b).oplog.lines("bob") if x.get("type") == "renumbered"]
        self.assertEqual([(x["from"], x["to"]) for x in bobs], [("M4", "M5")])
        self.assertEqual([x for x in Podium(a).oplog.lines("ann") if x.get("type") == "renumbered"], [])
        self.assertFalse(os.path.exists(os.path.join(b, "podium", "stories", "M4")))
        self.assertTrue(os.path.exists(os.path.join(b, "podium", "stories", "M5", "notes.md")))
        self.assertIn("M4 is now M5: ann added M4 first", self.json(b)["people"]["bob"]["needsYou"]["reason"])
        self.assertTrue(all("bob: " not in f and "heal" not in f for f in self.git(self.bare, "log", "--format=%s", REF).splitlines()))


class RefoldSpeed(unittest.TestCase):
    def test_pull_refold_of_three_people_and_2000_lines_takes_under_200_ms(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        stories = [{"id": f"S{s}", "status": "todo", "deps": [], "goal": "y" * 800} for s in range(20)]
        base = {"project": {"title": "T"}, "epics": [{"id": "e", "milestones": [
            {"id": f"M{m}", "status": "todo", "note": "x" * 2000, "stories": json.loads(json.dumps(stories))} for m in range(50)]}]}
        genesis = {"v": 1, "id": "g1", "state": state.with_uids(base, lambda epic, m: f"u-{m['id']}")}
        self.assertGreater(len(json.dumps(genesis)), 900 * 1024)
        log = os.path.join(tmp, "podium", "log")
        os.makedirs(log)
        with open(os.path.join(log, "genesis.json"), "w") as f:
            json.dump(genesis, f)
        people = ("ann", "bob", "cy")
        lines = {person: [] for person in people}
        for n in range(2000):
            person = people[n % 3]
            second = n // 100
            hlc = f"2026-12-08T10:{second // 60:02d}:{second % 60:02d}.{n:06d}+00:00"
            path = ["epics", {"id": "e"}, "milestones", {"uid": f"u-M{n % 50}"}, "stories", {"id": f"S{n % 20}"}, "status"]
            lines[person].append({"v": 1, "id": f"{person}:{len(lines[person]) + 1}", "at": hlc, "hlc": hlc, "by": person,
                                  "type": "set", "ops": [{"path": path, "op": "=", "value": f"s{n}"}]})
        for person, owned in lines.items():
            owned.insert(0, {"v": 1, "id": f"{person}:0", "at": "2026-12-08T09:00:00+00:00", "hlc": "2026-12-08T09:00:00.000000+00:00",
                             "by": person, "type": "joined", "genesis": "g1", "ops": []})
            with open(os.path.join(log, f"{person}.jsonl"), "w") as f:
                f.writelines(json.dumps(x) + "\n" for x in owned)
        with open(os.path.join(tmp, "podium", "podium.json"), "w") as f:
            json.dump({}, f)
        previous = os.environ.get("PODIUM_ME")
        os.environ["PODIUM_ME"] = "ann"
        self.addCleanup(lambda: os.environ.pop("PODIUM_ME") if previous is None else os.environ.update(PODIUM_ME=previous))
        p = Podium(tmp)

        fastest = min(timed(lambda: logsync.refold(p, lambda content: content)) for _ in range(5))

        self.assertLess(fastest, 200)
        with open(p.path) as f:
            self.assertEqual(json.load(f)["epics"][0]["milestones"][0]["stories"][0]["status"][:1], "s")


def timed(run):
    """Milliseconds `run` takes; the best of several stands for the code, not the machine's load."""
    started = time.perf_counter()
    run()
    return (time.perf_counter() - started) * 1000


if __name__ == "__main__":
    unittest.main()

