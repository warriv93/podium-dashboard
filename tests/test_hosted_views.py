"""Tests for the views of a hosted podium.html: mock links, HTML previews and domain stories open inside the page, or say they are on a desk only."""
import json
import re
import shutil
import unittest
from html import unescape

from tests.test_hosted import SNAPSHOT, line
from tests.test_page import PAGE, run_harness

PILL_TITLE = "Not in this snapshot: open it on the localhost Podium"
HOSTILE = 'mock/a"<b>#x y/i.html'
ROUTE = "#M1/doc/mock/m1/index.html"
BLOB = "blob:text/html|<p>m1</p>"
SANDBOX = 'sandbox="allow-scripts allow-popups"'
RUN = {
    "project": {"title": "T"}, "orchestrator": {"name": "o", "command": "/o"}, "active": {"epic": "e1", "milestone": "M1"},
    "epics": [
        {"id": "e1", "title": "E1", "mock": {"path": "mock/epic/index.html"}, "milestones": [
            {"id": "M1", "title": "in", "status": "working", "mock": {"path": "mock/m1/index.html", "url": "https://claude.ai/p/1"},
             "stories": [{"id": "S1", "title": "one", "status": "done"}]},
            {"id": "M2", "title": "left out", "status": "todo", "mock": {"path": "mock/left-out.html"}, "stories": [{"id": "S2", "title": "two", "status": "todo"}]},
            {"id": "M3", "title": "repo", "status": "todo", "mock": {"path": "../feature/mock/x.html"}, "stories": [{"id": "S3", "title": "three", "status": "todo"}]},
            {"id": "M4", "title": "published", "status": "todo", "mock": {"url": "https://claude.ai/p/4"}, "stories": [{"id": "S4", "title": "four", "status": "todo"}]},
            {"id": "M5", "title": "hostile", "status": "todo", "mock": {"path": HOSTILE}, "stories": [{"id": "S5", "title": "five", "status": "todo"}]},
            {"id": "M6", "title": "artifacts", "status": "todo", "artifacts": [
                {"name": "notes", "path": "mock/m1/index.html"}, {"name": "big", "path": "spec/big.md"}]},
            {"id": "M7", "title": "under podium", "status": "todo", "mock": {"path": "./mock/m7/index.html"}},
            {"id": "M8", "title": "left out, published", "status": "todo", "mock": {"path": "mock/left-out.html", "url": "https://claude.ai/p/8"}},
            {"id": "M9", "title": "picture", "status": "todo", "mock": {"path": "mock/m9/screen.png"}}],
         "domainStories": {"questions": "domain-stories/e1/questions.md", "stories": [
             {"title": "in", "path": "domain-stories/e1/a.egn.svg"}, {"title": "out", "path": "domain-stories/e1/gone.egn.svg"}]}}]}
FILES = {"podium/podium.json": json.dumps(RUN), "podium/events.jsonl": ""}
HOSTED = {**SNAPSHOT, "files": {**SNAPSHOT["files"], **{k: {"text": v} for k, v in FILES.items()},
                                "mock/m1/index.html": {"text": "<p>m1</p>", "type": "text/html"}, "plan-m1.html": {"text": "<p>plan</p>", "type": "text/html"},
                                "domain-stories/e1/a.egn.svg": {"text": "<svg/>", "type": "image/svg+xml"}, "mock/epic/index.html": {"text": "<p>e</p>"},
                                HOSTILE: {"text": "<p>h</p>"}, "domain-stories/e1/questions.md": {"text": "# Q"},
                                "podium/mock/m7/index.html": {"text": "<p>m7</p>", "type": "text/html"},
                                "mock/m9/screen.png": {"base64": "aGk=", "type": "image/png"}},
          "leftOut": [{"path": "mock/left-out.html", "reason": "too large"}, {"path": "late.html", "reason": "too large"},
                    {"path": "domain-stories/e1/gone.egn.svg", "reason": "too large"}, {"path": "spec/big.md", "reason": "too large"}]}
