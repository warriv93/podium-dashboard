"""Tests for the sync heal: a milestone id both machines added since their common save stays the remote's, and this
machine's record moves to the next free id before the merge."""
import json
import os
import unittest

from podium_dashboard import renumber, sync
from tests.test_sync import SyncCase

THREE = {"project": {"title": "T"}, "needsYou": None,
         "epics": [{"id": "us1", "milestones": [{"id": f"M{n}", "status": "todo"} for n in range(1, 4)]},
                   {"id": "us2", "milestones": []}]}


def run_data(*homes):
    """podium.json data holding the milestones `homes` ({epic: [id, ...]}) names."""
    return {"epics": [{"id": epic, "milestones": [{"id": mid} for mid in ids]} for home in homes for epic, ids in home.items()]}


class Clashes(unittest.TestCase):
    def test_an_id_both_sides_added_clashes_in_the_epic_this_side_added_it_to(self):
        base, mine, theirs = run_data({"us1": ["M1"]}), run_data({"us1": ["M1"], "us2": ["M4"]}), run_data({"us1": ["M1", "M4"]})
        self.assertEqual(sync.clashes(base, mine, theirs), [("M4", "us2")])

    def test_an_id_only_one_side_added_or_that_both_had_never_clashes(self):
        base = run_data({"us1": ["M1"]})
        mine, theirs = run_data({"us1": ["M1", "M2"]}), run_data({"us1": ["M1", "M3"]})
        self.assertEqual((sync.clashes(base, mine, theirs), sync.clashes(base, base, base)), ([], []))

    def test_an_id_or_epic_unsafe_as_a_path_never_clashes(self):
        for mine in (run_data({"us1": ["../../.ssh"]}), run_data({"../x": ["M4"]})):
            theirs = {"epics": [{"id": "us9", "milestones": [m for e in mine["epics"] for m in e["milestones"]]}]}
            self.assertEqual(sync.clashes({}, mine, theirs), [])

    def test_without_a_base_every_shared_id_was_added_by_both(self):
        self.assertEqual(sync.clashes({}, run_data({"us1": ["M1", "M2"]}), run_data({"us2": ["M2"]})), [("M2", "us1")])


