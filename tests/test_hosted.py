"""Tests for podium.html reading its run through one source: the local server, or a snapshot inlined in the page."""
import json
import re
import shutil
import unittest
from html import unescape

from tests.test_page import EVENTS as HOSTILE_EVENTS, OPEN_RUN, PROGRESS as HOSTILE_PROGRESS, RUN as HOSTILE_RUN, ago, run_harness

EVENTS = [{"type": "planned", "milestone": "M2", "at": ago(hours=3)}, {"type": "phase", "milestone": "M2", "phase": "build", "at": ago(hours=2)}]
PROGRESS = f"{ago(hours=1)} STARTED begin\n{ago(minutes=30)} RED tests written\n"
RUN_FILES = {"podium/podium.json": json.dumps(OPEN_RUN), "podium/events.jsonl": "".join(json.dumps(e) + "\n" for e in EVENTS),
             "podium/stories/M2/S2.progress": PROGRESS}
SNAPSHOT = {"kind": "snapshot", "at": "2026-12-02T10:00:00+00:00", "by": "ann",
            "files": {**{path: {"text": text} for path, text in RUN_FILES.items()},
                      "mock/a.html": {"text": "<p>mock</p>", "type": "text/html"},
                      "domain/story.png": {"base64": "aGk=", "type": "image/png"}},
            "leftOut": [{"path": "spec/big.md", "reason": "too large"}]}
SNAPSHOT["files"]["spec/x.md"] = {"text": "# Spec heading\nbody"}
ACTING = re.compile(r"\bdata-(act|copy|state-pick|state-of|prio-pick|prio-of|owner-menu|owner-to|release|settle|looked|asana-ask|asana-done|asana-sync"
                    r"|link-asana|fetch|runs-menu|restart|update-restart|reply-open|reply-send|report-[a-z-]+)\b")
BADGE_TIME = '{ month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }'
SHARED_RUN = {**OPEN_RUN, "assumptions": [{"question": "RUNWIDE-Q", "choice": "c", "why": "w", "status": "open", "milestone": "M2"}],
              "people": {"ann": {"assumptions": [{"question": "PERSONAL-Q", "choice": "c", "why": "w", "status": "open", "milestone": "M2"}],
                                 "needsYou": {"story": "M2/S2", "reason": "PERSONAL-NEEDS"}}, "bob": {}},
              "needsYou": {"story": "M2/S2", "reason": "RUNWIDE-NEEDS"}}


def owned_by_ann(run):
    return {**run, "epics": [{**E, "milestones": [{**m, "owner": "ann"} if m["id"] == "M2" else m for m in E["milestones"]]} for E in run["epics"]]}


def line(output, name):
    return json.loads(unescape(next(h for h in output if h.startswith(name + " "))[len(name) + 1:]))


def plain(html):
    return re.sub(r"<[^>]+>", "", html)


def without_acting_controls(html):
    return re.sub(r"<button[^>]*" + ACTING.pattern + r"[^>]*>.*?</button>", "", html)


def last_chunk(output, marker):
    return [h for h in output if marker in h][-1]