SHOWN = """(async () => {
  const ms = (id) => S.project.epics[0].milestones.find((m) => m.id === id), out = {};
  S.sel = { ms: "M1" };
  out.card = Object.fromEntries(["M1", "M2", "M3", "M4", "M5", "M7", "M8"].map((id) => [id, mockBtn(ms(id))]));
  out.epic = mockBtn(S.project.epics[0]);
  out.inline = md("See mock/m1/index.html and mock/left-out.html");
  out.folder = mockLink("mock/m1/", "m1");
  S.sel = { epic: "e1" };
  out.fromEpic = mockLink("mock/m1/index.html", "m1");
  S.sel = { ms: "M1" };
  out.fileLink = fileLink("mock/m1/index.html", "repoDir");
  for (const id of ["M1", "M2", "M3", "M4", "M5"]) { await openSheet({ ms: id }); out["sheet" + id] = $("sheet-body").innerHTML; }
  out.artifacts = msBody(ms("M6"));
  return out;
})()"""

CLICK = """const click = (sel) => LISTENERS.click[0]({ target: { closest: (s) => (s === sel ? { dataset: {} } : null) } });"""
OPEN_PLAN = CLICK + """
  S.sel = null; S.back = [];
  await openDoc("plan-m1.html");
  const out = { opened: $("sheet-body").innerHTML, head: $("sheet-head").innerHTML };
  const before = $("sheet-body").innerHTML;
  click("[data-full]");
  out.full = [S.full, $("sheet").classes.has("full"), $("sheet-body").innerHTML === before];
  click("[data-unfull]");
  out.unfull = [S.full, $("sheet").classes.has("full")];
  click("[data-full]"); onEscape();
  out.escaped = [S.full, $("sheet").classes.has("full"), !!S.doc];
  click("[data-full]"); await openDoc("mock/m1/index.html");
  out.otherDoc = [S.full, $("sheet").classes.has("full")];
  click("[data-full]"); await openSheet({ ms: "M2" });
  out.otherSheet = [S.full, $("sheet").classes.has("full")];
  await openDoc("late.html");
  out.leftOut = $("sheet-body").innerHTML;
  await openSheet({ ms: "M6", story: "A1" });
  out.artifact = $("sheet-body").innerHTML;
  return out;
"""
SAME_LINK_TWICE = """(async () => {
  location.hash = "%s"; await followHash(location.hash);
  const first = S.doc?.path; closeSheet();
  await followHash(location.hash);
  return [first, S.doc?.path];
})()""" % ROUTE
OPEN_PICTURE = """(async () => { S.sel = { ms: "M9" }; S.back = []; await openDoc("mock/m9/screen.png"); return $("sheet-body").innerHTML; })()"""
SHOW_DS = """(() => { S.ds = { id: "e1", tab: 0 }; renderDs(); const a = $("ds-view").innerHTML;
  S.ds.tab = 1; renderDs(); return [a, $("ds-view").innerHTML]; })()"""


def hrefs(html):
    return re.findall(r'href="([^"]*)"', unescape(html))


