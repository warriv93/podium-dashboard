"""The Podium server: `podium server [--dir <run dir>] [--port 8765] [--idle 60] [--detach] [--git-every 5] [--lan]`.

Serves `podium.html` (next to this file) plus the run directory (by default the run `podium` finds from the cwd,
whose `podium/` folder holds the run's files) on 127.0.0.1, and turns the Podium's buttons into lines in
`requests.jsonl`, which the orchestrator watches. The browser only ever sends an action and an id; prompts come from
the run's orchestrator extension.

It answers only requests whose Host is 127.0.0.1:<port> or localhost:<port>, and any but a GET or HEAD only when its
Origin, if any, is that same server: a page elsewhere can't reach it through DNS rebinding or a cross-site form. Only
a POST, a DELETE or a visible tab's poll from its own page counts as use (below); a HEAD or an OPTIONS never does.
GET /podium-season/<name> serves a .js or .json file lying directly in the package's season/ folder, the page's
seasonal layer. GET /repo/<path> serves a file of the run dir's git toplevel, else of the run dir, never one outside it; any other
path a file of the run dir, never one whose real path (past any symlink) is outside it. A folder, either way, serves
its index.html (a path without the trailing slash first redirects to it), never a listing. Everything
it serves but the page itself comes sandboxed (Content-Security-Policy): a synced HTML file runs in an origin of its
own, whose POSTs say `Origin: null` and are refused. The page's own policy lets it load and fetch only from this
server.

--lan also listens on the machine's network, for a browser on another machine (Paseo's, driving this one), and prints
a second line, `lan http://<LAN IP>:<port>/?key=<key>`, with a random key made at start (kept across a restart). A
request whose Host is that IP or the machine's `.local` name, with the port, must hold the key: `?key=` on a GET sets
it as an HttpOnly, SameSite=Strict cookie and redirects to the same URL without it; any other answers 403 unless it
carries that cookie, and a POST's LAN Origin passes only with it. Loopback requests are answered as without --lan,
but for /info's `lan`, the LAN URL without the key, which the page and the orchestrator use for the links they show.

A story in a path is `<story>`, of the active milestone, or `<milestone>/<story>`, of any: two milestones can build
at once.

A `<milestone>` in a path is its ref: the id, or `<id>@<epic>` while another milestone holds that id. A bare id held
twice answers 409 with the AMBIGUOUS line from routes that name a milestone, 404 from those that queue a request.

GET /prompt/<plan|assign>/<id> returns the prompt the orchestrator would act on, for the user to run in a session of
their own: the extension's prompt(p, kind, id), with `<id>` a milestone for plan and `<milestone>/<story>` for
assign. A plan prompt the extension doesn't give is `<orchestrator.command> <milestone>`. Without an extension
prompt, assign answers 501.

POST /handoff/<story> hands a ready story to such a session: it records the story in `handoffs.json` (this server is
its only writer), so the orchestrator leaves it alone, and returns the extension's `handoff` prompt (501 without one).
DELETE /handoff/<story> takes it back.

POST /<action>/<id> queues a request: the core's actions (assign, plan, build-all, stop, confirm, reverse,
domain-story, claim, share, report, report-publish, report-comments, report-reply) and the extension's ACTIONS. POST /share, which takes no id, asks the orchestrator to
share the run with a colleague, or, once it syncs, to print the colleague's steps again. confirm and reverse take an assumption's number as `podium
assumptions` prints it (`<n>`, or `t<n>` for a run's older top-level ones in a run with one state per person) or
`all`, every open one not yet answered. POST /build-all/<milestone> and /stop/<milestone> queue that milestone's
build-all and its stop: each milestone has its own. Bare, from an older page, they name the active milestone.

The quest report (README, Quest report): POST /report?cover=since|all|<YYYY-MM-DD> asks the orchestrator to draft one,
queued with its `cover`; POST /report-publish to publish the ready draft, POST /report-comments to read the
comments on the last report again. None takes an id. POST /report-reply/<id>, with the reply as its plain-text body (4000
bytes at most, 413 over), stores it on that comment of `project.quest.reportComments` as `reply: {text, at, status:
"queued"}` and queues a request carrying the comment's id for the orchestrator to post; 404 for an unknown comment. PUT /report-draft?path=<draft> saves the page's edits to the
draft, a JSON object under 256 KB, only to `project.quest.report.draft`, a .json file of the run dir's reports/, and only
while it is ready.
POST /report-comment/<id>?answer=1|0 or ?handled=1|0 marks a comment of `project.quest.reportComments`. Neither needs a
watcher.

POST /asana[/<epic>]?url=<Asana link> queues a link of an Asana project or task (or of an epic to its task) as an
`asana` request, like settling an assumption kept for the next orchestrator run, so it needs no watcher.
POST /asana-done/<milestone>?choice=<drop|keep> queues the user's answer for a milestone completed in Asana but not
landed here, the same way.

The buttons that need the orchestrator (all but confirm, reverse and the Asana ones) answer 409 while no watcher is
running (watcher.json older than 30 s): nothing would read the request. GET /info says `watching`.

The availability toggle writes the user's human.json, shared by every Podium on the machine:
POST /human/<available|mobile|unavailable|auto>[?until=HH:MM]. GET /human returns the reading of the user's
availability. A Podium tab in use while the toggle says mobile means the user is at a computer: after 15 minutes of
Mobile, it turns the toggle to available.

It stops itself after --idle minutes (default 60, 0 = never) without activity: a Podium tab in view and used in the
last 10 minutes (its polls carry X-Podium-Visible), a button, or a change to podium.json, events.jsonl or a story's
progress file. --detach binds the port, prints the URL and returns, leaving the server running in the background with
its output in server.log in the podium dir.

GET /info says `stale` once a Python file of this package changed after the server started: it still runs the old
code, while podium.html is read on every load. POST /restart replaces the process with a fresh one on the same port
and arguments, so it picks up the change; the run's state is all on disk.

On start, in a run dir inside a git repo, it lists the run's files in the clone's .git/info/exclude, so they stay out
of git: machine-local state that would otherwise swap with every branch switch.

Each run keeps its port from one start to the next through its lease in ~/.podium/ports.json (ports.py): a start whose
leased port serves the run already exits 1 saying where; --port overrides the lease and becomes it. The lease is marked
used about hourly while the server runs.

GET /open?run=<slug> is where a shared deep link lands (`http://127.0.0.1:8765/open?run=<slug>#/M24`, the port a
Podium takes first): it redirects to the Podium of that run on this machine, keeping the link's #route: this one, else
the one on the run's leased port, else the first of ports 8765-8784 whose /info says the same `run` (the run's sync ref
slug); else, for a run with a lease whose dir is there, the server it starts detached in that dir; 404 with the command
to start one when none of these. It only selects a localhost port, and starts nothing but a leased run from the dir
ports.json names, never one from the request.

GET /runs lists the machine's leases for the page's run switcher, {runs: [{slug, port, live, used, pinned, title,
current}]}; POST /runs/<slug>/start does what /open does for a leased run and answers its {url}.

GET /assets/<milestone> answers the documents the milestone's sheet lists (assets.py, ADR 0016), {milestone, assets:
[{name, kind, path, modified, exists, registered, formats: [{path, format, exists}]}]}: its registered artifacts, mock,
brief, spec and ledger, plus the run dir's documents whose path names its id; 404 or 409 as for any milestone ref.

GET /cost answers the tokens this machine's Claude Code sessions spent per milestone and story (cost.py):
{ready, at, milestones: {<milestone>: {input, cache, output, stories: {<story>: {input, cache, output}}}}}. It reads the
session logs in the background and never waits for them: until the first read is done, `ready` is false.

GET /git says, per repo the run works in (its own, plus the active milestone's `repos`), how far the checkout's branch
and the default branch are behind origin, refreshed by a `git fetch` every --git-every minutes (default 5, 0 =
never): a run that moved on another machine shows in the Podium.

GET /gates lists the flaky gates, {gates: [{name, logs, flips, last, runs, fails}]}: from each gates.jsonl that
gates.sh --logs appends to, up to three folders below the run dir (none in a worktrees/, repos/, node_modules/ or
podium/ folder), every gate that failed and later passed on the same sha, with its logs folder relative to the run dir,
how often it did, the time of the last such pass, and all its runs and failures there.

In a run that syncs, it pulls the shared state every minute (never saves or pushes), so others' changes show with no
orchestrator running; GET /info says the last pull's `pull` {at, result}. POST /pull, the header's Fetch button,
pulls now, watcher or not: 200 {result, at}, or {"result": "OFF"} when the run doesn't sync.
"""
import argparse
import glob
import hmac
import importlib
import json
import mimetypes
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse

