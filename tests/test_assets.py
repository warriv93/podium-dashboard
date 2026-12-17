"""Tests for a milestone's assets (assets.py): its registered artifacts plus the run dir's documents whose path names
the milestone, grouped by stem, newest version only, each with a guessed kind; and GET /assets/<milestone>."""
import json
import os
import shutil
import tempfile
import unittest

from podium_dashboard import assets
from tests.test_server import Server


def milestone(**fields):
    return {"project": {"title": "T"}, "orchestrator": {"name": "o", "command": "/o"}, "active": {"epic": "e", "milestone": "M12"},
            "epics": [{"id": "e", "milestones": [{"id": "M12", "status": "todo", **fields}, {"id": "M120", "status": "todo"}]}]}


class Assets(unittest.TestCase):
    def setUp(self):
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def touch(self, *rels, at=None):
        for rel in rels:
            path = os.path.join(self.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("x")
            if at is not None:
                os.utime(path, (at, at))

    def of(self, data=None, ref="M12"):
        return assets.of_milestone(self.root, data or milestone(), ref)

    def paths(self, found):
        return sorted(a["path"] for a in found)

    def test_finds_documents_whose_path_names_the_milestone_as_a_token_in_any_case(self):
        self.touch("research/M12-domain-and-flows.png", "recon-note-m12.md", "mock/m12/index.html", "briefs/M12.md",
                   "m120-notes.md", "M12x.md", "notes.md", "mock/m120/index.html")
        self.assertEqual(self.paths(self.of()), ["briefs/M12.md", "mock/m12/index.html", "recon-note-m12.md", "research/M12-domain-and-flows.png"])

    def test_skips_tooling_folders_machine_files_fonts_and_files_that_are_not_documents(self):
        self.touch("node_modules/m12.md", ".git/m12.md", "repos/api/m12.md", "worktrees/x/m12.md", "podium/log/m12.md",
                   "podium/stories/M12/S1.md", "podium/handoffs/M12-plan.md", "mock/m12/fonts/inter.svg", "m12.py", "m12.woff2",
                   "superseded-2026-12-16/m12.md", "podium/plans/M12.html")
        self.assertEqual(self.paths(self.of()), ["podium/plans/M12.html"])

    def test_keeps_json_only_beside_an_html_of_the_same_stem(self):
        self.touch("event-model-m12.html", "event-model-m12.json", "m12-data.json")
        found = self.of()
        self.assertEqual([[f["path"] for f in a["formats"]] for a in found], [["event-model-m12.html", "event-model-m12.json"]])

    def test_a_registered_artifact_takes_its_label_and_merges_with_the_files_of_its_stem_html_first(self):
        self.touch("research/M12-domain-and-flows.png", "research/M12-domain-and-flows.html", "research/R11-findings.md")
        found = self.of(milestone(artifacts=[{"path": "research/M12-domain-and-flows.png", "label": "Domain model + service data flows"},
                                             {"path": "research/R11-findings.md", "label": "R11 findings"}]))
        byname = {a["name"]: a for a in found}
        self.assertEqual(set(byname), {"Domain model + service data flows", "R11 findings"})
        flows = byname["Domain model + service data flows"]
        self.assertEqual([f["format"] for f in flows["formats"]], ["html", "png"])
        self.assertEqual(flows["path"], "research/M12-domain-and-flows.html")
        self.assertTrue(flows["registered"] and flows["exists"])
        self.assertEqual((flows["kind"], byname["R11 findings"]["kind"]), ("Domain model", "Report"))

    def test_a_registered_path_found_again_by_discovery_is_listed_once(self):
        self.touch("recon-note-m12.md")
        found = self.of(milestone(artifacts=[{"name": "Recon note M12", "path": "recon-note-m12.md", "phase": "recon"},
                                             {"name": "dupe", "path": "./recon-note-m12.md"}]))
        self.assertEqual([(a["name"], a["path"]) for a in found], [("Recon note M12", "recon-note-m12.md")])

    def test_the_milestones_mock_brief_and_spec_count_as_registered(self):
        self.touch("mock/u15/index.html", "mock/u15/event-model.html", "briefs/U15.md")
        data = milestone(mock={"path": "mock/u15/index.html"}, spec="briefs/U15.md")
        data["epics"][0]["milestones"][0]["id"] = "U15"
        found = {a["path"]: a for a in self.of(data, "U15")}
        self.assertEqual(set(found), {"mock/u15/index.html", "mock/u15/event-model.html", "briefs/U15.md"})
        self.assertEqual((found["mock/u15/index.html"]["kind"], found["mock/u15/event-model.html"]["kind"], found["briefs/U15.md"]["kind"]),
                         ("Mock", "Event model", "Brief"))
        self.assertEqual(found["mock/u15/index.html"]["name"], "u15")
        self.assertEqual(found["mock/u15/event-model.html"]["name"], "event model")

    def test_a_registered_file_under_podium_resolves_there_and_a_missing_one_says_so(self):
        self.touch("podium/plans/M15.html")
        found = {a["name"]: a for a in self.of(milestone(artifacts=[{"name": "Plan", "path": "plans/M15.html"}, {"name": "Gone", "path": "gone.md"}]))}
        self.assertEqual((found["Plan"]["path"], found["Plan"]["exists"]), ("podium/plans/M15.html", True))
        self.assertEqual((found["Gone"]["path"], found["Gone"]["exists"], found["Gone"]["modified"]), ("gone.md", False, None))

    def test_keeps_only_the_newest_of_names_that_differ_by_a_version_or_date_suffix(self):
        self.touch("m12-sketch-v1.html", at=1_000_000)
        self.touch("m12-sketch-v2.html", "m12-sketch-v2.png", at=2_000_000)
        self.touch("m12-report-2026-12-16.md", at=3_000_000)
        self.touch("m12-report-2026-12-17.md", at=4_000_000)
        found = self.of()
        self.assertEqual(sorted(f["path"] for a in found for f in a["formats"]), ["m12-report-2026-12-17.md", "m12-sketch-v2.html", "m12-sketch-v2.png"])

    def test_each_asset_says_when_it_last_changed(self):
        self.touch("m12.md", at=1_700_000_000)
        self.assertEqual(self.of()[0]["modified"], "2023-11-14T22:13:20+00:00")

    def test_a_milestone_held_twice_is_found_by_its_ref(self):
        data = milestone(artifacts=[{"name": "a", "path": "a.md"}])
        data["epics"].append({"id": "us2", "milestones": [{"id": "M12", "status": "todo", "artifacts": [{"name": "b", "path": "b.md"}]}]})
        self.assertEqual([a["name"] for a in self.of(data, "M12@us2")], ["b"])
        with self.assertRaises(assets.Ambiguous):
            self.of(data, "M12")
        with self.assertRaises(assets.NotFound):
            self.of(data, "M99")

    def test_stops_at_the_depth_and_file_caps(self):
        self.touch("a/b/c/d/e/f/g/h/m12.md", "m12.md")
        self.assertEqual(self.paths(self.of()), ["m12.md"])
        self.touch(*[f"many/f{i}.md" for i in range(30)])
        self.assertLessEqual(len(assets.scan(self.root, limit=10)), 10)


class Kind(unittest.TestCase):
    def test_guesses_the_kind_from_the_name_and_path_then_the_phase(self):
        cases = [("Domain model + service data flows", "research/M12-domain-and-flows.png", None, "Domain model"),
                 ("u15", "mock/u15/index.html", None, "Mock"),
                 ("event model", "mock/u15/event-model.html", None, "Event model"),
                 ("story", "domain-stories/m12/a.egn", None, "Domain model"),
                 ("R11 findings", "research/R11-findings.md", None, "Report"),
                 ("Recon note M12", "recon-note-m12.md", "recon", "Recon"),
                 ("Ledger M12", "state-m12.md", "recon", "Recon"),
                 ("Spec brief M12", "spec-brief-m12.md", "spec", "Spec"),
                 ("Architecture", "architecture-m5.md", None, "Design"),
                 ("Sketch: M2 moved", "m2/order-service-move.png", None, "Design"),
                 ("Plan", "podium/plans/M15.html", None, "Spec"),
                 ("U15", "briefs/U15.md", None, "Brief"),
                 ("Contract (core)", "contract-core.cmds", "architecture", "Design"),
                 ("statement", "m12-statement.md", None, "Other")]
        for name, path, phase, kind in cases:
            with self.subTest(path=path):
                self.assertEqual(assets.kind_of(name, path, phase), kind)


class Endpoint(Server):
    def test_answers_the_milestones_assets_and_404_or_409_for_a_ref_it_cannot_name(self):
        with open(os.path.join(self.run_dir, "recon-note-m2.md"), "w") as f:
            f.write("# r")
        data = json.loads(json.dumps(milestone()))
        data["epics"][0]["milestones"][0]["id"] = "M2"
        data["epics"].append({"id": "us2", "milestones": [{"id": "M4", "status": "todo"}]})
        data["epics"].append({"id": "us3", "milestones": [{"id": "M4", "status": "todo"}]})
        self.serve(data)
        status, body = self.call("GET", "/assets/M2")
        self.assertEqual(status, 200)
        self.assertEqual([(a["name"], a["kind"], a["path"]) for a in body["assets"]], [("recon note m2", "Recon", "recon-note-m2.md")])
        self.assertEqual(self.call("GET", "/assets/M99")[0], 404)
        self.assertEqual(self.call("GET", "/assets/M4")[0], 409)


if __name__ == "__main__":
    unittest.main()
