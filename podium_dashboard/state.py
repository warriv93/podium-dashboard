"""Read and change `podium.json` without loading it into the agent's context.

Every write is atomic (temp file, then rename) and stamps `updatedAt`. It writes
only this command's changes, onto podium.json as it is at that moment, under the
run's lock: a command that runs for minutes keeps every write other commands
made meanwhile.
The files live in the run dir's `podium/` folder (podium_dir).
Build-all is per milestone, `milestones[].buildAll`: a top-level `buildAll`
(an older run's, or `set . buildAll=…`) is the active milestone's, and every
load and write moves it there.
"""
import contextlib
import copy
import fcntl
import json
import math
import os
import re
import secrets
import sys
import time
import urllib.request

from podium_dashboard.files import NOW, comparable, write_atomic
from podium_dashboard.human import (DAYS, HOURS, HUMAN_FILE, availability, day_set, human_hours,  # noqa: F401
                                    human_line, human_state, in_hours, local, me, next_change, write_human)
from podium_dashboard.merge import DuplicateIds, rebase
from podium_dashboard.oplog import ENVELOPE, GENESIS, LogSkipped, OpLog, diff

STAGES = ("STARTED", "RED", "GREEN", "REFACTOR", "FIX", "NOTE", "CONTRACT", "COMMITTED", "FAILED")
ACT_ON = {"confirm", "reverse", "asana", "asana-done", "asana-complete"}
WATCHER_LIVE = 30
ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def valid_id(x):
    """Whether `x` is an id safe to use as a path component: an epic's, milestone's or story's from podium.json."""
    return isinstance(x, str) and bool(ID.fullmatch(x))


def prefix_of(mid):
    """The letters a milestone id starts with, `M` when none: the prefix its renumbered id keeps."""
    return re.match(r"[A-Za-z]*", mid)[0] or "M"


def podium_dir(root):
    """The orchestrator's own folder in the run dir, `<run dir>/podium/`; a run begun before it keeps its files in
    the run dir itself (podium.json at the top) and is read there until they are moved."""
    d = os.path.join(root, "podium")
    legacy = not os.path.exists(os.path.join(d, "podium.json")) and os.path.exists(os.path.join(root, "podium.json"))
    return root if legacy else d


def find_run(d):
    """The nearest run dir at or above d: one holding podium/podium.json, or a repo's .deep-plan run (podium.json
    in .deep-plan/podium/, or at its top in a run from before podium/)."""
    while True:
        for run in (d, os.path.join(d, ".deep-plan")):
            if os.path.isfile(os.path.join(run, "podium", "podium.json")) or (run != d and os.path.isfile(os.path.join(run, "podium.json"))):
                return run
        if os.path.dirname(d) == d:
            return None
        d = os.path.dirname(d)