@unittest.skipUnless(shutil.which("node"), "needs Node to run the page's script")
class MockLinks(unittest.TestCase):
    def shown(self, **files):
        r = run_harness({"progress": "{}", "localStorage": {"podium-hide-finished:api": "0"}, "probe": SHOWN, **files}, self.addCleanup)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.output = json.loads(r.stdout)
        return line(self.output, "PROBE")

    def hosted(self):
        return self.shown(source=HOSTED)

    def local(self):
        return self.shown(**FILES)

    def assertPill(self, html):
        self.assertIn('data-desk', html)
        self.assertIn(f'title="{PILL_TITLE}"', html)
        self.assertNotRegex(html, r'<a class="(?:file mono )?mock(?:link|btn)')

    def test_the_card_the_sheet_and_an_inline_reference_open_the_mock_inside_the_page(self):
        shown = self.hosted()
        self.assertEqual(hrefs(shown["card"]["M1"]), [ROUTE])
        self.assertIn(ROUTE, hrefs(shown["sheetM1"]))
        self.assertEqual(hrefs(shown["inline"])[0], ROUTE)
        self.assertEqual(hrefs(shown["fileLink"]), [ROUTE])
        for html in (shown["card"]["M1"], shown["inline"], shown["fileLink"]):
            self.assertNotIn("target=", html.split("left-out")[0])
        self.assertNotRegex(shown["sheetM1"], r'<a class="prlink" href="#M1/doc[^>]*target=')

    def test_a_mock_left_out_or_outside_the_run_shows_the_pill_and_no_link(self):
        shown = self.hosted()
        for html in (shown["card"]["M2"], shown["card"]["M3"]):
            self.assertPill(html)
            self.assertEqual(hrefs(html), [])
        for key in ("sheetM2", "sheetM3"):
            row = re.search(r"<dt>Mock</dt><dd>(.*?)</dd>", shown[key]).group(1)
            self.assertPill(row)
            self.assertEqual(hrefs(row), [])
        self.assertIn(f'<span class="mocklink missing" data-desk title="{PILL_TITLE}">mock/left-out.html</span>', shown["inline"])

    def test_an_epic_mock_links_the_epic_route(self):
        self.assertEqual(hrefs(self.hosted()["epic"]), ["#epic/e1/doc/mock/epic/index.html"])

    def test_an_inline_mock_in_an_epic_doc_links_the_epic_route(self):
        self.assertEqual(hrefs(self.hosted()["fromEpic"]), ["#epic/e1/doc/mock/m1/index.html"])

    def test_a_folder_reference_links_its_index_page(self):
        self.assertEqual(hrefs(self.hosted()["folder"]), [ROUTE])

    def test_a_mock_bundled_under_podium_with_a_dot_path_is_reachable_by_a_clean_route(self):
        self.assertEqual(hrefs(self.hosted()["card"]["M7"]), ["#M7/doc/mock/m7/index.html"])

    def test_a_mock_left_out_with_a_published_link_opens_the_published_mock(self):
        card = self.hosted()["card"]["M8"]
        self.assertEqual(hrefs(card), ["https://claude.ai/p/8"])
        self.assertNotIn("data-desk", card)

    def test_a_mock_with_only_a_url_stays_external_and_a_path_keeps_its_published_link(self):
        shown = self.hosted()
        self.assertEqual(hrefs(shown["card"]["M4"]), ["https://claude.ai/p/4"])
        self.assertIn('target="_blank"', shown["card"]["M4"])
        self.assertIn("https://claude.ai/p/4", hrefs(shown["sheetM4"]))
        self.assertIn("https://claude.ai/p/1", hrefs(shown["sheetM1"]))
        self.assertIn("published ↗", shown["sheetM1"])

    def test_a_hosted_mock_link_makes_no_request(self):
        self.hosted()
        self.assertEqual(line(self.output, "FETCHED"), [])

    def test_an_artifact_the_snapshot_left_out_carries_the_pill_on_its_card(self):
        cards = self.hosted()["artifacts"].split('<div class="node')[1:]
        self.assertNotIn("data-desk", cards[0])
        self.assertPill(cards[1])

    def test_a_hostile_path_is_encoded_per_segment_and_adds_no_markup(self):
        shown = self.hosted()
        route = "#M5/doc/mock/a%22%3Cb%3E%23x%20y/i.html"
        self.assertEqual(hrefs(shown["card"]["M5"]), [route])
        self.assertIn(route, hrefs(shown["sheetM5"]))
        for html in (shown["card"]["M5"], shown["sheetM5"]):
            self.assertNotIn("<b>", html)

    def test_the_local_page_links_the_run_in_a_new_tab_and_checks_each_mock(self):
        shown = self.local()
        self.assertEqual(hrefs(shown["card"]["M1"]), ["/mock/m1/index.html"])
        self.assertIn('target="_blank"', shown["card"]["M1"])
        self.assertIn("/mock/m1/index.html", hrefs(shown["sheetM1"]))
        self.assertEqual(hrefs(shown["card"]["M3"]), ["/repo/feature/mock/x.html"])
        self.assertIn('<a class="mocklink" href="/mock/m1/index.html" target="_blank"', shown["inline"])
        self.assertNotIn("data-desk", json.dumps(shown))
        self.assertIn("/mock/m1/index.html", line(self.output, "FETCHED"))