class Heal(SyncCase):
    def setUp(self):
        super().setUp()
        self.a = self.as_("ann", self.run_in(os.path.join(self.tmp, "a"), json.loads(json.dumps(THREE)), remote=self.bare))
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        self.b = self.as_("bob", self.run_in(os.path.join(self.tmp, "b"), None, remote=self.bare))
        self.assertRegex(sync.pull(self.b), r"^PULLED ")

    def add(self, p, epic, mid):
        next(e for e in p.data["epics"] if e["id"] == epic)["milestones"].append(
            {"id": mid, "status": "todo", "title": f"from {p.me}", "owner": p.me})
        p.save()
        p.event("added", mid, epic=epic)
        self.write(os.path.join(p.dir, "stories", mid, "S1.md"), f"{p.me}'s story\n")

    def milestones(self, p):
        return {(e["id"], m["id"]): m.get("title") for e in p.read()["epics"] for m in e["milestones"]}

    def events(self, p, kind):
        lines = map(json.loads, self.read(os.path.join(p.dir, "events.jsonl")).splitlines())
        return [{k: v for k, v in e.items() if k != "at"} for e in lines if e["type"] == kind]

    def need(self, p, name):
        return p.read()["people"][name]["needsYou"]["reason"]

    def story(self, p, mid):
        path = os.path.join(p.dir, "stories", mid, "S1.md")
        return self.read(path) if os.path.exists(path) else None

    def assert_healed(self, b_epic, a_epic="us1"):
        a, b = self.a, self.b
        self.assertEqual((self.story(b, "M5"), self.story(b, "M4")), ("bob's story\n", "ann's story\n"))
        self.assertEqual(self.events(b, "renumbered"), [{"type": "renumbered", "by": "bob", "from": "M4", "to": "M5",
                                                         "epic": b_epic, "moved": [["podium/stories/M4", "podium/stories/M5"]],
                                                         "reason": "sync"}])
        self.assertIn("M4 is now M5: ann added M4 first", self.need(b, "bob"))
        self.assertRegex(sync.save(b), r"^(SAVED|UNCHANGED)")
        self.assertRegex(sync.pull(a), r"^PULLED ")
        both = {(e, f"M{n}"): None for e, n in (("us1", 1), ("us1", 2), ("us1", 3))}
        both.update({(a_epic, "M4"): "from ann", (b_epic, "M5"): "from bob"})
        self.assertEqual((self.milestones(a), self.milestones(b)), (both, both))
        self.assertEqual((self.story(a, "M4"), self.story(a, "M5")), ("ann's story\n", "bob's story\n"))

    def test_a_save_renumbers_this_machines_milestone_the_remote_added_first_in_the_same_epic(self):
        self.add(self.a, "us1", "M4")
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        self.add(self.b, "us1", "M4")
        self.assertRegex(sync.save(self.b), r"^SAVED [0-9a-f]{7} save RENUMBERED M4 -> M5$")
        self.assert_healed("us1")

    def test_a_save_renumbers_a_clash_in_another_epic_too(self):
        self.add(self.a, "us1", "M4")
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        self.add(self.b, "us2", "M4")
        self.assertRegex(sync.save(self.b), r"^SAVED [0-9a-f]{7} save RENUMBERED M4 -> M5$")
        self.assert_healed("us2")

    def test_a_pull_renumbers_the_clash_before_it_merges(self):
        self.add(self.a, "us1", "M4")
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        self.add(self.b, "us1", "M4")
        self.assertRegex(sync.pull(self.b), r"^PULLED [0-9a-f]{7} RENUMBERED M4 -> M5$")
        self.assert_healed("us1")

    def test_a_pull_renumbers_a_clash_in_another_epic_too(self):
        self.add(self.a, "us2", "M4")
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        self.add(self.b, "us1", "M4")
        self.assertRegex(sync.pull(self.b), r"^PULLED [0-9a-f]{7} RENUMBERED M4 -> M5$")
        self.assert_healed("us1", a_epic="us2")

    def test_a_live_clashing_milestone_fails_the_sync_and_moves_nothing(self):
        self.add(self.a, "us1", "M4")
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        tip = self.remote_tip()
        self.add(self.b, "us1", "M4")
        self.write(os.path.join(self.b.dir, "stories", "M4", "S1.progress"), "2026-12-03T10:00:00Z STARTED\n")
        for line in (sync.save(self.b), sync.pull(self.b)):
            self.assertRegex(line, r"^FAILED M4 clashes with the remote's M4 .*podium renumber")
        self.assertEqual((self.story(self.b, "M4"), self.story(self.b, "M5")), ("bob's story\n", None))
        self.assertEqual((self.remote_tip(), self.events(self.b, "renumbered")), (tip, []))
        self.assertRegex(self.need(self.b, "bob"), r"M4.*podium renumber M4@us1")

    def test_a_done_milestone_with_a_leftover_progress_file_is_renumbered(self):
        self.add(self.a, "us1", "M4")
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        self.add(self.b, "us1", "M4")
        self.set_status(self.b, "M4", "done")
        self.write(os.path.join(self.b.dir, "stories", "M4", "S1.progress"), "2026-12-03T10:00:00Z DONE\n")
        self.assertRegex(sync.save(self.b), r"^SAVED [0-9a-f]{7} save RENUMBERED M4 -> M5$")

    def test_two_machines_that_renumbered_to_one_id_offline_heal_once_more(self):
        for p in (self.a, self.b):
            self.add(p, "us1", "M4")
            renumber.renumber(p, "M4", "M5")
            p.save()
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        self.assertRegex(sync.save(self.b), r"^SAVED [0-9a-f]{7} save RENUMBERED M5 -> M6$")
        self.assertRegex(sync.pull(self.a), r"^PULLED ")
        self.assertEqual({k: v for k, v in self.milestones(self.a).items() if v},
                         {("us1", "M5"): "from ann", ("us1", "M6"): "from bob"})

    def test_a_list_already_holding_one_id_twice_still_fails_the_merge(self):
        doubled = self.a.read()
        doubled["epics"][0]["milestones"].append({"id": "M1", "status": "x"})
        with open(self.a.path, "w") as f:
            json.dump(doubled, f)
        self.a.load()
        self.assertRegex(sync.save(self.a), r"^SAVED ")
        self.assertRegex(sync.pull(self.b), r"^PULLED ")
        self.set_status(self.b, "M2", "working")
        self.assertRegex(sync.save(self.b), r"^SAVED ")
        self.set_status(self.a, "M3", "working")
        self.assertRegex(sync.save(self.a), r"^FAILED podium/podium.json: duplicate id M1 in one list")


if __name__ == "__main__":
    unittest.main()