from podium_dashboard import assets, cost, extension, ports, sync, version
from podium_dashboard.commands import (PRIORITIES, STATES, Building, Finished, give_milestone, prioritise, set_milestone_state, set_title,
                                      set_priority)
from podium_dashboard.files import EMPTY_WHEN_MISSING, MACHINE_FILES, SHARED_FILES, git_argv, progress_files, write_atomic
from podium_dashboard.human import availability, human_hours, human_state, next_change, set_toggle, write_toggle
from podium_dashboard.plugins import paseo
from podium_dashboard.state import (ACT_ON, ID, NOW, Ambiguous, NotFound, Podium, checkout_path, find_milestone, find_run, http,
                                    podium_dir, ref_of, watcher_running)

STORY_ID = ID
REF_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}(@[A-Za-z0-9_-]{1,32})?$")
SETTLE = {"confirm", "reverse"}
MILESTONE_ACTIONS = {"plan", "build-all", "stop", "claim", "proceed"}
RUN_ACTIONS = {"share", "report", "report-publish", "report-comments"}
REPORT_COVER = re.compile(r"^(since|all|\d{4}-\d{2}-\d{2})$")
REPORT_DRAFT_MAX = 256 * 1024
REPORT_REPLY_MAX = 4000
NO_PROMPT = "no orchestrator extension prompt"
PORT = 8765
PORTS = 20
RUN_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
STARTED = time.time()
PACKAGE = os.path.dirname(os.path.abspath(__file__))
ARGV = []
LAN = {}
LAN_KEY = "PODIUM_LAN_KEY"


def stale():
    sources = glob.glob(os.path.join(PACKAGE, "*.py")) + glob.glob(os.path.join(PACKAGE, "plugins", "*.py"))
    return any(os.path.getmtime(f) > STARTED for f in sources if os.path.exists(f))


def restart():
    """Replace this process with a fresh server: same arguments and port, no fork (already detached if it was). It
    starts in the folder holding this package, as `python -m` imports from the cwd first: never a run dir's code."""
    time.sleep(0.3)  # let the reply go out
    os.chdir(os.path.dirname(PACKAGE))
    env = {**os.environ, LAN_KEY: LAN["key"]} if LAN else os.environ
    os.execve(sys.executable, [sys.executable, "-m", "podium_dashboard.server", *ARGV], env)


ASANA_URL = re.compile(r"^https://app\.asana\.com/[\w/?=&.-]{1,300}$")


def run_dir(given):
    """The run dir: `given`, else $PODIUM_DIR, else the nearest run at or above the cwd; exits when there is none."""
    found = given or os.environ.get("PODIUM_DIR") or find_run(os.getcwd())
    if not found:
        sys.exit("podium: no run dir at or above here: pass --dir <run dir>, or set PODIUM_DIR")
    return os.path.abspath(found)


def load_podium(root):
    try:
        return Podium(root)
    except ValueError:
        return None


def load_run(root):
    """The run's milestones (across every epic) and this person's active milestone."""
    p = load_podium(root)
    if not p:
        return [], None
    return p.milestones(), active_milestone(p)


def active_milestone(p):
    try:
        return find_milestone(p.data, p.active().get("milestone"))
    except (NotFound, Ambiguous):
        return None


def story_of(p, ident):
    """(milestone, story) for `<story>` of the active milestone or `<milestone ref>/<story>`, else (None, None)."""
    ref, _, sid = (ident or "").rpartition("/")
    try:
        m = find_milestone(p.data, ref) if ref else active_milestone(p)
    except (NotFound, Ambiguous):
        return None, None
    s = next((x for x in (m or {}).get("stories", []) if x.get("id") == sid), None)
    return (m, s) if s else (None, None)


PAGE = os.path.join(PACKAGE, "podium.html")
PAGE_PATHS = ("/", "/index.html", "/podium.html")
SEASON_DIR = os.path.join(PACKAGE, "season")
SEASON_TYPES = {".js": "text/javascript; charset=utf-8", ".json": "application/json"}
SANDBOX = "sandbox allow-scripts allow-forms allow-popups"
PAGE_CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'")


def orchestrator_of(data):
    """The run's orchestrator, {name, command}, each None when podium.json names none."""
    found = data.get("orchestrator")
    found = found if isinstance(found, dict) else {}
    return {"name": found.get("name"), "command": found.get("command")}


def repo_dir(root):
    """The folder `/repo/` serves: the git toplevel of the run dir, else the run dir itself."""
    return git(root, "rev-parse", "--show-toplevel") or root


def run_slug(p):
    """What every machine sharing the run agrees on: the last part of its sync ref, `podium-run/<slug>`."""
    ref = sync.settings(p).get("ref") or sync.default_ref(p)
    return re.sub(r"[^a-z0-9]+", "-", ref.rsplit("/", 1)[-1].lower()).strip("-") or "run"


def title_of(data):
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    return project.get("title") if isinstance(project.get("title"), str) else None


def info(root):
    p = load_podium(root)
    data = p.data if p else {}
    people = data.get("people") if isinstance(data.get("people"), dict) else {}
    module = extension.load(p)[0] if p else None
    return {"runDir": root, "repoDir": repo_dir(root), "run": run_slug(p) if p else None, "title": title_of(data),
            "watching": watcher_running(podium_dir(root)),
            "orchestrator": {**orchestrator_of(data), "shareSteps": extension.share_steps(module)},
            "me": p.me if p else None,
            "people": {name: {"active": who.get("active"), **({"podium": VERSIONS[name]} if name in VERSIONS else {})}
                       for name, who in people.items() if isinstance(who, dict)},
            "paseoServer": paseo.server_id(),
            "lastUse": {"ago": round(time.time() - SEEN["at"]), "by": SEEN["by"]}, "stale": stale(),
            "pull": dict(PULL) if PULL["at"] else None}