class Podium:
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.dir = podium_dir(self.root)
        self.path = os.path.join(self.dir, "podium.json")
        self.repo = os.path.dirname(self.root)
        self.held = None
        self.new_events = []
        self.changes = []
        self.oplog = OpLog(os.path.join(self.dir, "log"))
        self.rewritten = {}
        self.lock_fd, self.lock_depth = None, 0
        self._me = None
        self.load()
        self.opened = self.base

    def read(self):
        """podium.json as it is on disk now; {} before the first write."""
        try:
            with open(self.path) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def load(self):
        """Read podium.json afresh into `data`; `base`, the copy as read, is what save() measures this command's
        changes against."""
        self.data = self.read()
        self.base = copy.deepcopy(self.data)
        self.adopt_build_all()
        self.adopt_later()

    @contextlib.contextmanager
    def locked(self):
        """The run's lock (flock on the podium dir), held while a command reads and writes podium.json or
        events.jsonl, so two podium commands never write at once. Re-entrant."""
        if not self.lock_depth:
            os.makedirs(self.dir, exist_ok=True)
            self.lock_fd = os.open(self.dir, os.O_RDONLY)
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX)
        self.lock_depth += 1
        try:
            yield
        finally:
            self.lock_depth -= 1
            if not self.lock_depth:
                os.close(self.lock_fd)

    def refresh(self):
        """Catch up with podium.json as other commands left it, keeping this command's changes: after a long step,
        before deciding anything from `data`. Objects taken from `data` before it are stale."""
        with self.locked():
            fresh = self.read()
            self.data, self.base = rebased(self.base, self.data, fresh), copy.deepcopy(fresh)
        self.adopt_build_all()
        self.adopt_later()

    def adopt_build_all(self):
        """Build-all is per milestone: a top-level `buildAll` becomes the active milestone's (none: it is dropped)."""
        if "buildAll" in self.data:
            flag = self.data.pop("buildAll")
            with contextlib.suppress(LookupError):
                find_milestone(self.data, self.active().get("milestone"))["buildAll"] = flag

    def adopt_later(self):
        """Parked and later are one state: a parked milestone is later."""
        for m in self.milestones():
            if m.get("status") == "parked":
                m["status"] = "later"

    def save(self):
        """Write this command's changes since load onto podium.json as it is now, so a write another command made
        meanwhile stays. Objects taken from `data` before it are stale."""
        with self.locked():
            fresh = self.read()
            self.data = rebased(self.base, self.data, fresh)
            if self.log_synced():
                with_uids(self.data, lambda epic, m: secrets.token_hex(6))
            refuse_new_duplicates(fresh, self.data)
            self.adopt_build_all()
            self.adopt_later()
            self.data["updatedAt"] = NOW()
            write_atomic(self.path, json.dumps(self.data, indent=2, ensure_ascii=False) + "\n")
            self.log(fresh, self.data)
            self.changes = []
            self.base = copy.deepcopy(self.data)

    def log_synced(self):
        """Whether the run's state is the fold of everyone's log: its log folder holds genesis.json."""
        return os.path.exists(os.path.join(self.oplog.folder, GENESIS))

    def change(self, type_, **fields):
        """Name what the next save means beyond its field changes, as `type_` with `fields`: its op log line says so.
        A field may not reuse a key of the line itself."""
        taken = set(fields) & ENVELOPE
        if taken:
            raise ValueError(f"change {type_!r}: {', '.join(sorted(taken))} name keys of the log line")
        self.changes.append({"type": type_, **fields})

    def log(self, before, after, type_=None, **fields):
        """Append the ops from `before` to `after` to this person's op log, as `type_`, else as the one change named
        since the last save, else `batch` with every one under `changes`, else `set`. A log that can't be written is
        reported and skipped: podium.json is already saved."""
        if type_ is None and len(self.changes) == 1:
            type_, fields = self.changes[0]["type"], {k: v for k, v in self.changes[0].items() if k != "type"}
        elif type_ is None and self.changes:
            type_, fields = "batch", {"changes": self.changes}
        if self.log_synced():
            before, after = comparable(before), comparable(after)
        ops = diff(before, after)
        seen = labels_seen(after, ops) if self.log_synced() else {}
        if seen:
            fields = {**fields, "labels": seen}
        try:
            self.oplog.append(self.me, type_ or "set", ops, before, **fields)
        except LogSkipped as e:
            print(f"LOG SKIPPED {e}", file=sys.stderr)

    def event(self, type_, milestone=None, story=None, **fields):
        backdated = bool(fields.get("at"))
        line = {"at": fields.pop("at", None) or NOW(), "type": type_, **fields}
        if self.per_person():
            line.setdefault("by", self.me)
        if milestone:
            line["milestone"] = milestone
        if story:
            line["story"] = story
        if not backdated:
            self.new_events.append(line)
        if self.held is not None:
            self.held.append(line)
            return
        with self.locked(), open(os.path.join(self.dir, "events.jsonl"), "a") as f:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    def release(self):
        """Append the events a batch held back, in order, in one write."""
        held, self.held = self.held or [], None
        if held:
            with self.locked(), open(os.path.join(self.dir, "events.jsonl"), "a") as f:
                f.writelines(json.dumps(line, ensure_ascii=False) + "\n" for line in held)
        return len(held)

    @property
    def me(self):
        if self._me is None:
            self._me = me(os.path.dirname(os.path.abspath(self.dir)))
        return self._me

    def synced(self):
        s = self.data.get("sync")
        return isinstance(s, dict) and bool(s.get("enabled"))

    def per_person(self):
        """Whether each person's active, needsYou and assumptions are written to `people.<me>`: in a run that syncs or
        has a `people` block. Any other run keeps them at the top level."""
        return self.synced() or isinstance(self.data.get("people"), dict)

    def person(self):
        people = self.data.get("people")
        found = people.get(self.me) if isinstance(people, dict) else None
        return found if isinstance(found, dict) else {}

    def own(self):
        """The object this person's active, needsYou and assumptions are written to."""
        return person_of(self.data, self.me) if self.per_person() else self.data

    def mine(self, key, default=None):
        """This person's `key`: people.<me>'s, else the top-level one of a run from before `people`."""
        found = self.person()
        return found[key] if key in found else self.data.get(key, default)

    def active(self):
        return self.mine("active") or {}

    def needs_you(self):
        return self.mine("needsYou")

    def assumptions_list(self):
        return [a for _, a in self.numbered_assumptions()]

    def numbered_assumptions(self):
        """[(number, assumption)]: in a per-person run this person's own, numbered `<n>`, then the top-level ones from
        before `people`, numbered `t<n>`; in any other run the top-level ones, numbered `<n>`."""
        top = self.data.get("assumptions")
        top = top if isinstance(top, list) else []
        if not self.per_person():
            return [(str(i), a) for i, a in enumerate(top)]
        own = self.person().get("assumptions")
        own = own if isinstance(own, list) else []
        return [(str(i), a) for i, a in enumerate(own)] + [(f"t{i}", a) for i, a in enumerate(top)]

    def epics(self):
        return self.data.get("epics", [])

    def milestones(self):
        return [m for e in self.epics() for m in e.get("milestones", [])]

    def milestone(self, ref=None):
        """The milestone `ref` (`<id>` or `<id>@<epic>`, else the active one) names; raises NotFound or Ambiguous."""
        return find_milestone(self.data, ref or self.active().get("milestone"))

    def story(self, sid, ref=None):
        m = self.milestone(ref)
        s = next((s for s in m.get("stories", []) if s.get("id") == sid), None)
        if not s:
            sys.exit(f"no story {sid!r} in {m['id']}")
        return m, s

    def resolve(self, target):
        """(object, milestone ref, story id) for a target."""
        if target == ".":
            return self.data, self.active().get("milestone"), None
        if target == "me":
            return self.own(), self.active().get("milestone"), None
        if target.startswith("epic:"):
            e = next((e for e in self.epics() if e.get("id") == target[5:]), None)
            if not e:
                sys.exit(f"no epic {target[5:]!r}")
            return e, None, None
        if target.startswith("milestone:"):
            m = self.milestone(target[10:] or None)
            return m, ref_of(self.data, m), None
        ref, _, sid = target.rpartition("/")
        m, s = self.story(sid, ref or None)
        return s, ref_of(self.data, m), s["id"]

    def handed_off(self, m):
        """Ids of m's stories the user took to a session of their own (handoffs.json, the Podium's copy button)."""
        try:
            with open(os.path.join(self.dir, "handoffs.json")) as f:
                keys = (ref_of(self.data, m) + "/", m.get("id") + "/")
                return {k.rsplit("/", 1)[1] for k in json.load(f) if k.startswith(keys)}
        except (OSError, ValueError):
            return set()

    def ready(self, m):
        done = {s["id"] for s in m.get("stories", []) if s.get("status") == "done"}
        away = self.handed_off(m)
        return [s["id"] for s in m.get("stories", [])
                if s.get("status") == "todo" and s["id"] not in away
                and set(s.get("deps", []) + s.get("overlapAfter", [])) <= done]


