"""Tests for `podium artifact`: the Podium page built with the run's files inlined under a size budget, and the record
of its last publish in `project.artifact`."""
import base64
import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from podium_dashboard import artifact, cli, version  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
MINE, THEIRS = "a" * 40, "b" * 40


def story(sid, status):
    return {"id": sid, "status": status, "deps": [], "brief": f"briefs/{sid}.md"}


def run_data():
    return {"project": {"title": "Team invites"}, "active": {"epic": "e1", "milestone": "M2"},
            "epics": [{"id": "e1", "mock": {"path": "mock/epic.html"},
                       "domainStories": {"stories": [{"path": "domain-stories/e1/flow.egn.svg", "spec": "domain-stories/e1/flow.story.json"}]},
                       "milestones": [
                           {"id": "M1", "status": "done", "artifacts": [{"name": "Notes", "path": "notes/one.md"}, {"name": "Both", "path": "shared.md"}],
                            "stories": [{**story("S1", "done"), "brief": "briefs/m1-s1.md"}]},
                           {"id": "M2", "status": "working", "artifacts": [{"name": "Both", "path": "shared.md"}, {"name": "Two", "path": "notes/two.md"}],
                            "stories": [{**story("S1", "working"), "brief": "briefs/m2-s1.md"}, story("S2", "approval"), story("S3", "todo"), story("S4", "done")]},
                           {"id": "M3", "status": "dropped", "stories": []},
                           {"id": "M5", "status": "moved", "stories": []}]},
                      {"id": "e2", "mock": {"path": "mock/other-epic.html"},
                       "domainStories": {"stories": [{"path": "domain-stories/e2/flow.egn.svg"}]},
                       "milestones": [{"id": "M4", "status": "done", "stories": []}]}]}


