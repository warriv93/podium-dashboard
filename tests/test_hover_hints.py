"""Tests that every clickable thing in podium.html carries hover text saying what clicking it does (ADR 0014): each
template that renders a click hook, link or button, and each such element the page renders for the hostile run and
the sample run."""
import json
import os
import re
import shutil
import unittest
from html.parser import HTMLParser

from tests.test_page import EVENTS, PAGE, RUN, run_harness

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAMPLE = os.path.join(ROOT, "sample", "podium")
ALWAYS_CLICKABLE = ("a", "button", "summary")
HINT = re.compile(r"\btitle=|\b(?:hint|openHint|showOnMap)\(|\bdata-tip-title=")
TAG = re.compile(r"<(a|button|summary|span|div|label|li|i|b|input|section|p)\b")


def page_source():
    with open(PAGE) as f:
        return f.read()


def kebab(name):
    return re.sub(r"[A-Z]", lambda c: "-" + c.group().lower(), name)


def listener_blocks(src, event):
    for m in re.finditer(rf'addEventListener\("{event}",', src):
        line_end = src.index("\n", m.start())
        yield src[m.start():src.index("\n});", m.start())] if src[line_end - 1] == "{" else src[m.start():line_end]


def click_hooks(src):
    """The data-* attributes the page's click and change listeners act on."""
    hooks = set()
    for block in listener_blocks(src, "click"):
        for selector in re.findall(r'closest\("([^"]*)"\)', block):
            hooks |= {part.strip()[1:-1] for part in selector.split(",") if re.fullmatch(r"\[data-[a-z-]+\]", part.strip())}
    for block in listener_blocks(src, "change"):
        hooks |= {f"data-{kebab(name)}" for name in re.findall(r"dataset\?\.(\w+)", block)}
    return hooks


def tag_end(src, i):
    """The index of the `>` closing the start tag whose attributes begin at i, skipping `>` inside ${…} expressions."""
    stack = []
    while i < len(src):
        c = src[i]
        if not stack or stack[-1] == "nested":
            if c == "$" and src[i + 1] == "{":
                stack.append("expr")
                i += 2
                continue
            if c == "`" and stack:
                stack.pop()
            elif c == ">" and not stack:
                return i
        elif c == "`":
            stack.append("nested")
        elif c in "'\"":
            i += 1
            while src[i] != c:
                i += 2 if src[i] == "\\" else 1
        elif c == "{":
            stack.append("brace")
        elif c == "}":
            stack.pop()
        i += 1
    return -1


def unhinted_templates(src):
    """Each start tag in the page's markup and templates that is clickable but sets no hover text, with its line."""
    hooks = click_hooks(src)
    hook = re.compile(r"\b(?:" + "|".join(sorted(hooks, key=len, reverse=True)) + r")\b(?![a-z-])")
    missing = []
    for m in TAG.finditer(src):
        end = tag_end(src, m.end())
        tag = src[m.start():end + 1]
        if end < 0 or len(tag) > 3000:
            continue
        clickable = m.group(1) in ALWAYS_CLICKABLE or hook.search(tag) or re.search(r'\btabindex=|role="button"', tag)
        if not clickable or HINT.search(tag):
            continue
        label = src.rfind("<label", 0, m.start())
        if m.group(1) == "input" and label >= 0 and m.start() - label < 400 and HINT.search(src[label:m.start()]):
            continue
        missing.append(f"line {src.count(chr(10), 0, m.start()) + 1}: {tag[:160]}")
    return missing