def rebased(base, mine, theirs):
    try:
        return rebase(base, mine, theirs)
    except DuplicateIds as e:
        sys.exit(f"podium: {e}")


def milestone_homes(data):
    """{milestone id: [the id of each epic holding a milestone with it, in run order]} of a podium.json's data."""
    homes = {}
    for epic, m in homed_milestones(data):
        if isinstance(m.get("id"), str) and m["id"]:
            homes.setdefault(m["id"], []).append(epic)
    return homes


def split_ref(ref):
    """(id, epic or None) of a milestone ref, `<id>` or `<id>@<epic>`."""
    mid, at, epic = ref.rpartition("@")
    return (mid, epic) if at else (ref, None)


class NotFound(LookupError):
    def __init__(self, ref):
        super().__init__(ref)
        self.ref = ref

    def __str__(self):
        return f"no milestone {self.ref!r}" if self.ref else "no active milestone"


class Ambiguous(LookupError):
    def __init__(self, mid, matches):
        super().__init__(mid, matches)
        self.id, self.matches = mid, matches

    def __str__(self):
        named = ", ".join(f'{self.id}@{epic} "{m.get("title") or ""}" ({m.get("owner") or "-"})' for epic, m in self.matches)
        return f"AMBIGUOUS {self.id}: {named}; name one as milestone:{self.id}@{self.matches[-1][0]}"