class ArtifactCase(unittest.TestCase):
    def setUp(self):
        self.run = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.run)
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.pop("PODIUM_DIR", None)
        os.environ.update({"PODIUM_ME": "ann", "HOME": self.run, "PODIUM_HUMAN": os.path.join(self.run, "human.json")})
        self.stub(version, "running", lambda: (MINE, "https://github.com/o/podium"))
        self.stub(version, "behind", lambda url, commit, head: 0)
        self.write("podium/podium.json", json.dumps(run_data()))
        self.write("podium/events.jsonl", '{"at": "2026-12-01T10:00:00+00:00", "type": "planned", "milestone": "M2"}\n')

    def stub(self, owner, name, value):
        patched = unittest.mock.patch.object(owner, name, value)
        patched.start()
        self.addCleanup(patched.stop)

    def write(self, rel, content, mtime=None):
        path = os.path.join(self.run, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb" if isinstance(content, bytes) else "w", **({} if isinstance(content, bytes) else {"newline": ""})) as f:
            f.write(content)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def podium(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["--dir", self.run, "artifact", *args])
        return out.getvalue().strip().splitlines()

    def built(self, path=None):
        with open(path or os.path.join(self.run, "podium", "artifact.html"), encoding="utf-8") as f:
            return f.read()

    def snapshot(self, page=None):
        page = page if page is not None else self.built()
        found = re.search(r"const BAKED_SOURCE = (.*);\n", page)
        self.assertIsNotNone(found, "BAKED_SOURCE is not inlined")
        return json.loads(found.group(1))

    def left_out(self, config):
        return {x["path"]: x["reason"] for x in config["leftOut"]}

    def state(self):
        with open(os.path.join(self.run, "podium", "podium.json")) as f:
            return json.load(f)


class Bundle(ArtifactCase):
    def test_the_build_replaces_the_baked_source_with_a_snapshot_whose_files_read_back_byte_equal(self):
        text = "# Notes\r\nåäö — ✓\n"
        self.write("run-context.md", text)
        self.write("mock/m2/screen.png", PNG)
        self.podium("build")
        config = self.snapshot()
        self.assertEqual(config["kind"], "snapshot")
        self.assertEqual(config["by"], "ann")
        self.assertEqual(config["files"]["run-context.md"]["text"].encode(), text.encode())
        self.assertEqual(config["files"]["mock/m2/screen.png"], {"base64": base64.b64encode(PNG).decode(), "type": "image/png"})
        self.assertNotIn("const BAKED_SOURCE = null;", self.built())
        self.assertIn("podium/podium.json", config["files"])
        self.assertIn("podium/events.jsonl", config["files"])

    def test_machine_local_files_and_handoffs_never_go_in(self):
        for name in ("requests.jsonl", "watcher.json", "cursor.json", "handoffs.json"):
            self.write(f"podium/{name}", "{}\n")
        self.podium("build")
        config = self.snapshot()
        for name in ("requests.jsonl", "watcher.json", "cursor.json", "handoffs.json"):
            self.assertNotIn(f"podium/{name}", config["files"])
            self.assertNotIn(f"podium/{name}", self.left_out(config))

    def test_a_plan_page_linked_from_outside_the_run_stays_out(self):
        outside = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        with open(os.path.join(outside, "secret.html"), "w") as f:
            f.write("SECRET")
        os.symlink(os.path.join(outside, "secret.html"), os.path.join(self.run, "plan-m2.html"))
        self.podium("build")
        self.assertNotIn("plan-m2.html", self.snapshot()["files"])
        self.assertNotIn("SECRET", self.built())

    def test_the_events_go_in_even_when_the_sync_lists_leave_them_out(self):
        data = {**run_data(), "sync": {"include": ["*.md"]}}
        self.write("podium/podium.json", json.dumps(data))
        self.podium("build")
        self.assertIn("podium/events.jsonl", self.snapshot()["files"])

    def test_the_built_page_never_carries_an_earlier_build(self):
        out = os.path.join(self.run, "plan-snapshot.html")
        self.podium("build", "--out", out)
        self.write("research/new.md", "new\n")
        self.podium("build", "--out", out)
        self.assertNotIn("plan-snapshot.html", self.snapshot(self.built(out))["files"])

    def test_only_the_progress_files_of_stories_working_or_awaiting_approval_go_in(self):
        for sid in ("S1", "S2", "S3", "S4"):
            self.write(f"podium/stories/M2/{sid}.progress", f"2026-12-01T10:00:00+00:00 STARTED {sid}\n")
        self.podium("build")
        files = self.snapshot()["files"]
        self.assertIn("podium/stories/M2/S1.progress", files)
        self.assertIn("podium/stories/M2/S2.progress", files)
        self.assertNotIn("podium/stories/M2/S3.progress", files)
        self.assertNotIn("podium/stories/M2/S4.progress", files)

    def test_finished_milestones_files_are_left_out_and_unfinished_and_run_wide_ones_go_in(self):
        finished = ["recon-note-m1.md", "plan-m1.html", "spec/m1/spec.md", "spec/m1/deep/tasks.md", "mock/m1/index.html",
                    "notes/one.md", "briefs/m1-s1.md", "podium/stories/M1/S1.progress",
                    "recon-note-m3.md", "recon-note-m5.md", "mock/other-epic.html", "domain-stories/e2/flow.egn.svg"]
        kept = ["recon-note-m2.md", "plan-m2.html", "spec/m2/spec.md", "mock/m2/index.html", "notes/two.md", "briefs/m2-s1.md",
                "podium/stories/M2/S1.progress", "research/x.md", "run-context.md", "shared.md",
                "mock/epic.html", "domain-stories/e1/flow.egn.svg", "domain-stories/e1/flow.story.json"]
        for rel in finished + kept:
            self.write(rel, f"{rel}\n")
        self.podium("build")
        config = self.snapshot()
        for rel in finished:
            self.assertEqual(self.left_out(config).get(rel), "finished", rel)
            self.assertNotIn(rel, config["files"], rel)
        for rel in kept:
            self.assertEqual(config["files"].get(rel, {}).get("text"), f"{rel}\n", rel)
        self.assertEqual(len(config["leftOut"]), len(finished))

    def test_over_budget_the_oldest_raster_images_are_left_out_first_and_text_files_never_are(self):
        big = "x" * 40_000
        self.write("research/big.md", big)
        for i, name in enumerate(["mock/m2/old.png", "mock/m2/middle.png", "mock/m2/new.png"]):
            self.write(name, PNG * 20, mtime=1_700_000_000 + i * 1000)
        self.write("mock/m2/drawing.svg", "<svg/>\n", mtime=1_600_000_000)
        image = len(base64.b64encode(PNG * 20))
        self.podium("build")
        full = len(self.built().encode())
        budget = full - image - 1000
        self.podium("build", "--budget", str(budget / (1024 * 1024)))
        config = self.snapshot()
        self.assertEqual(self.left_out(config), {"mock/m2/old.png": "size", "mock/m2/middle.png": "size"})
        self.assertIn("mock/m2/new.png", config["files"])
        self.assertIn("mock/m2/drawing.svg", config["files"])
        self.assertEqual(config["files"]["research/big.md"]["text"], big)
        self.assertLessEqual(len(self.built().encode()), budget)

    def test_the_built_page_loads_no_script_from_a_server(self):
        self.podium("build")
        self.assertNotRegex(self.built(), r"<script[^>]*\ssrc=")

    def test_the_built_page_carries_the_seasonal_layer_and_its_animations_inline(self):
        self.podium("build")
        page = self.built()
        self.assertIn("window.podiumSnowpack =", page)
        self.assertIn("window.podiumSeasonAssets =", page)
        self.assertIn('"reindeer.json":', page)
        self.assertIn("const ASSETS = \"/podium-season/\"", page)

    def test_a_file_that_would_close_the_script_leaves_one_closing_tag_and_reads_back_unchanged(self):
        hostile = "</script><script>alert(1)</script>   & <!-- -->"
        self.write("research/hostile.md", hostile)
        self.podium("build")
        page = self.built()
        self.assertEqual(page.count("</script>"), artifact.template_page("Team invites").count("</script>"))
        self.assertNotIn(" ", page)
        self.assertEqual(self.snapshot(page)["files"]["research/hostile.md"]["text"], hostile)


class Build(ArtifactCase):
    def test_the_built_page_is_titled_with_the_project(self):
        self.podium("build")
        self.assertIn("<title>Podium · Team invites</title>", self.built())

    def test_a_project_title_with_markup_is_escaped_in_the_page_title(self):
        data = run_data()
        data["project"]["title"] = "Tags <b> & co"
        self.write("podium/podium.json", json.dumps(data))
        self.podium("build")
        self.assertIn("<title>Podium · Tags &lt;b&gt; &amp; co</title>", self.built())

    def test_a_run_never_published_prints_publish_new_with_the_title_size_and_left_out_count(self):
        self.write("recon-note-m1.md", "done\n")
        [line] = self.podium("build")
        path = os.path.join(self.run, "podium", "artifact.html")
        self.assertEqual(line, f"PUBLISH {path} Podium · Team invites new {os.path.getsize(path)} left-out=1")

    def test_out_writes_the_page_where_it_says(self):
        out = os.path.join(self.run, "elsewhere.html")
        [line] = self.podium("build", "--out", out)
        self.assertTrue(line.startswith(f"PUBLISH {out} "))
        self.snapshot(self.built(out))

    def test_record_stores_the_publish_and_the_next_build_is_current(self):
        self.podium("build")
        self.assertEqual(self.podium("record", "https://claude.ai/a/1"), ["RECORDED https://claude.ai/a/1"])
        recorded = self.state()["project"]["artifact"]
        self.assertEqual(set(recorded), {"url", "by", "at", "publishedFrom", "digest"})
        self.assertEqual((recorded["url"], recorded["by"], recorded["publishedFrom"]), ("https://claude.ai/a/1", "ann", MINE))
        with open(os.path.join(self.run, "podium", "events.jsonl")) as f:
            self.assertEqual(json.loads(f.read().splitlines()[-1])["type"], "artifact")
        self.assertEqual(self.podium("build"), ["CURRENT https://claude.ai/a/1"])

    def test_a_changed_run_prints_publish_changed(self):
        self.podium("build")
        self.podium("record", "https://claude.ai/a/1")
        self.write("research/new.md", "new\n")
        [line] = self.podium("build")
        self.assertRegex(line, r"^PUBLISH \S+ Podium · Team invites changed \d+ left-out=0$")

    def test_record_keeps_the_digest_of_the_page_built_so_images_left_out_for_size_still_read_current(self):
        self.write("mock/m2/a.png", PNG * 20)
        self.write("research/x.md", "x\n")
        self.podium("build")
        budget = (len(self.built().encode()) - 1000) / (1024 * 1024)
        self.podium("build", "--budget", str(budget))
        self.podium("record", "https://claude.ai/a/1")
        self.assertEqual(self.podium("build", "--budget", str(budget)), ["CURRENT https://claude.ai/a/1"])

    def test_a_change_made_after_the_build_still_needs_a_publish_after_record(self):
        self.podium("build")
        self.write("research/late.md", "late\n")
        self.podium("record", "https://claude.ai/a/1")
        [line] = self.podium("build")
        self.assertTrue(line.startswith("PUBLISH "), line)

    def test_a_run_whose_events_are_all_artifact_events_builds(self):
        self.write("podium/events.jsonl", '{"at": "2026-12-01T10:00:00+00:00", "type": "artifact"}\n')
        self.assertTrue(self.podium("build")[0].startswith("PUBLISH "))

    def test_record_before_any_build_says_to_build_first(self):
        with self.assertRaises(SystemExit) as e:
            self.podium("record", "https://claude.ai/a/1")
        self.assertIn("artifact build", str(e.exception.code))

    def test_a_run_marked_stale_before_its_first_publish_still_prints_publish_new(self):
        self.podium("stale")
        [line] = self.podium("build")
        self.assertRegex(line, r" new \d+ left-out=")

    def test_a_budget_that_is_no_number_gives_the_usage(self):
        with self.assertRaises(SystemExit) as e:
            self.podium("build", "--budget", "12MiB")
        self.assertIn("artifact build", str(e.exception.code))

    def test_record_clears_stale_since(self):
        self.podium("stale")
        self.podium("build")
        self.podium("record", "https://claude.ai/a/1")
        self.assertNotIn("staleSince", self.state()["project"]["artifact"])

    def test_an_install_behind_the_one_that_published_prints_older_and_writes_no_file(self):
        self.podium("build")
        self.podium("record", "https://claude.ai/a/1")
        os.remove(os.path.join(self.run, "podium", "artifact.html"))
        self.stub(version, "running", lambda: (THEIRS, "https://github.com/o/podium"))
        self.stub(version, "behind", lambda url, commit, head: 3 if (commit, head) == (THEIRS, MINE) else 0)
        self.write("research/new.md", "new\n")
        self.assertEqual(self.podium("build"), [f"OLDER https://claude.ai/a/1 {MINE}"])
        self.assertFalse(os.path.exists(os.path.join(self.run, "podium", "artifact.html")))

    def test_a_run_over_budget_with_every_raster_image_left_out_prints_toobig_and_writes_no_file(self):
        self.write("research/big.md", "x" * 200_000)
        self.write("mock/m2/a.png", PNG)
        budget = 100_000 / (1024 * 1024)
        [line] = self.podium("build", "--budget", str(budget))
        self.assertRegex(line, rf"^TOOBIG \d+ {int(budget * 1024 * 1024)}$")
        self.assertGreater(int(line.split()[1]), 200_000)
        self.assertFalse(os.path.exists(os.path.join(self.run, "podium", "artifact.html")))

    def test_stale_says_it_once_then_stays_stale(self):
        self.podium("build")
        self.podium("record", "https://claude.ai/a/1")
        self.assertEqual(self.podium("stale"), ["STALE-NEW"])
        since = self.state()["project"]["artifact"]["staleSince"]
        self.assertEqual(self.podium("stale"), ["STALE"])
        self.assertEqual(self.state()["project"]["artifact"]["staleSince"], since)


if __name__ == "__main__":
    unittest.main()
