"""Tests for the milestone sheet's Assets section (ADR 0016) and artifact names: an artifact's `label` names it, the
section lists what GET /assets answers by kind with a link per format, folds past eight, says how assets get listed
when there are none, and a hosted snapshot lists only the registered artifacts it holds."""
import json
import re
import shutil
import unittest
from datetime import datetime, timedelta, timezone
from html import unescape

from tests.test_hosted import SNAPSHOT, line
from tests.test_page import run_harness

DESK = "Not in this snapshot: open it on the localhost Podium"
RUN = {"project": {"title": "T"}, "orchestrator": {"name": "o", "command": "/o"}, "active": {"epic": "e1", "milestone": "M12"},
       "epics": [{"id": "e1", "title": "E", "milestones": [
           {"id": "M12", "title": "twelve", "status": "todo", "artifacts": [
               {"path": "research/M12-domain-and-flows.png", "label": "Domain model + service data flows"},
               {"path": "research/R11-findings.md"}]},
           {"id": "M13", "title": "thirteen", "status": "todo"}]}]}
HOUR_AGO = (datetime.now(timezone.utc) - timedelta(hours=2, minutes=5)).isoformat()


def asset(name, kind, *paths, exists=True, modified=HOUR_AGO):
    return {"name": name, "kind": kind, "path": paths[0], "modified": modified if exists else None, "exists": exists, "registered": True,
            "formats": [{"path": p, "format": p.rsplit(".", 1)[-1], "exists": exists} for p in paths]}


ASSETS = [asset("Domain model + service data flows", "Domain model", "research/M12-domain-and-flows.html", "research/M12-domain-and-flows.png"),
          asset("R11 findings", "Report", "research/R11-findings.md"),
          asset("Gone", "Other", "gone.md", exists=False)]
SHEET = """(async () => {
  const ms = (id) => S.project.epics[0].milestones.find((m) => m.id === id);
  const out = { tiles: msBody(ms("M12")) };
  await openSheet({ ms: "M12", story: "A2" });
  out.art = $("sheet-head").innerHTML;
  await openSheet({ ms: "M12" });
  out.body = $("sheet-body").innerHTML;
  await openSheet({ ms: "M13" });
  out.empty = $("sheet-body").innerHTML;
  return out;
})()"""


def probed(output):
    return json.loads(next(h for h in output if h.startswith("PROBE "))[len("PROBE "):])


def section(body):
    start = body.find('<div class="sec assets"><h3>Assets</h3>')
    return body[start:body.index('<div class="sec"><h3>Run</h3>')] if start >= 0 else None