def homed_milestones(data):
    """[(epic id, milestone)] of a podium.json's data, in run order."""
    epics = data.get("epics") if isinstance(data, dict) else None
    out = []
    for e in epics if isinstance(epics, list) else []:
        milestones = e.get("milestones") if isinstance(e, dict) else None
        out += [(str(e.get("id")), m) for m in (milestones if isinstance(milestones, list) else []) if isinstance(m, dict)]
    return out


def find_milestone(data, ref):
    """The one milestone `ref` names: `<id>`, or `<id>@<epic>` for the one in that epic. Raises NotFound when none
    does and Ambiguous when several do."""
    if not ref:
        raise NotFound(ref)
    mid, epic = split_ref(ref)
    matches = [(e, m) for e, m in homed_milestones(data) if m.get("id") == mid and epic in (None, e)]
    if not matches:
        raise NotFound(ref)
    if len(matches) > 1:
        raise Ambiguous(mid, matches)
    return matches[0][1]


def ref_of(data, m):
    """The shortest ref naming milestone `m`: its id, with `@<epic>` while another milestone holds that id."""
    homes = [e for e, x in homed_milestones(data) if x.get("id") == m.get("id")]
    here = next((e for e, x in homed_milestones(data) if x is m), None)
    return f"{m['id']}@{here}" if len(homes) > 1 and here is not None else m.get("id")


def duplicate_lines(data):
    """`DUPLICATE <id> in <epic>, <epic>` for each milestone id more than one milestone holds."""
    return [f"DUPLICATE {mid} in {', '.join(epics)}" for mid, epics in milestone_homes(data).items() if len(epics) > 1]


def refuse_new_duplicates(before, after):
    """Exit when `after` holds a milestone id more often than `before` did and more than once: a write never adds a
    duplicate, and a run that already has one can still be written to and fixed."""
    then = milestone_homes(before)
    for mid, epics in milestone_homes(after).items():
        if len(epics) > max(1, len(then.get(mid, []))):
            sys.exit(f"duplicate milestone id {mid} (already in epic {(then.get(mid) or epics)[0]})")


def next_id(data, prefix="M"):
    """The next milestone id with `prefix` no epic holds: one past the highest number of any `<prefix><n>`, `M<n>` or
    research `R<n>` id, which share one sequence."""
    pattern = re.compile(f"(?:{re.escape(prefix)}|M|R)([0-9]+)")
    found = [int(m[1]) for m in map(pattern.fullmatch, milestone_homes(data)) if m]
    return f"{prefix}{max(found, default=0) + 1}"


def with_uids(data, make):
    """Give every milestone of a podium.json's `data` without a `uid` the one `make(epic id, milestone)` returns."""
    for epic, m in homed_milestones(data):
        if not isinstance(m.get("uid"), str):
            m["uid"] = make(epic, m)
    return data


def person_of(data, name):
    """`people.<name>` of a podium.json's data, created when absent."""
    people = data.get("people")
    if not isinstance(people, dict):
        people = data["people"] = {}
    if not isinstance(people.get(name), dict):
        people[name] = {}
    return people[name]


def labels_seen(data, ops):
    """{uid: id} of the milestones of `data` that `ops` name by uid: the label their writer saw."""
    named = {step["uid"] for op in ops for step in op["path"] if isinstance(step, dict) and "uid" in step}
    return {m["uid"]: m.get("id") for _, m in homed_milestones(data) if m.get("uid") in named}


def tell(data, name, reason):
    """Add `reason` to the needsYou of person `name` in podium.json's `data`, after any reason already pending."""
    person = person_of(data, name)
    pending = person["needsYou"] if "needsYou" in person else data.get("needsYou")
    if reason in str(pending.get("reason") if isinstance(pending, dict) else pending):
        return
    if isinstance(pending, dict):
        person["needsYou"] = {**pending, "reason": "; ".join(str(x) for x in (pending.get("reason"), reason) if x)}
    else:
        person["needsYou"] = {"reason": f"{pending}; {reason}" if pending else reason}