@unittest.skipUnless(shutil.which("node"), "needs Node to run the page's script")
class HtmlPreviewAndStories(unittest.TestCase):
    def run_probe(self, probe, **files):
        r = run_harness({"progress": "{}", "localStorage": {"podium-hide-finished:api": "0"}, "probe": probe, **files}, self.addCleanup)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.output = json.loads(r.stdout)
        return line(self.output, "PROBE")

    def hosted(self, probe):
        return self.run_probe(probe, source=HOSTED)

    def test_a_hosted_html_doc_previews_from_the_snapshot_address_with_no_new_tab_link(self):
        shown = self.hosted("(async () => {" + OPEN_PLAN + "})()")
        html = shown["opened"]
        self.assertIn(f'<iframe {SANDBOX} referrerpolicy="no-referrer" src="blob:text/html|<p>plan</p>"', unescape(html))
        self.assertNotIn("Open in a new tab", html)
        self.assertIn("data-full", html)
        self.assertEqual(line(self.output, "FETCHED"), [])

    def test_the_full_view_covers_the_viewport_until_back_escape_or_another_sheet(self):
        shown = self.hosted("(async () => {" + OPEN_PLAN + "})()")
        self.assertEqual(shown["full"], [True, True, True])
        self.assertIn("← Back", shown["opened"])
        self.assertEqual(shown["unfull"], [False, False])
        self.assertEqual(shown["escaped"], [False, False, True])
        self.assertEqual(shown["otherDoc"], [False, False])
        self.assertEqual(shown["otherSheet"], [False, False])

    def test_an_html_doc_left_out_of_the_snapshot_says_it_is_not_there(self):
        shown = self.hosted("(async () => {" + OPEN_PLAN + "})()")
        self.assertIn("On a desk only", shown["leftOut"])
        self.assertNotIn("<iframe", shown["leftOut"])

    def test_following_the_same_link_again_reopens_it(self):
        self.assertEqual(self.hosted(SAME_LINK_TWICE), ["mock/m1/index.html", "mock/m1/index.html"])

    def test_a_picture_mock_previews_as_an_image(self):
        html = self.hosted(OPEN_PICTURE)
        self.assertEqual(re.findall(r'<img src="([^"]*)"', html), ["blob:image/png|hi"])

    def test_a_mock_artifact_opens_the_same_preview(self):
        shown = self.hosted("(async () => {" + OPEN_PLAN + "})()")
        self.assertIn(f'<iframe {SANDBOX}', shown["artifact"])
        self.assertIn("Full view", shown["artifact"])

    def test_a_hosted_story_picture_and_download_come_from_the_snapshot(self):
        picture, _ = self.hosted(SHOW_DS)
        self.assertEqual(re.findall(r'<img src="([^"]*)"', picture), ["blob:image/svg+xml|<svg/>"])
        download = re.search(r'<a [^>]*href="blob:image/svg\+xml\|<svg/>"[^>]*>', picture).group(0)
        self.assertIn('download="a.egn.svg"', download)
        self.assertEqual(line(self.output, "FETCHED"), [])

    def test_open_questions_links_the_doc_route_in_the_page(self):
        picture, _ = self.hosted(SHOW_DS)
        questions = re.search(r'<a [^>]*>Open questions</a>', picture).group(0)
        self.assertIn('href="#epic/e1/doc/domain-stories/e1/questions.md"', questions)
        self.assertNotIn("target=", questions)

    def test_open_questions_left_out_shows_the_pill(self):
        files = {k: v for k, v in HOSTED["files"].items() if k != "domain-stories/e1/questions.md"}
        picture, _ = self.run_probe(SHOW_DS, source={**HOSTED, "files": files})
        self.assertNotRegex(picture, r'<a [^>]*>Open questions</a>')
        self.assertIn(f'data-desk title="{PILL_TITLE}">Open questions</span>', picture)

    def test_a_story_left_out_shows_the_pill_and_no_download(self):
        _, gone = self.hosted(SHOW_DS)
        self.assertIn("This drawing isn't in this snapshot", gone)
        self.assertIn("data-desk", gone)
        self.assertNotIn("Download", gone)
        self.assertNotIn("<img", gone)

    def test_locally_the_preview_and_the_story_keep_their_markup(self):
        files = {**FILES, "plan-m1.html": "<p>plan</p>"}
        shown = self.run_probe("(async () => {" + OPEN_PLAN + "})()", **files)
        self.assertIn(f'<a href="/plan-m1.html" target="_blank" rel="noopener" title="Open the preview in a new tab">Open in a new tab ↗</a>', shown["opened"])
        self.assertIn(f'<iframe {SANDBOX} referrerpolicy="no-referrer" src="/plan-m1.html"', shown["opened"])
        self.assertNotIn("Full view", shown["opened"])
        picture, _ = self.run_probe(SHOW_DS, **files)
        self.assertIn('<img src="/domain-stories/e1/a.egn.svg"', picture)
        self.assertIn('href="/domain-stories/e1/a.egn.svg" download', picture)
        self.assertIn('href="/domain-stories/e1/questions.md" target="_blank"', picture)


if __name__ == "__main__":
    unittest.main()