def handoffs(root):
    """handoffs.json: {"<milestone>/<story>": {at}} for each story the user took to a session of their own."""
    try:
        with open(os.path.join(podium_dir(root), "handoffs.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


RUN_FILES = [f.replace("**", "") for f in SHARED_FILES + MACHINE_FILES]


def exclude_run_files(root):
    """List the run's files in the clone's .git/info/exclude (local, nothing to commit), when the run dir is inside a
    git repo. Tracked, they would swap with every branch switch and conflict between machines."""
    repo = git(root, "rev-parse", "--show-toplevel")
    path = repo and git(repo, "rev-parse", "--git-path", "info/exclude")
    if not path:
        return
    path = path if os.path.isabs(path) else os.path.join(repo, path)
    pd = os.path.realpath(podium_dir(root))
    rel = os.path.relpath(pd, os.path.realpath(repo))
    if rel == "." or rel.startswith(".."):
        return
    want = [f"/{rel}/"] if pd != os.path.realpath(root) else [f"/{rel}/{n}" for n in RUN_FILES]
    try:
        with open(path) as f:
            have = set(f.read().splitlines())
    except OSError:
        have = set()
    missing = [w for w in want if w not in have]
    if missing:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write("\n# orchestrator run state (machine-local; added by the Podium server)\n" + "\n".join(missing) + "\n")


HISTORY = "gates.jsonl"
HISTORY_DEPTH = 3
NOT_RUN_LOGS = {"worktrees", "repos", "node_modules", ".git", "podium"}
GATE_RUNS = {}


def gate_histories(root):
    """Every gates.jsonl at most HISTORY_DEPTH folders below the run dir, past no checkout, dependency or podium folder."""
    found = []
    for at, dirs, files in os.walk(root):
        depth = os.path.relpath(at, root).count(os.sep) + (at != root)
        dirs[:] = [] if depth >= HISTORY_DEPTH else sorted(d for d in dirs if d not in NOT_RUN_LOGS)
        if HISTORY in files:
            found.append(os.path.join(at, HISTORY))
    return found


def gate_flips(path):
    """Per gate of one gates.jsonl, in its order: runs, fails, and each pass that followed a failure on the same sha."""
    gates, failing = {}, set()
    with open(path, errors="replace") as f:
        for line in f:
            try:
                run = json.loads(line)
                name, ok, sha = run["gate"], run["ok"], run.get("sha")
            except (ValueError, TypeError, KeyError):
                continue
            if not isinstance(name, str) or not isinstance(ok, bool):
                continue
            g = gates.setdefault(name, {"runs": 0, "fails": 0, "flips": 0, "last": None})
            g["runs"] += 1
            if not ok:
                g["fails"] += 1
                if isinstance(sha, str):
                    failing.add((name, sha))
            elif (name, sha) in failing:
                failing.discard((name, sha))
                g["flips"] += 1
                g["last"] = run.get("at") if isinstance(run.get("at"), str) else g["last"]
    return gates


def flaky_gates(root):
    """The gates that failed and then passed on the same commit in the same logs folder, latest flip first; each
    gates.jsonl is read again only once its mtime or size changed."""
    flaky = []
    for path in gate_histories(root):
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size)
            if GATE_RUNS.get(path, (None,))[0] != stamp:
                GATE_RUNS[path] = (stamp, gate_flips(path))
        except OSError:
            continue
        logs = os.path.relpath(os.path.dirname(path), root)
        flaky += [{"name": name, "logs": logs, **g} for name, g in GATE_RUNS[path][1].items() if g["flips"]]
    return {"gates": sorted(flaky, key=lambda g: g["last"] or "", reverse=True)}


GIT = {"repos": [], "at": None}


def git(repo, *args, timeout=30):
    """A git command's output, or None when it fails or hangs (a fetch never prompts for credentials)."""
    try:
        r = subprocess.run(git_argv("-C", repo, *args), capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def repos_of(root):
    """{name: path} for the run's own repo and the active milestone's `repos`, but a checkout a pull may have written."""
    out, repo = {}, git(root, "rev-parse", "--show-toplevel")
    if repo:
        out[os.path.basename(repo)] = repo
    p, (_, active) = load_podium(root), load_run(root)
    for name, r in ((active or {}).get("repos") or {}).items():
        path = p and (r or {}).get("path") and checkout_path(p, r["path"])
        if path:
            out[name] = path
    return out


def repo_state(name, path):
    git(path, "fetch", "--quiet", "--no-tags", timeout=60)
    branch = git(path, "rev-parse", "--abbrev-ref", "HEAD")
    lr = git(path, "rev-list", "--left-right", "--count", "HEAD...@{u}")
    ahead, behind = map(int, lr.split()) if lr else (0, 0)
    base = (git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD") or "origin/main").split("/", 1)[-1]
    base_behind = git(path, "rev-list", "--count", f"{base}..origin/{base}") if base != branch else None
    return {"name": name, "branch": branch, "ahead": ahead, "behind": behind, "base": base,
            "baseBehind": int(base_behind) if base_behind else 0}


def watch_git(root, minutes):
    while True:
        GIT["repos"] = [repo_state(n, p) for n, p in repos_of(root).items()]
        GIT["at"] = NOW()
        time.sleep(minutes * 60)


PULL = {"at": None, "result": None}
VERSIONS = {}
SHA = re.compile(r"^[0-9a-f]{40}$")


def check_versions(root, running):
    """Fill VERSIONS: for each person whose people entry names the commit their server runs, {commit, behind} against the
    repo's HEAD; this person's also says restart when the install already holds HEAD and only the server is older."""
    commit, url = running
    head, p = version.latest(url), load_podium(root)
    if not head or not p:
        return
    people = p.data.get("people") if isinstance(p.data.get("people"), dict) else {}
    found = {}
    for name, who in people.items():
        c = who.get("podium") if isinstance(who, dict) else None
        if isinstance(c, str) and SHA.match(c):
            found[name] = {"commit": c[:7], "behind": version.behind(url, c, head)}
    if p.me in found and commit != head:
        importlib.invalidate_caches()
        found[p.me]["restart"] = version.running()[0] == head
    VERSIONS.clear()
    VERSIONS.update(found)


def watch_versions(root, running, every):
    try:
        version.record(load_podium(root), running[0])
    except Exception as e:
        print(f"podium version not recorded: {e}", flush=True)
    while True:
        try:
            check_versions(root, running)
        except Exception as e:
            print(f"podium versions not checked: {e}", flush=True)
        time.sleep(every)
PULLING = threading.Lock()
PULL_EVERY = 60


def pull_run(root):
    """Pull the run's shared changes now, when it loads and syncs: PULL, updated, else None. Never saves or pushes."""
    with PULLING:
        p = load_podium(root)
        if not p or not sync.enabled(p):
            return None
        PULL.update(at=NOW(), result=sync.pull(p))
        return dict(PULL)


def auto_pull(root):
    while True:
        time.sleep(PULL_EVERY)
        pull_run(root)


TICK_EVERY = 300


def tick(root):
    """Run the extension's on_tick on the run as it is now, then save what it changed and sync it: the lines it printed."""
    with PULLING:
        p = load_podium(root)
        fn = extension.on_tick(extension.load(p)[0]) if p else None
        if not fn:
            return []
        lines = list(fn(p) or [])
        if p.data != p.base:
            p.save()
        sync.autosave(p)
        return lines


def auto_tick(root):
    while True:
        time.sleep(TICK_EVERY)
        try:
            for line in tick(root):
                print(f"{datetime.now():%H:%M} {line}", flush=True)
        except Exception as e:
            print(f"podium tick failed: {type(e).__name__}: {e}", flush=True)


SEEN = {"at": time.time(), "by": "start"}


def last_activity(root):
    pd = podium_dir(root)
    paths = [os.path.join(pd, "podium.json"), os.path.join(pd, "events.jsonl")] + progress_files(pd)
    mtimes = [os.path.getmtime(p) for p in paths if os.path.exists(p)]
    return max([SEEN["at"]] + mtimes)


def stop_when_idle(server, root, minutes):
    while True:
        time.sleep(60)
        if time.time() - last_activity(root) > minutes * 60:
            print(f"{datetime.now():%H:%M} idle for {minutes} min, stopping", flush=True)
            server.shutdown()
            return


START_WAIT = 10


def start_run(slug, root):
    """Start run `slug`'s server detached in `root`, the dir its lease names, and wait until it answers: its port, or
    None. It starts in the folder holding this package, as a restart does."""
    try:
        r = subprocess.run([sys.executable, "-m", "podium_dashboard.server", "--dir", root, "--detach"], capture_output=True,
                           text=True, timeout=30, cwd=os.path.dirname(PACKAGE))
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.search(r"http://127\.0\.0\.1:(\d+)/", r.stdout + r.stderr)
    until = time.time() + START_WAIT
    while found and time.time() < until:
        if ports.serving(int(found[1])) == slug:
            return int(found[1])
        time.sleep(0.1)
    return None


def reach(slug, own):
    """The port of run `slug`'s Podium on this machine but `own`: its lease's when that serves it, else the first of the
    range that does, else, with a lease whose dir is there, the one started there; None when none of these."""
    lease = ports.read().get(slug)
    if lease and lease["port"] != own and ports.serving(lease["port"]) == slug:
        return lease["port"]
    found = next((x for x in range(PORT, PORT + PORTS) if x != own and ports.serving(x) == slug), None)
    if found or not lease or not os.path.isdir(lease["dir"]):
        return found
    return start_run(slug, lease["dir"])


def runs(root, own):
    """Every lease and this run's, in slug order, with whether its port serves it and its title."""
    p = load_podium(root)
    mine = run_slug(p) if p else None
    leases = ports.read()
    if mine:
        leases[mine] = {**leases.get(mine, {}), "port": own}
    out = []
    for slug, lease in sorted(leases.items()):
        got = info(root) if slug == mine else http(f"http://127.0.0.1:{lease['port']}/info", timeout=0.5)
        live = isinstance(got, dict) and got.get("run") == slug
        title = got.get("title") if live else None
        out.append({"slug": slug, "port": lease["port"], "live": live, "used": lease.get("used"),
                    "pinned": lease.get("pinned") is True, "title": title if isinstance(title, str) else None,
                    "current": slug == mine})
    return {"runs": out}


def keep_lease(slug, root, port):
    while True:
        time.sleep(ports.REFRESH)
        try:
            ports.touch(slug, root, port)
        except OSError as e:
            print(f"podium lease not refreshed: {e}", flush=True)


def report_cover(cover):
    """Whether `cover` is one a quest report can cover: since (the last report), all (the whole quest) or a real date."""
    if not REPORT_COVER.match(cover):
        return False
    try:
        return cover in ("since", "all") or bool(datetime.strptime(cover, "%Y-%m-%d"))
    except ValueError:
        return False


def report_of(p, key="report", kind=dict):
    """The quest's `key` (its report, reports or reportComments), empty when the run has none or it is malformed."""
    project = p.data.get("project") if p else None
    quest = project.get("quest") if isinstance(project, dict) else None
    found = quest.get(key) if isinstance(quest, dict) else None
    return found if isinstance(found, kind) else kind()


def contains(base, path):
    """Whether `path` is `base` or below it, both already resolved."""
    return os.path.commonpath([base, path]) == base


def served(base, path):
    """The real path of the file `path` names below `base`, a folder's index.html, or None: never a folder, nor a file
    a symlink leads outside `base`."""
    full = os.path.realpath(path)
    if os.path.isdir(full):
        full = os.path.realpath(os.path.join(full, "index.html"))
    return full if contains(base, full) and os.path.isfile(full) else None


def make_handler(root):
    costs = cost.Costs(root)

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=root, **kw)

        def parse_request(self):
            ok = super().parse_request()
            if not ok:
                return False
            if self.over_lan() and not self.keyed():
                return False
            if not self.trusted():
                self.send_error(403)
                return False
            visible = self.headers.get("X-Podium-Visible") == "1" and self.same_origin()
            if self.command in ("POST", "DELETE") or (self.command == "GET" and visible):
                SEEN.update(at=time.time(), by=f"{self.command} {self.path.split('?')[0]} from {self.headers.get('User-Agent', '?')[:60]}")
                if not self.path.startswith("/human/"):
                    self.at_desk()
            return True

        def trusted(self):
            """The Host names this server (no DNS rebinding), and any request but a GET or HEAD comes from its own
            page."""
            port = self.server.server_address[1]
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}") and not self.over_lan():
                return False
            return self.command in ("GET", "HEAD") or self.same_origin()

        def same_origin(self):
            """No Origin (not a browser), or this server's own; never `null`, a sandboxed file's. Its LAN origin only
            from a LAN request holding the key's cookie."""
            port = self.server.server_address[1]
            origin = self.headers.get("Origin")
            if origin is None or origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                return True
            return self.over_lan() and origin in LAN["origins"] and self.holds_key(self.cookie())

        def over_lan(self):
            """With --lan, the Host names this server on the machine's network: its LAN IP or `.local` name."""
            return bool(LAN) and (self.headers.get("Host") or "").lower() in LAN["hosts"]

        def holds_key(self, given):
            return given is not None and hmac.compare_digest(given.encode(), LAN["key"].encode())

        def cookie(self):
            pairs = (c.strip().partition("=") for c in (self.headers.get("Cookie") or "").split(";"))
            return next((value for name, _, value in pairs if name == LAN["cookie"]), None)

        def keyed(self):
            """A LAN request may go on when it carries the key's cookie. A GET or HEAD with the right `?key=` gets the
            cookie and a redirect to its URL without the key, which so stays out of history and referrers; any other
            gets 403 with a page saying where the key is."""
            url = urlparse(self.path)
            query = parse_qsl(url.query, keep_blank_values=True)
            given = [v for k, v in query if k == "key"]
            if given and self.command in ("GET", "HEAD") and self.holds_key(given[-1]):
                rest = urlencode([(k, v) for k, v in query if k != "key"])
                self.send_response(302)
                self.send_header("Set-Cookie", f"{LAN['cookie']}={LAN['key']}; Path=/; HttpOnly; SameSite=Strict")
                self.send_header("Location", "/" + url.path.lstrip("/") + (f"?{rest}" if rest else ""))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            if not given and self.holds_key(self.cookie()):
                return True
            page = "<!doctype html><meta charset=utf-8><title>Podium</title><body style=\"font:16px system-ui;max-width:40em;margin:4em auto\"><h1>This Podium needs its key</h1><p>Open the <code>lan</code> URL that <code>podium server --lan</code> printed, key included.</p>"
            self.send(403, "text/html; charset=utf-8", page.encode())
            return False

        def at_desk(self):
            """Someone using a Podium tab is at a computer (the server answers 127.0.0.1, or a LAN key's holder), so
            Mobile turns to Available, once Mobile has held 15 minutes: setting it from the desk on the way out
            outlasts the tab's last 10 minutes of use."""
            try:
                since = datetime.fromisoformat(human_state().get("at") or "")
            except (ValueError, TypeError):
                return
            if availability()["mode"] != "mobile" or datetime.now(timezone.utc) - since < timedelta(minutes=15):
                return
            now = datetime.now()
            write_toggle("available", next_change(human_hours(), now) or now + timedelta(days=1))

        def log_message(self, *_):
            pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            page = getattr(self, "path", "").split("?")[0] in PAGE_PATHS
            self.send_header("Content-Security-Policy", PAGE_CSP if page else SANDBOX)
            super().end_headers()

        def do_GET(self):
            if self.path == "/info":
                return self.reply(200, {**info(root), "lan": LAN["url"]} if LAN else info(root))
            if self.path == "/runs":
                return self.reply(200, runs(root, self.server.server_address[1]))
            if self.path.split("?")[0] == "/open":
                return self.open_run(parse_qs(urlparse(self.path).query).get("run", [""])[0])
            if self.path == "/git":
                return self.reply(200, GIT)
            if self.path == "/cost":
                return self.reply(200, costs.get())
            if self.path == "/gates":
                return self.reply(200, flaky_gates(root))
            if self.path.startswith("/prompt/"):
                parts = [urllib.parse.unquote(p) for p in self.path.split("?")[0].split("/") if p][1:]
                return self.prompt(parts[0] if parts else None, "/".join(parts[1:]) or None)
            if self.path == "/human":
                return self.reply(200, availability())
            if self.path.startswith("/assets/"):
                return self.assets(urllib.parse.unquote(self.path[len("/assets/"):].split("?")[0]))
            if os.path.basename(self.path.split("?")[0]) in EMPTY_WHEN_MISSING and not os.path.exists(self.translate_path(self.path)):
                return self.empty(EMPTY_WHEN_MISSING[os.path.basename(self.path.split("?")[0])])
            if self.path.startswith("/podium-season/"):
                return self.season_file(self.path[len("/podium-season/"):].split("?")[0])
            if self.path.startswith("/repo/"):
                return self.repo_file(self.path[len("/repo/"):].split("?")[0])
            if self.path.split("?")[0] in PAGE_PATHS:
                with open(PAGE, "rb") as f:
                    return self.send(200, "text/html; charset=utf-8", f.read())
            super().do_GET()

        def send_head(self):
            """A file of the run dir, by its real path, a folder its index.html: never a listing, nor a file a symlink
            leads outside the run dir."""
            if not served(os.path.realpath(root), self.translate_path(self.path)):
                self.send_error(404)
                return None
            return super().send_head()

        def season_file(self, name):
            """A file of the package's season folder, by its bare name: the seasonal layer's script and animations."""
            kind = SEASON_TYPES.get(os.path.splitext(name)[1])
            if not kind or name not in os.listdir(SEASON_DIR):
                return self.send_error(404)
            with open(os.path.join(SEASON_DIR, name), "rb") as f:
                return self.send(200, kind, f.read())

        def open_run(self, run):
            """Redirect to the Podium of run `run` on this machine, the page's own fragment (the deep link) kept by the
            browser: this server if it serves it, else the one reach() finds or starts; else a page saying how to open
            it. Only a port number of this machine goes into the Location."""
            if not RUN_SLUG.match(run):
                return self.send_error(400)
            p = load_podium(root)
            if p and run_slug(p) == run:
                return self.redirect("/")
            port = reach(run, self.server.server_address[1])
            if port:
                return self.redirect(f"http://127.0.0.1:{port}/")
            page = f"<!doctype html><meta charset=utf-8><title>Podium</title><body style=\"font:16px system-ui;max-width:40em;margin:4em auto\"><h1>This run isn't open here</h1><p>No Podium on this machine serves the run <b>{run}</b>. In your checkout of the run, start one, then open the link again:</p><pre>podium server --detach</pre>"
            self.send(404, "text/html; charset=utf-8", page.encode())

        def redirect(self, to):
            self.send_response(302)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def repo_file(self, rel):
            """A file of the repo the run dir sits in, read-only: a mock kept outside the run dir."""
            base = os.path.realpath(repo_dir(root))
            asked = os.path.join(base, urllib.parse.unquote(rel))
            full = served(base, asked)
            if not full:
                return self.send_error(404)
            if os.path.isdir(asked) and not rel.endswith("/"):
                return self.redirect(f"/repo/{rel}/")
            with open(full, "rb") as f:
                self.send(200, mimetypes.guess_type(full)[0] or "application/octet-stream", f.read())

        def do_POST(self):
            url = urlparse(self.path)
            first = ([p for p in url.path.split("/") if p] or [""])[0]
            if url.path == "/restart":
                threading.Thread(target=restart, daemon=True).start()
                return self.reply(202, {"restarting": True})
            if url.path == "/pull":
                return self.reply(200, pull_run(root) or {"result": "OFF"})
            if first == "runs":
                return self.start(url.path.split("/")[2:])
            if first == "reviewed":
                return self.reviewed(urllib.parse.unquote(url.path[len("/reviewed/"):]), parse_qs(url.query))
            if first == "owner":
                return self.give(urllib.parse.unquote(url.path[len("/owner/"):]), parse_qs(url.query, keep_blank_values=True).get("to", [None])[0])
            if first == "status":
                q = parse_qs(url.query)
                return self.state(urllib.parse.unquote(url.path[len("/status/"):]), q.get("to", [""])[0], q.get("reason", [None])[0])
            if first == "priority":
                return self.priority(urllib.parse.unquote(url.path[len("/priority/"):]), parse_qs(url.query).get("level", [""])[0])
            if first == "title":
                return self.rename(urllib.parse.unquote(url.path[len("/title/"):]), parse_qs(url.query, keep_blank_values=True).get("to", [""])[0])
            if first == "report-comment":
                return self.report_comment(urllib.parse.unquote(url.path[len("/report-comment/"):]), parse_qs(url.query))
            if not url.path.startswith("/human/") and first not in ACT_ON and not watcher_running(podium_dir(root)):
                return self.reply(409, {"error": "no orchestrator is watching"})
            if url.path.startswith("/handoff/"):
                return self.handoff(url.path[len("/handoff/"):], take=True)
            if url.path.startswith("/human/"):
                return self.toggle(url.path[len("/human/"):], parse_qs(url.query).get("until", [None])[0])
            parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
            action = parts[0] if parts else ""
            if action == "asana":
                return self.link_asana(parts[1] if len(parts) > 1 else None, parse_qs(url.query).get("url", [""])[0].strip())
            if action == "report-reply":
                return self.report_reply(urllib.parse.unquote(url.path[len("/report-reply/"):]))
            if action == "asana-done":
                return self.asana_done(parts[1] if len(parts) > 1 else "", parse_qs(url.query).get("choice", [""])[0])
            story = "/".join(parts[1:]) or None
            p = load_podium(root)
            if action in ("build-all", "stop") and not story and p:
                active = active_milestone(p)
                story = active and ref_of(p.data, active)
            if not p or action not in extension.actions(extension.load(p)[0]) or (not story and action not in RUN_ACTIONS):
                return self.reply(404, {"error": "unknown action"})
            if action in RUN_ACTIONS:
                if story:
                    return self.reply(404, {"error": "unknown id"})
            elif action in SETTLE and story == "all":
                answered = self.answered()
                story = ",".join(i for i in self.known_ids(p, action) if i not in answered)
                if not story:
                    return self.reply(404, {"error": f"nothing to {action}"})
            elif not all(REF_ID.match(x) for x in story.split("/")) or story not in self.known_ids(p, action):
                return self.reply(404, {"error": "unknown id"})
            line = {"action": action, "story": story, "at": NOW()}
            if action == "report":
                cover = parse_qs(url.query).get("cover", [""])[0]
                if not report_cover(cover):
                    return self.reply(400, {"error": "cover is since, all or a date (YYYY-MM-DD)"})
                line = {"action": action, "story": story, "cover": cover, "at": line["at"]}
            note = (parse_qs(url.query).get("note", [""])[0] or "").strip()[:500]
            if action in SETTLE and note:
                line["note"] = note
            self.queue(line)

        def start(self, parts):
            """POST /runs/<slug>/start: the URL of leased run `slug`'s Podium, started as /open starts it when stopped."""
            if len(parts) != 2 or parts[1] != "start":
                return self.reply(404, {"error": "unknown action"})
            slug, own = urllib.parse.unquote(parts[0]), self.server.server_address[1]
            if not RUN_SLUG.match(slug):
                return self.reply(400, {"error": "not a run slug"})
            p = load_podium(root)
            if p and run_slug(p) == slug:
                return self.reply(200, {"url": f"http://127.0.0.1:{own}/"})
            if slug not in ports.read():
                return self.reply(404, {"error": f"no lease for {slug}"})
            port = reach(slug, own)
            if not port:
                return self.reply(502, {"error": f"{slug} didn't start: see server.log in its podium folder"})
            self.reply(200, {"url": f"http://127.0.0.1:{port}/"})

        def do_PUT(self):
            url = urlparse(self.path)
            if url.path == "/report-draft":
                return self.report_draft(parse_qs(url.query).get("path", [""])[0])
            self.reply(404, {"error": "unknown action"})

        def report_draft(self, path):
            """PUT /report-draft?path=<draft> with the edited draft as its body: replaces the quest report's draft,
            `project.quest.report.draft`, a .json file of the run dir's reports/ (never podium.json, nor code, whatever a
            synced podium.json names), while it is ready to read. It needs no watcher."""
            try:
                size = int(self.headers.get("Content-Length") or "")
            except ValueError:
                return self.reply(411, {"error": "a draft needs its Content-Length"})
            if size > REPORT_DRAFT_MAX:
                return self.reply(413, {"error": "the draft is over 256 KB"})
            try:
                draft = json.loads(self.rfile.read(size).decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return self.reply(400, {"error": "the draft is not JSON"})
            if not isinstance(draft, dict):
                return self.reply(400, {"error": "the draft is not a JSON object"})
            p = load_podium(root)
            report = report_of(p)
            if not isinstance(report.get("draft"), str) or path != report["draft"]:
                return self.reply(409, {"error": "that is not the quest report's draft"})
            if report.get("status") != "ready":
                return self.reply(409, {"error": "the draft is not ready to edit"})
            base = os.path.realpath(os.path.join(root, "reports"))
            full = os.path.realpath(os.path.join(root, path))
            if os.path.isabs(path) or not full.endswith(".json") or not contains(base, full) or not os.path.isdir(os.path.dirname(full)):
                return self.reply(400, {"error": "the draft is not a .json file of the run dir's reports/"})
            write_atomic(full, json.dumps(draft, indent=1, ensure_ascii=False) + "\n")
            self.reply(200, {"saved": path})

        def report_comment(self, cid, query):
            """POST /report-comment/<id>?answer=1|0 or ?handled=1|0: answer a comment on the last quest report in the
            next one, or mark it handled. Written to podium.json at once; it needs no watcher."""
            given = [(k, query[k][0]) for k in ("answer", "handled") if k in query]
            if len(given) != 1 or given[0][1] not in ("0", "1"):
                return self.reply(400, {"error": "answer or handled, 1 or 0"})
            (field, value), p = given[0], load_podium(root)
            comments = report_of(p, "reportComments", list)
            c = next((c for c in comments if isinstance(c, dict) and str(c.get("id")) == cid), None)
            if not c:
                return self.reply(404, {"error": "unknown comment"})
            if value == "1":
                c[field] = True
            else:
                c.pop(field, None)
            p.save()
            self.reply(200, {"id": c.get("id"), field: value == "1"})

        def report_reply(self, cid):
            """POST /report-reply/<id> with the reply as its plain-text body: stores it on that comment of the quest
            report as queued and asks the orchestrator to post it."""
            p = load_podium(root)
            c = next((c for c in report_of(p, "reportComments", list) if isinstance(c, dict) and str(c.get("id")) == cid), None)
            if not c:
                return self.reply(404, {"error": "unknown comment"})
            try:
                size = int(self.headers.get("Content-Length") or "")
            except ValueError:
                return self.reply(411, {"error": "a reply needs its Content-Length"})
            if size > REPORT_REPLY_MAX:
                return self.reply(413, {"error": "the reply is over 4000 bytes"})
            try:
                text = self.rfile.read(size).decode("utf-8").strip()
            except UnicodeDecodeError:
                return self.reply(400, {"error": "the reply is not text"})
            if not text:
                return self.reply(400, {"error": "the reply is empty"})
            now = NOW()
            c["reply"] = {"text": text, "at": now, "status": "queued"}
            p.save()
            self.queue({"action": "report-reply", "story": cid, "at": now})

        def do_DELETE(self):
            if self.path.startswith("/handoff/"):
                return self.handoff(self.path[len("/handoff/"):], take=False)
            self.reply(404, {"error": "unknown action"})

        def assets(self, ref):
            p = load_podium(root)
            if self.milestone_of(p, ref) is not None:
                self.reply(200, {"milestone": ref, "assets": assets.of_milestone(root, p.data, ref)})

        def milestone_of(self, p, ref):
            """The milestone `ref` names, or None with the error answered: 404 for none, 409 for several."""
            try:
                if not p:
                    raise NotFound(ref)
                return find_milestone(p.data, ref)
            except NotFound:
                self.reply(404, {"error": "unknown milestone"})
            except Ambiguous as e:
                self.reply(409, {"error": str(e)})
            return None

        def handoff(self, ident, take):
            p = load_podium(root)
            m, story = story_of(p, urllib.parse.unquote(ident)) if p else (None, None)
            if not story or (take and story.get("status") != "todo"):
                return self.reply(404, {"error": "no story to hand off" if take else "unknown id"})
            path, key = os.path.join(podium_dir(root), "handoffs.json"), f"{ref_of(p.data, m)}/{story['id']}"
            text = None
            if take:
                text = self.ask("handoff", key)
                if not isinstance(text, str):
                    return
            taken = handoffs(root)
            if take:
                taken[key] = {"at": NOW()}
            else:
                taken.pop(key, None)
            write_atomic(path, json.dumps(taken, indent=1))
            if not take:
                return self.reply(200, {"released": key})
            self.text(text)

        def ask(self, kind, target, fallback=None):
            """The extension's prompt for `target`, else `fallback`; else None, the error already answered: 501
            without an extension prompt, 404 when it has none for the target, 500 when it fails."""
            p = load_podium(root)
            module, why = extension.load(p) if p else (None, None)
            hook = extension.prompt(module)
            if not hook:
                if fallback is None:
                    self.reply(501, {"error": why or NO_PROMPT})
                return fallback
            try:
                text = hook(p, kind, target)
            except (Exception, SystemExit) as e:
                self.reply(500, {"error": f"{type(e).__name__}: {e}"})
                return None
            if text is None:
                text = fallback
            if text is None:
                self.reply(404, {"error": "unknown id"})
            return text

        def text(self, text):
            self.send(200, "text/plain; charset=utf-8", (text if text.endswith("\n") else text + "\n").encode())

        def prompt(self, kind, id_):
            if kind == "plan":
                p = load_podium(root)
                m = self.milestone_of(p, id_)
                if not m:
                    return
                ref = ref_of(p.data, m)
                command = orchestrator_of(p.data)["command"]
                text = self.ask("plan", ref, f"{command} {ref}" if command else None)
            elif kind == "assign":
                p = load_podium(root)
                m, story = story_of(p, id_) if p else (None, None)
                if not story:
                    return self.reply(404, {"error": "unknown id"})
                text = self.ask("assign", f"{ref_of(p.data, m)}/{story['id']}")
            else:
                return self.reply(404, {"error": "unknown id"})
            if isinstance(text, str):
                self.text(text)

        def toggle(self, mode, until):
            """Override the hours until `until` (HH:MM, the next one) or the next change of hours; `auto` clears it."""
            if mode not in ("available", "mobile", "unavailable", "auto"):
                return self.reply(404, {"error": "unknown mode"})
            try:
                set_toggle(mode, None if mode == "auto" else until)
            except ValueError as e:
                return self.reply(400, {"error": str(e)})
            self.reply(200, availability())

        def link_asana(self, epic, link):
            """POST /asana[/<epic>]?url=<Asana link>: queue a link for the orchestrator to map
            (an epic id links that epic to a task; none links a project or a task as a new epic)."""
            if not ASANA_URL.match(link):
                return self.reply(400, {"error": "not an Asana link"})
            if epic is not None:
                if not STORY_ID.match(epic) or epic not in self.epic_ids():
                    return self.reply(404, {"error": "unknown epic"})
            self.queue({"action": "asana", "story": epic, "note": link, "at": NOW()})

        def asana_done(self, mid, choice):
            """POST /asana-done/<milestone>?choice=<drop|keep>: the user's answer for a milestone
            completed in Asana but not landed here (skip building it, or keep it)."""
            if choice not in ("drop", "keep"):
                return self.reply(404, {"error": "unknown milestone or choice"})
            if not self.milestone_of(load_podium(root), mid):
                return
            self.queue({"action": "asana-done", "story": mid, "note": choice, "at": NOW()})

        def reviewed(self, mid, query):
            """POST /reviewed/<milestone>?number=<n>[&repo=<repo>]: the user looked at the milestone's PR. Records a
            `reviewed` event for the milestone's owner and saves it at once, so the owner's watcher prints REVIEWED;
            it needs no watcher here."""
            repo, number = query.get("repo", [""])[0], query.get("number", [""])[0]
            p = load_podium(root)
            m = self.milestone_of(p, mid)
            if not m:
                return
            pr = m and ((m.get("repos") or {}).get(repo) or {}).get("pr") if repo else m and m.get("pr")
            if not isinstance(pr, dict) or str(pr.get("number")) != number:
                return self.reply(404, {"error": "unknown milestone or PR"})
            fields = {k: v for k, v in (("repo", repo), ("state", pr.get("state")), ("owner", m.get("owner"))) if v}
            p.event("reviewed", m["id"], number=pr.get("number"), **fields)
            threading.Thread(target=sync.autosave, args=(p,), daemon=True).start()
            self.reply(202, {"reviewed": p.new_events[-1]})

        def priority(self, target, level):
            """POST /priority/<milestone>?level=must|should|nice, or /priority/epic/<epic>?level=...: set its
            priority (nice to have clears it). Written to podium.json at once; it needs no watcher."""
            if level not in PRIORITIES:
                return self.reply(400, {"error": "level is must, should or nice"})
            p = load_podium(root)
            if not target.startswith("epic/"):
                m = self.milestone_of(p, target)
                if m:
                    self.reply(200, {"id": m["id"], "priority": set_priority(p, target, level)})
                return
            x = next((x for x in (p.epics() if p else []) if x.get("id") == target[len("epic/"):]), None)
            if not x:
                return self.reply(404, {"error": "unknown epic"})
            prioritise(x, level)
            p.save()
            self.reply(200, {"id": x["id"], "priority": x.get("priority")})

        def rename(self, mid, to):
            """POST /title/<milestone>?to=<title>: anyone may rename a milestone. Written to podium.json at once; it needs
            no watcher."""
            p = load_podium(root)
            if not self.milestone_of(p, mid):
                return
            try:
                self.reply(200, {"id": mid, "title": set_title(p, mid, to)})
            except ValueError as e:
                self.reply(400, {"error": str(e)})

        def state(self, mid, to, reason=None):
            """POST /status/<milestone>?to=open|later|closed|external[&reason=...] (paused is later): anyone may put off,
            close (dropped), reopen or stop on something outside the run (external) a milestone, refused once it landed
            or moved, and while it is working for anything but external. Written to podium.json at once; it needs no
            watcher."""
            if to not in STATES:
                return self.reply(400, {"error": "to is open, later, closed or external"})
            p = load_podium(root)
            if not self.milestone_of(p, mid):
                return
            try:
                status = set_milestone_state(p, mid, to, reason if to == "external" else None)
            except (Building, Finished) as e:
                return self.reply(409, {"error": str(e)})
            self.reply(200, {"id": mid, "status": status})

        def give(self, mid, to):
            """POST /owner/<milestone>?to=<person>, or ?to= for nobody: anyone may reassign a milestone to someone in the
            run's people, refused while it is building. Written to podium.json at once; it needs no watcher."""
            p = load_podium(root)
            if to is None:
                return self.reply(400, {"error": "to is a person, or empty for nobody"})
            if not self.milestone_of(p, mid):
                return
            people = p.data.get("people") if isinstance(p.data.get("people"), dict) else {}
            if to and to not in people and to != p.me:
                return self.reply(400, {"error": f"{to} is not in this run's people"})
            try:
                give_milestone(p, mid, to or None)
            except Building as e:
                return self.reply(409, {"error": str(e)})
            self.reply(200, {"id": mid, "owner": to or None})

        def queue(self, line):
            os.makedirs(podium_dir(root), exist_ok=True)
            with open(os.path.join(podium_dir(root), "requests.jsonl"), "a") as f:
                f.write(json.dumps(line) + "\n")
            self.reply(202, {"queued": line})

        def answered(self):
            """Assumption ids the user already confirmed or reversed in the Podium, waiting for the orchestrator."""
            try:
                with open(os.path.join(podium_dir(root), "requests.jsonl")) as f:
                    lines = [json.loads(l) for l in f if l.strip()]
            except (OSError, ValueError):
                return set()
            return {i for r in lines if isinstance(r, dict) and r.get("action") in SETTLE
                    for i in str(r.get("story") or "").split(",")}

        def epic_ids(self):
            p = load_podium(root)
            return {e.get("id") for e in p.epics()} if p else set()

        def known_ids(self, p, action):
            """plan, build-all, stop, claim and proceed → milestone refs; assign → story ids of the active milestone, and
            <milestone ref>/<story> of every milestone; confirm and reverse → the numbers of the open assumptions, in
            order; domain-story → epic and milestone ids; an extension's action → any of these but the numbers."""
            if action in SETTLE:
                return [i for i, a in p.numbered_assumptions() if isinstance(a, dict) and a.get("status") == "open"]
            milestones = {ref_of(p.data, m) for m in p.milestones()}
            epics = {e.get("id") for e in p.epics()}
            if action == "domain-story":
                return epics | milestones
            if action in MILESTONE_ACTIONS:
                return milestones
            active = active_milestone(p)
            stories = ({s.get("id") for s in (active or {}).get("stories", [])}
                       | {f"{ref_of(p.data, m)}/{s.get('id')}" for m in p.milestones() for s in m.get("stories", [])})
            return stories if action == "assign" else stories | milestones | epics

        def empty(self, body):
            if isinstance(body, dict):
                return self.reply(200, body)
            self.send(200, "text/plain", body.encode())

        def reply(self, code, body):
            self.send(code, "application/json", json.dumps(body).encode())

        def send(self, code, content_type, data):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def free_port(start):
    for port in range(start, start + PORTS):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    sys.exit(f"no free port in {start}-{start + PORTS - 1}")


def lan_address():
    """The machine's IPv4 address on its network, the one a route out leaves from (a UDP connect sends nothing); None
    with no network."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.254.254.254", 1))
            ip = s.getsockname()[0]
        except OSError:
            return None
    return None if ip.startswith("127.") or ip == "0.0.0.0" else ip


def serve_lan(port):
    """Answer the machine's LAN IP and `.local` name as well, behind a key: a restart's, else a new one."""
    ip = lan_address()
    name = socket.gethostname().split(".")[0].lower()
    hosts = {f"{h}:{port}" for h in (ip, name and f"{name}.local") if h}
    LAN.update(key=os.environ.pop(LAN_KEY, None) or secrets.token_urlsafe(32), hosts=hosts,
               origins={f"http://{h}" for h in hosts}, url=ip and f"http://{ip}:{port}/", cookie=f"podium-{port}")
    if LAN["url"]:
        print(f"lan {LAN['url']}?key={LAN['key']}", flush=True)
    else:
        print("podium server: --lan found no network address; only this machine can open the Podium", file=sys.stderr,
              flush=True)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    ap = argparse.ArgumentParser(prog="podium server")
    ap.add_argument("--dir")
    ap.add_argument("--port", type=int, help="the first free port from this one instead of the run's lease, which it becomes")
    ap.add_argument("--idle", type=float, default=60, help="minutes without activity before stopping; 0 = never")
    ap.add_argument("--detach", action="store_true", help="print the URL, then keep serving in the background")
    ap.add_argument("--git-every", type=float, default=5, help="minutes between fetches for GET /git; 0 = never")
    ap.add_argument("--version-every", type=float, default=30, help="minutes between checks of who runs an old Podium; 0 = never")
    ap.add_argument("--lan", action="store_true", help="also serve the LAN, to whoever holds the printed lan URL's key")
    args = ap.parse_args(argv)
    root = run_dir(args.dir)
    exclude_run_files(root)
    p = load_podium(root)
    slug = run_slug(p) if p else None
    try:
        port = ports.take(slug, root, PORT, PORTS, args.port) if slug else free_port(args.port or PORT)
    except ports.Served as e:
        sys.exit(f"podium server: {slug} is already served at http://127.0.0.1:{e.port}/")
    server = ThreadingHTTPServer(("0.0.0.0" if args.lan else "127.0.0.1", port), make_handler(root))
    ARGV[:] = [a for a in argv if a != "--detach"] + ["--dir", root, "--port", str(port)]
    print(f"http://127.0.0.1:{port}/", flush=True)
    if args.lan:
        serve_lan(port)
    if args.detach:
        if os.fork():
            os._exit(0)
        os.setsid()
        os.makedirs(podium_dir(root), exist_ok=True)
        log = open(os.path.join(podium_dir(root), "server.log"), "a")
        os.dup2(log.fileno(), sys.stdout.fileno())
        os.dup2(log.fileno(), sys.stderr.fileno())
        os.dup2(os.open(os.devnull, os.O_RDONLY), sys.stdin.fileno())
        print(f"{datetime.now():%H:%M} serving http://127.0.0.1:{port}/", flush=True)
    if args.git_every > 0:
        threading.Thread(target=watch_git, args=(root, args.git_every), daemon=True).start()
    threading.Thread(target=auto_pull, args=(root,), daemon=True).start()
    threading.Thread(target=auto_tick, args=(root,), daemon=True).start()
    if slug:
        threading.Thread(target=keep_lease, args=(slug, root, port), daemon=True).start()
    if args.version_every > 0:
        threading.Thread(target=watch_versions, args=(root, version.running(), args.version_every * 60), daemon=True).start()
    if args.idle > 0:
        threading.Thread(target=stop_when_idle, args=(server, root, args.idle), daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