CHECKOUT_DIRS = ("repos", "worktrees")


def checkout_path(p, path):
    """The absolute path of a checkout podium.json names (`~` expands; a relative path is relative to the run dir), or
    None when it resolves inside the run dir anywhere but repos/ or worktrees/, which never sync: elsewhere a pull may
    have written it."""
    full = os.path.normpath(os.path.join(p.root, os.path.expanduser(str(path))))
    real, root = os.path.realpath(full), os.path.realpath(p.root)
    below = lambda base: os.path.commonpath([base, real]) == base
    if below(root) and not any(below(os.path.join(root, d)) for d in CHECKOUT_DIRS):
        return None
    return full


def building(m):
    return m.get("status") == "working" and m.get("phase") == "build"


TEXT_KEY = re.compile(r"(^|_)(sha|shas|id|branch|base|ref|commit|story|milestone)$|[a-z](Sha|Shas|Id)$")
SHA_KEY = re.compile(r"(^|_)shas?$|[a-z]Shas?$")


class Number:
    __slots__ = ("text",)

    def __init__(self, text):
        self.text = text


def settle(value, text):
    """`value` with each Number as its text when `text`, else as a JSON number; a number a browser can't read
    (Infinity) raises ValueError."""
    if isinstance(value, dict):
        return {k: settle(v, text) for k, v in value.items()}
    if isinstance(value, list):
        return [settle(v, text) for v in value]
    if not isinstance(value, Number):
        return value
    if text:
        return value.text
    if re.fullmatch(r"-?[0-9]+", value.text):
        return int(value.text)
    number = float(value.text)
    if not math.isfinite(number):
        raise ValueError(value.text)
    return number


def strict_json(raw, text=False):
    """`raw` as JSON, refusing what a browser's JSON.parse refuses: NaN, Infinity and numbers too big for a float.
    Numbers under an id-like key, or every number when `text`, keep their text."""
    def refuse(name):
        raise ValueError(name)

    def pairs(items):
        return {k: settle(v, True) if TEXT_KEY.search(k) else v for k, v in items}
    value = json.loads(raw, parse_int=Number, parse_float=Number, parse_constant=refuse, object_pairs_hook=pairs)
    return settle(value, text)


def parse_value(raw, path=("",)):
    """A `key=value` argument's value: now, @file, else JSON when it parses strictly, else the text. An id-like key
    (sha, a ...Sha, id, a ...Id, branch, base, ref, commit, story, milestone), or any key under a sha one
    (landedSha.api), keeps its text: its numbers, in an object or list too, stay as written, so a SHA like 7e59758
    or 7355178 never turns into a number."""
    path = [path] if isinstance(path, str) else list(path)
    text = bool(TEXT_KEY.search(path[-1]) or any(SHA_KEY.search(k) for k in path[:-1]))
    if raw == "now":
        return NOW()
    if raw.startswith("@"):
        with open(raw[1:]) as f:
            return strict_json(f.read(), text)
    try:
        value = strict_json(raw, text)
    except ValueError:
        if looks_like_json(raw):
            sys.exit(f"{path[-1]}: {raw[:60]!r} looks like JSON but does not parse; quote it or pass @file")
        return raw
    return raw if text and isinstance(value, bool) else value


def looks_like_json(raw):
    """A value bracketed as a list or an object, which stored as text would break every reader of that field."""
    raw = raw.strip()
    return len(raw) > 1 and (raw[0], raw[-1]) in (("[", "]"), ("{", "}"))


def assign(obj, item):
    key, eq, raw = item.partition("=")
    if not eq:
        sys.exit(f"expected key=value, got {item!r}")
    op = "+=" if key.endswith("+") else "="
    key = key.rstrip("+")
    *path, last = key.split(".")
    for k in path:
        if isinstance(obj, list):
            obj = obj[int(k)]
            continue
        if obj.get(k) is None:  # absent, or null like an unopened `pr`
            obj[k] = {}
        obj = obj[k]
    if isinstance(obj, list):
        sys.exit(f"{key}: set a field of the item (key.<n>.field=value)")
    value = parse_value(raw, [*path, last])
    if op == "+=":
        cur = obj.get(last)
        if isinstance(cur, list) or cur is None and not isinstance(value, (int, float)):
            obj.setdefault(last, []).append(value)
        else:
            obj[last] = (cur or 0) + value
    else:
        obj[last] = value