@unittest.skipUnless(shutil.which("node"), "needs Node to run the page's script")
class AssetsSection(unittest.TestCase):
    def shown(self, probe=SHEET, assets=ASSETS, **files):
        local = {"podium/podium.json": json.dumps(RUN), "podium/events.jsonl": "",
                 "/info": json.dumps({"runDir": "/run", "repoDir": "/repo", "run": "api", "watching": True, "me": "ann", "people": {},
                                      "orchestrator": RUN["orchestrator"], "stale": False}),
                 "/assets/M12": json.dumps({"milestone": "M12", "assets": assets}), "/assets/M13": json.dumps({"milestone": "M13", "assets": []})}
        r = run_harness({"progress": "{}", "probe": probe, **local, **files}, self.addCleanup)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.output = json.loads(r.stdout)
        return probed(self.output)

    def test_an_artifact_with_only_a_label_is_named_by_it_and_one_with_neither_by_its_file(self):
        shown = self.shown()
        self.assertIn('<span class="title">Domain model + service data flows</span>', shown["tiles"])
        self.assertIn('title="Open Domain model + service data flows"', shown["tiles"])
        self.assertIn('<span class="title">R11-findings.md</span>', shown["tiles"])
        self.assertIn("<h2>R11-findings.md</h2>", shown["art"])

    def test_the_section_follows_about_and_lists_each_asset_by_kind_with_a_link_per_format(self):
        body = self.shown()["body"]
        self.assertLess(body.index("<h3>About</h3>"), body.index("<h3>Assets</h3>"))
        self.assertLess(body.index("<h3>Assets</h3>"), body.index("<h3>Run</h3>"))
        sec = section(body)
        self.assertIn('<span class="akind">Domain model</span>', sec)
        self.assertIn('<a class="aname" href="/research/M12-domain-and-flows.html" target="_blank" rel="noopener" title="Open Domain model + service data flows in a new tab">Domain model + service data flows</a>', sec)
        self.assertIn('<a class="afmt" href="/research/M12-domain-and-flows.png" target="_blank" rel="noopener" title="Open the png in a new tab">png</a>', sec)
        self.assertIn('<a class="aname" data-doc="research/R11-findings.md" data-base="runDir" title="Read R11 findings here">R11 findings</a>', sec)
        self.assertIn("2h ago", sec)
        self.assertIn('<span class="aname missing" title="gone.md is not in the run dir">Gone</span>', sec)

    def test_a_milestone_with_no_assets_says_how_they_get_listed(self):
        self.assertIn('<div class="muted">None yet: M13&#39;s artifacts and the run&#39;s files naming M13 show here</div>', section(self.shown()["empty"]))

    def test_past_eight_assets_the_rest_fold_under_show_all(self):
        many = [asset(f"A{i}", "Report", f"a{i}.md") for i in range(11)]
        probe = """(async () => { await openSheet({ ms: "M12" }); const folded = $("sheet-body").innerHTML;
          LISTENERS.click.forEach((f) => f({ target: { dataset: { assetsAll: "M12" }, closest: (s) => (s === "[data-assets-all]" ? { dataset: { assetsAll: "M12" } } : null) } }));
          return [folded, $("sheet-body").innerHTML]; })()"""
        folded, unfolded = self.shown(probe, many)
        self.assertEqual(section(folded).count('class="arow"'), 8)
        self.assertIn('<button class="ashow" data-assets-all="M12" title="Show all 11 assets">Show all 11</button>', section(folded))
        self.assertEqual(section(unfolded).count('class="arow"'), 11)
        self.assertNotIn("data-assets-all", section(unfolded))

    def test_names_and_paths_from_the_run_are_escaped(self):
        hostile = [asset('"><i id=pwn>x', "Other", 'x"><b>.html')]
        sec = section(self.shown(assets=hostile)["body"])
        self.assertNotIn("<i id=pwn>", sec)
        self.assertNotIn("<b>", sec)


@unittest.skipUnless(shutil.which("node"), "needs Node to run the page's script")
class HostedAssets(unittest.TestCase):
    def test_a_snapshot_lists_only_registered_artifacts_opening_inside_the_page_or_on_a_desk(self):
        files = {**SNAPSHOT["files"], "podium/podium.json": {"text": json.dumps(RUN)}, "podium/events.jsonl": {"text": ""},
                 "research/M12-domain-and-flows.png": {"base64": "aGk=", "type": "image/png"}}
        hosted = {**SNAPSHOT, "files": files, "leftOut": [{"path": "research/R11-findings.md", "reason": "too large"}]}
        r = run_harness({"progress": "{}", "source": hosted, "probe": SHEET}, self.addCleanup)
        self.assertEqual(r.returncode, 0, r.stderr)
        output = json.loads(r.stdout)
        shown = probed(output)
        self.assertFalse([f for f in line(output, "FETCHED") if "/assets/" in f])
        sec = section(shown["body"])
        self.assertIn('href="#M12/doc/research/M12-domain-and-flows.png"', unescape(sec))
        self.assertIn('class="aname inpage"', sec)
        self.assertIn(f'<span class="mocklink missing" data-desk title="{DESK}">R11-findings.md</span>', sec)
        self.assertEqual(sec.count('class="arow"'), 2)
        self.assertIn("None in this snapshot", section(shown["empty"]))


if __name__ == "__main__":
    unittest.main()