@unittest.skipUnless(shutil.which("node"), "needs Node to run the page's script")
class HostedPage(unittest.TestCase):
    def page(self, **files):
        r = run_harness({"progress": "{}", "localStorage": {"podium-hide-finished:api": "0"}, **files}, self.addCleanup)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def hosted(self, probe=None, source=SNAPSHOT):
        return self.page(source=source, **({"probe": probe} if probe else {}))

    def local(self, probe=None):
        return self.page(**RUN_FILES, **({"probe": probe} if probe else {}))

    def test_a_snapshot_renders_the_cards_and_feed_of_the_same_files_served_locally(self):
        hosted, local = self.hosted(), self.local()
        self.assertEqual(without_acting_controls(last_chunk(hosted, 'class="fms ')), without_acting_controls(last_chunk(local, 'class="fms ')))
        self.assertEqual(last_chunk(hosted, '<li class="ev">'), last_chunk(local, '<li class="ev">'))
        self.assertIn('data-id="M2"', last_chunk(hosted, 'class="fms '))

    def test_a_snapshot_page_makes_no_request(self):
        self.assertEqual(line(self.hosted(), "FETCHED"), [])

    def test_a_snapshot_page_sets_no_interval_and_the_local_page_sets_its_polls(self):
        self.assertEqual(line(self.hosted(), "INTERVALS"), [])
        self.assertEqual(line(self.page(source=SNAPSHOT, db={}), "INTERVALS"), [])
        self.assertTrue(line(self.local(), "INTERVALS"))

    def test_hosted_is_true_for_a_snapshot_and_false_with_no_config(self):
        self.assertEqual(line(self.hosted("hosted"), "PROBE"), True)
        self.assertEqual(line(self.local("hosted"), "PROBE"), False)

    def test_a_snapshot_reads_text_and_rejects_a_binary_a_left_out_path_and_a_missing_one(self):
        probe = ('(async () => { const out = {}; for (const p of ["podium/podium.json", "domain/story.png", "spec/big.md", "nowhere.md"])'
                 ' out[p] = await source.read(p).then((t) => t.length > 0, (e) => e.reason); return out; })()')
        self.assertEqual(line(self.hosted(probe), "PROBE"),
                         {"podium/podium.json": True, "domain/story.png": "binary", "spec/big.md": "left-out", "nowhere.md": "missing"})

    def test_a_snapshot_url_is_a_blob_address_of_the_entry_or_empty_when_missing_or_left_out(self):
        probe = '["domain/story.png", "mock/a.html", "spec/big.md", "nowhere.md"].map((p) => source.url(p))'
        self.assertEqual(line(self.hosted(probe), "PROBE"), ["blob:image/png|hi", "blob:text/html|<p>mock</p>", "", ""])

    def test_a_snapshot_makes_one_blob_address_per_path(self):
        self.assertEqual(line(self.hosted('source.url("mock/a.html") === source.url("mock/a.html")'), "PROBE"), True)

    def test_locally_a_url_is_the_server_path(self):
        self.assertEqual(line(self.local('source.url("mock/a.html")'), "PROBE"), "/mock/a.html")

    def test_a_snapshot_knows_when_it_was_published_and_what_it_left_out(self):
        self.assertEqual(line(self.hosted("source.meta"), "PROBE"),
                         {"at": SNAPSHOT["at"], "by": "ann", "leftOut": ["spec/big.md"]})
        self.assertIsNone(line(self.local("source.meta"), "PROBE"))

    def test_hosted_the_handoffs_and_requests_are_missing_without_a_request(self):
        output = self.hosted('Promise.all(["podium/handoffs.json", "podium/requests.jsonl"].map((p) => source.read(p).catch((e) => e.reason)))')
        self.assertEqual(line(output, "PROBE"), ["missing", "missing"])
        self.assertEqual(line(output, "FETCHED"), [])

    def hosted_walk(self, run=HOSTILE_RUN, **extra):
        files = {"podium/podium.json": json.dumps(run), "podium/events.jsonl": "".join(json.dumps(e) + "\n" for e in HOSTILE_EVENTS)}
        source = {**SNAPSHOT, "files": {**{k: {"text": v} for k, v in files.items()}, **SNAPSHOT["files"], **{k: {"text": v} for k, v in files.items()}}}
        return self.page(source=source, progress=json.dumps({f"M1/{sid}": HOSTILE_PROGRESS for sid in ("S1", "S2", "S4")}), **extra)

    def local_walk(self):
        run = json.dumps(HOSTILE_RUN)
        files = {"podium/podium.json": run, "podium/events.jsonl": "".join(json.dumps(e) + "\n" for e in HOSTILE_EVENTS),
                 "/info": json.dumps({"runDir": "/run", "repoDir": "/repo", "run": "api", "watching": True, "me": "ann", "people": {},
                                      "orchestrator": HOSTILE_RUN["orchestrator"], "stale": False}),
                 "/human": json.dumps({"mode": "available", "until": None, "source": "hours", "hours": {"days": "Mon-Fri", "from": "07:00", "to": "17:00"}}),
                 "/git": json.dumps({"repos": [], "at": None})}
        return self.page(progress=json.dumps({f"M1/{sid}": HOSTILE_PROGRESS for sid in ("S1", "S2", "S4")}), **files)

    def acting(self, output):
        return {m.group(1) for h in output for m in ACTING.finditer(unescape(h))}

    def test_a_hosted_walk_of_every_view_and_sheet_renders_no_acting_control_and_makes_no_request(self):
        output = self.hosted_walk()
        self.assertEqual(self.acting(output), set())
        self.assertEqual(line(output, "FETCHED"), [])

    def test_a_hosted_walk_with_a_db_renders_only_the_three_planning_menus_and_makes_no_request(self):
        for db in ({}, {"throws": True}):
            output = self.hosted_walk(db=db)
            planning = {"prio-pick", "state-pick", "owner-menu"}
            self.assertEqual(self.acting(output), planning if not db else set(), db)
            self.assertEqual(line(output, "FETCHED"), [])

    def test_a_hosted_run_with_sync_on_shows_no_fetch_button(self):
        self.assertEqual(self.acting(self.hosted_walk(run={**HOSTILE_RUN, "sync": {"enabled": True}})), set())

    def test_the_same_walk_served_locally_renders_the_acting_controls_the_pinned_list_names(self):
        self.assertGreaterEqual(self.acting(self.local_walk()), {"act", "state-pick", "prio-pick", "owner-menu", "runs-menu", "looked"})

    def test_the_local_page_still_posts_the_three_menus_to_the_server_even_with_a_db(self):
        probe = 'Promise.all([setPriority("M3", "must"), setMsState("M3", "later"), giveMs("M3", "ann")]).then(() => 0)'
        fetched = line(self.page(**RUN_FILES, db={}, probe=probe), "FETCHED")
        self.assertTrue(any(p.startswith("/priority/M3") for p in fetched), fetched)
        self.assertTrue(any(p.startswith("/status/M3") for p in fetched), fetched)
        self.assertTrue(any(p.startswith("/owner/M3") for p in fetched), fetched)
        self.assertEqual(line(self.page(**RUN_FILES, db={}, probe="0"), "ADDED"), [])

    def test_the_badge_reads_when_and_by_whom_it_was_published_and_links_the_localhost_podium(self):
        output = self.hosted('[$("live").lastElementChild.textContent, $("live").title, new Date("%s").toLocaleString([], %s)]' % (SNAPSHOT["at"], BADGE_TIME))
        text, title, when = line(output, "PROBE")
        self.assertEqual(text, f"Snapshot · {when} · by ann")
        self.assertIn("read-only; ask the orchestrator to act", title)
        self.assertIn("http://127.0.0.1:8765/", title)

    def test_the_badge_is_not_marked_disconnected_or_idle(self):
        self.assertEqual(line(self.hosted('[$("live").classes.has("off"), $("live").classes.has("idle")]'), "PROBE"), [False, False])

    def test_a_line_counts_the_files_left_out_and_lists_them(self):
        shown = [unescape(h) for h in self.hosted() if "1 file on a desk only" in unescape(h)]
        self.assertTrue(shown)
        self.assertIn("spec/big.md", shown[-1])

    def test_the_snapshot_header_wraps_so_a_phone_sees_the_localhost_link_and_the_left_out_line(self):
        self.assertEqual(line(self.hosted('$("live").parentElement.classList.contains("snap")'), "PROBE"), True)
        self.assertEqual(line(self.local('$("live").parentElement.classList.contains("snap")'), "PROBE"), False)

    def test_no_line_shows_when_nothing_was_left_out(self):
        self.assertFalse([h for h in self.hosted(source={**SNAPSHOT, "leftOut": []}) if "on a desk only" in unescape(h)])

    def shared_text(self, run):
        files = {**SNAPSHOT["files"], "podium/podium.json": {"text": json.dumps(run)}}
        return unescape(" ".join(self.page(source={**SNAPSHOT, "files": files}, probe="(S.panelOpen.assumed = true, render(), 0)")))

    def test_a_snapshot_shows_the_run_wide_assumptions_and_needs_you_and_not_the_personal_ones(self):
        text = self.shared_text(SHARED_RUN)
        self.assertIn("RUNWIDE-Q", text)
        self.assertIn("RUNWIDE-NEEDS", text)
        self.assertNotIn("PERSONAL-Q", text)
        self.assertNotIn("PERSONAL-NEEDS", text)

    def test_a_snapshot_hides_the_needs_you_of_a_milestone_someone_owns(self):
        self.assertNotIn("RUNWIDE-NEEDS", self.shared_text(owned_by_ann(SHARED_RUN)))

    def doc_sheet(self, route):
        return unescape(" ".join(self.page(source=SNAPSHOT, location={"hash": route})))

    def test_an_html_document_in_the_bundle_previews_from_it_with_no_new_tab_link(self):
        sheet = self.doc_sheet("#M1/doc/mock/a.html")
        self.assertIn('src="blob:text/html|', sheet)
        self.assertNotIn("Open in a new tab", sheet)

    def test_a_mock_a_bundled_document_names_opens_in_the_page_without_a_request(self):
        files = {**SNAPSHOT["files"], "spec/x.md": {"text": "# Spec heading\nSee `mock/a.html` and `mock/gone.html`."}}
        output = self.page(source={**SNAPSHOT, "files": files}, location={"hash": "#M1/doc/spec/x.md"})
        sheet = unescape(" ".join(output))
        self.assertIn('href="#M1/doc/mock/a.html"', sheet)
        self.assertRegex(sheet, r'<span class="mocklink missing" data-desk title="Not in this snapshot: open it on the localhost Podium">[^<]*(<code>)?mock/gone\.html')
        self.assertEqual(line(output, "FETCHED"), [])

    def test_a_document_in_the_bundle_opens_from_it(self):
        self.assertIn("Spec heading", self.doc_sheet("#M1/doc/spec/x.md"))

    def test_a_left_out_document_says_it_is_on_a_desk_only_and_links_the_localhost_podium(self):
        sheet = self.doc_sheet("#M1/doc/spec/big.md")
        self.assertIn("On a desk only: open it on the localhost Podium", plain(sheet))
        self.assertIn('href="http://127.0.0.1:8765/"', sheet)

    def test_a_repo_link_says_it_opens_on_the_localhost_podium_only(self):
        self.assertIn("Opens on the localhost Podium only", plain(self.doc_sheet("#M1/repo/x")))


if __name__ == "__main__":
    unittest.main()