def pairs(items):
    out = {}
    for item in items:
        assign(out, item)
    return out


def http(url, method="GET", timeout=2):
    """A localhost call's JSON answer, or None."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=timeout) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def podium_url(p):
    """(url, /info) of the Podium serving this run, or (None, None): the URL server.log names last, else the
    first port of the server's range whose /info names this run dir."""
    tried = []
    try:
        with open(os.path.join(p.dir, "server.log")) as f:
            tried += re.findall(r"serving (http://\S+?/)\s", f.read())[-1:]
    except OSError:
        pass
    for url in dict.fromkeys(tried + [f"http://127.0.0.1:{port}/" for port in range(8765, 8785)]):
        info = http(url + "info", timeout=1)
        if info and os.path.realpath(info.get("runDir", "")) == os.path.realpath(p.root):
            return url, info
    return None, None


def watcher_span(p, path):
    """(from, to): the byte range of `path` the watcher's current run has read and printed, or (0, 0)."""
    try:
        with open(os.path.join(p.dir, "watcher.json")) as f:
            w = json.load(f)
    except (OSError, ValueError):
        return 0, 0
    key = next((k for k in w.get("offsets", {}) if os.path.realpath(k) == os.path.realpath(path)), None)
    return (w.get("since", {}).get(key, w["offsets"][key]), w["offsets"][key]) if key else (0, 0)


def watcher_running(folder):
    """Whether a watcher is running for the run whose podium dir is `folder`: its heartbeat in watcher.json is under
    WATCHER_LIVE seconds old."""
    try:
        with open(os.path.join(folder, "watcher.json")) as f:
            return time.time() - json.load(f)["at"] < WATCHER_LIVE
    except (OSError, ValueError, KeyError, TypeError):
        return False


def requests_seen(p):
    """The byte offset of requests.jsonl that turns have passed on, from the machine-local cursor.json, or None
    before the first. An older run kept it in podium.json's `requestsSeen`: it moves to cursor.json here, and out
    of podium.json with the caller's next save."""
    legacy = p.data.pop("requestsSeen", None)
    try:
        with open(os.path.join(p.dir, "cursor.json")) as f:
            return json.load(f)["requestsSeen"]
    except (OSError, ValueError, KeyError, TypeError):
        if legacy is not None:
            set_requests_seen(p, legacy)
        return legacy


def set_requests_seen(p, offset):
    with p.locked():
        write_atomic(os.path.join(p.dir, "cursor.json"), json.dumps({"requestsSeen": offset}))


def request_tail(r):
    """What a printed request line carries after its action and id: ` cover=<cover>` for a quest report, ` note=…`."""
    return (f" cover={r['cover']}" if r.get("cover") else "") + (f" note={r['note']}" if r.get("note") else "")


def queued_requests(p):
    """requests.jsonl lines neither an earlier call nor the watcher passed on, as ACT and LIST lines, the cursor moved
    past them; confirm and reverse lines whose assumptions were settled meanwhile drop out."""
    path = os.path.join(p.dir, "requests.jsonl")
    with p.locked():
        if not os.path.exists(path):
            requests_seen(p)
            set_requests_seen(p, 0)  # whatever the Podium queues from now on is new
            return []
        with open(path, "rb") as f:
            data = f.read()
        start = requests_seen(p)
        since, to = watcher_span(p, path)
        start = since if start is None else start  # a run from before the cursor: earlier sessions listed what came before
        start = 0 if start > len(data) else start
        end = data.rfind(b"\n", start) + 1 or start  # whole lines only: one being written waits for the next call
        set_requests_seen(p, end)
    lines, at = [], start
    open_ = {i for i, a in p.numbered_assumptions() if a.get("status") == "open"}
    for raw in data[start:end].splitlines(keepends=True):
        at, here = at + len(raw), at
        if since <= here < to:
            continue
        try:
            r = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        action, ident = r.get("action"), r.get("story") or ""
        if action in ("confirm", "reverse"):
            ident = ",".join(i for i in str(ident).split(",") if i in open_)
            if not ident:
                continue
        lines.append(f"{'ACT' if action in ACT_ON else 'LIST'} {action} {ident}".rstrip() + request_tail(r))
    return lines