class Clickables(HTMLParser):
    """The clickable elements in rendered HTML that show no hover text, and the buttons whose inner title hides theirs."""

    VOID = {"input", "img", "br", "hr", "meta", "link", "source", "col", "wbr", "area"}

    def __init__(self, hooks):
        super().__init__(convert_charrefs=True)
        self.hooks, self.open, self.bare, self.shadowed, self.seen = hooks, [], [], [], 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        titled = bool((a.get("title") or a.get("data-tip-title") or "").strip())
        if titled and any(t == "button" for t, _ in self.open):
            self.shadowed.append(f"<{tag} title={a.get('title')!r}> inside a button")
        clickable = (tag in ALWAYS_CLICKABLE and (tag != "a" or "href" in a or self.hooks & a.keys())) or self.hooks & a.keys() \
            or "tabindex" in a or a.get("role") == "button"
        if clickable:
            self.seen += 1
            in_titled_label = tag == "input" and any(t == "label" and on for t, on in self.open)
            if not titled and not in_titled_label:
                self.bare.append(f"<{tag} {' '.join(f'{k}={v!r}' for k, v in attrs)}>"[:200])
        if tag not in self.VOID:
            self.open.append((tag, titled))

    def handle_endtag(self, tag):
        for i in range(len(self.open) - 1, -1, -1):
            if self.open[i][0] == tag:
                del self.open[i:]
                return


@unittest.skipUnless(shutil.which("node"), "needs Node to run the page's script")
class EveryClickableHasHoverText(unittest.TestCase):
    def rendered(self, run, events):
        files = {"localStorage": {"podium-hide-finished:api": "0"}, "podium/podium.json": json.dumps(run),
                 "podium/events.jsonl": "".join(json.dumps(e) + "\n" for e in events),
                 "/info": json.dumps({"runDir": "/run", "repoDir": "/repo", "run": "api", "watching": True, "me": "ann",
                                      "people": {}, "orchestrator": run.get("orchestrator") or {"name": "o", "command": "/o"},
                                      "stale": False}),
                 "/git": json.dumps({"repos": [], "at": None}), "progress": "{}"}
        r = run_harness(files, self.addCleanup)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def clickables(self, html):
        found = Clickables(click_hooks(page_source()))
        for part in html:
            found.feed(part)
            found.close()
            found.reset()
            found.open = []
        return found

    def test_every_template_that_renders_a_clickable_sets_its_hover_text(self):
        self.assertEqual([], unhinted_templates(page_source()))

    def test_the_hooks_come_from_the_click_and_change_listeners(self):
        hooks = click_hooks(page_source())
        self.assertLessEqual({"data-open", "data-reveal", "data-prio-pick", "data-owner-menu", "data-feed", "data-state-show", "data-report-ok"}, hooks)
        self.assertNotIn("data-ms", hooks)

    def test_a_new_click_hook_without_hover_text_is_caught(self):
        src = page_source().replace('if (ev.target.closest("[data-restart]"))', 'if (ev.target.closest("[data-poke]")) return;\n  if (ev.target.closest("[data-restart]"))')
        src = src.replace('<div class="toast" id="toast"></div>', '<div class="toast" id="toast"></div><span data-poke>Poke</span>')
        self.assertEqual(1, len(unhinted_templates(src)))

    def test_every_clickable_the_hostile_run_renders_has_hover_text(self):
        found = self.clickables(self.rendered(RUN, EVENTS))
        self.assertGreater(found.seen, 100)
        self.assertEqual([], found.bare)
        self.assertEqual([], found.shadowed)

    def test_every_clickable_the_sample_run_renders_has_hover_text(self):
        with open(os.path.join(SAMPLE, "podium.json")) as f:
            run = json.load(f)
        with open(os.path.join(SAMPLE, "events.jsonl")) as f:
            events = [json.loads(line) for line in f if line.strip()]
        found = self.clickables(self.rendered(run, events))
        self.assertGreater(found.seen, 50)
        self.assertEqual([], found.bare)
        self.assertEqual([], found.shadowed)

    def test_a_milestone_card_says_what_its_title_and_priority_do(self):
        html = "".join(self.rendered(RUN, EVENTS))
        self.assertIn('data-open="M1" title="Open M1&#39;s details"', html)
        self.assertIn('data-prio-pick="M1" aria-haspopup="menu" aria-expanded="false" title="Change M1&#39;s priority"', html)


if __name__ == "__main__":
    unittest.main()
