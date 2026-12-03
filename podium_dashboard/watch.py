"""The Podium watcher, run by the orchestrator as a background command: `podium watch [--dir <run dir>] [--paseo
/path/to/paseo] [--once]`, by default for the run `podium` finds from the cwd.

Prints one line per event the orchestrator must act on:

    REQUEST <action> [<id>] [cover=…] [note=…]  a Podium button (requests.jsonl); confirm/reverse <n> settle an assumption; asana [<epic>] note=<Asana link> links Asana;
                                    build-all/stop/proceed <milestone> name the milestone they act on, assign [<milestone>/]<story> its story;
                                    share, with no id, asks to share the run with a colleague; report cover=<since|all|YYYY-MM-DD>,
                                    report-publish and report-comments, with no id, the quest report, and report-reply <comment id>
                                    (README, Quest report); the watcher also prints `REQUEST report-comments` itself
                                    every 10 minutes while the newest report has a url and is under 14 days old
    PROGRESS <story> <line>         a story agent's COMMITTED or FAILED line (stories/<milestone>/<story>.progress);
                                    the other stages only feed the Podium, so they stay out of the agent's context
    PERMISSION <story> <tool>       a Paseo agent waits for approval   (--paseo)
    PERMISSION-CLEARED <story>      that approval was answered          (--paseo)
    IDLE <story>                    a working story's Paseo agent went idle (--paseo)
    HUMAN <available|mobile|unavailable>   the user's availability flipped (hours or the Podium toggle)
    SYNCED <sha> <summary>          a pull brought someone else's saves (sync on): the new events' types by who
                                    made them (`ann: status×2, owner`), else the save's commit subject
    REVIEWED <milestone> [<repo>]#<n> by=<who>   with SYNCED: someone looked at the PR of a milestone this person owns
    UNSYNCED <milestone> <path> <why>   (sync on) a milestone this person owns references a document no save can
                                    carry: outside the run dir, Python code or a native module, or excluded; once per path
    DUPLICATE <id> in <epic>, <epic>    two milestones hold one id, checked after each pull or save (every 60 s);
                                    once while it lasts, again when it comes back
    LAPSE <mode>, nothing building  the last line: nothing needs watching, so it exits

The first report-comments line comes 10 minutes after the watcher starts, and none when one from the page was printed
within the last 10 minutes: the document's comments reach the orchestrator only through its own tools.

It needs watching while the user is available or a story of any milestone is working. Otherwise
the only events left are Podium buttons, which need the user at this computer.

In a run that syncs it pulls every 60 s, skipping a turn while another podium command holds the run's lock, then
saves when a document the run references (an artifact, a brief, a spec, a ledger) changed since the last save here. The
progress lines a pull brings are the other machine's stories: it never prints them, but prints every line logged
here, also one logged while the pull ran. A progress file a save's merge rewrote behind it (a new inode, or shorter
than where it read to) is read whole: it prints the lines it never handled, and only for a story of a milestone the
run has, with no owner or this person.

--once exits after the first events (and the lines that follow within 2 s), so a
background command returns them. It also rewrites watcher.json ({pid, at}, where
it has read up to, `seen`, each progress file's inode and digests of the lines it
handled, and `since`, where this chain of runs started reading) every few
seconds, its heartbeat: the Podium server takes requests only while it is fresh, a
watcher started within 10 minutes of the last one resumes where that one stopped, so
nothing is lost between runs, and `podium requests` skips the requests it printed.
"""
import argparse
import fcntl
import hashlib
import json
import os
import time
from datetime import datetime, timedelta, timezone

from podium_dashboard import sync
from podium_dashboard.files import watched, write_atomic
from podium_dashboard.human import availability
from podium_dashboard.plugins import paseo
from podium_dashboard.server import load_podium, load_run, report_of, run_dir
from podium_dashboard.state import Ambiguous, NotFound, duplicate_lines, find_milestone, podium_dir, request_tail

SYNC_EVERY = 60
REPORT_CHECK_EVERY = 600
REPORT_CHECK_DAYS = 14


def busy(p):
    """Whether another podium command holds the run's lock."""
    if not os.path.isdir(p.dir):
        return False
    fd = os.open(p.dir, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def lines_of(path):
    try:
        with open(path) as f:
            return f.read().splitlines()
    except OSError:
        return []


def summary(before, after):
    """The types of the events in `after` that `before` lacks, grouped by who made them: `ann: status×2, owner`."""
    seen, groups = set(before), {}
    for raw in after:
        if raw in seen or not raw.strip():
            continue
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if isinstance(e, dict):
            types = groups.setdefault(e.get("by"), {})
            kind = str(e.get("type") or "?")
            types[kind] = types.get(kind, 0) + 1
    return "; ".join((f"{who}: " if who else "") + ", ".join(t + (f"×{n}" if n > 1 else "") for t, n in types.items())
                     for who, types in groups.items())


def subject(p, sha):
    g, _ = sync.open_git(p)
    try:
        return g.out("log", "-1", "--format=%s", sha).strip() if g else ""
    except sync.SyncError:
        return ""


def digest(line):
    return hashlib.sha1(line.encode(errors="surrogateescape")).hexdigest()[:12]


def handled(path, upto):
    """{ino, lines}: the inode of `path` and the digests of its lines before byte `upto`."""
    with open(path, "rb") as f:
        return {"ino": os.fstat(f.fileno()).st_ino, "lines": {digest(x) for x in f.read(upto).decode(errors="replace").splitlines()}}


def fresh(folder):
    """(offsets, seen) of a watcher starting anew: every watched file read to its end."""
    offsets = {path: os.path.getsize(path) for path in watched(folder) if os.path.exists(path)}
    return offsets, {path: handled(path, at) for path, at in offsets.items() if path.endswith(".progress")}


def built_here(root, path):
    """Whether a progress file's story is of a milestone the run has (any one holding its id), with no owner or this
    person."""
    p = load_podium(root)
    mid = os.path.basename(os.path.dirname(path))
    try:
        found = [find_milestone(p.data, mid)] if p else []
    except Ambiguous as e:
        found = [m for _, m in e.matches]
    except NotFound:
        found = []
    return any(not m.get("owner") or m.get("owner") == p.me for m in found)


def news(path, offsets, seen, mine):
    """The lines to print for what `path` gained since the watcher read it; `offsets` and, for a progress file,
    `seen` move to its end. A progress file rewritten behind the watcher is read whole, and of the lines it never
    handled prints those of a story `mine(path)` says is built here; so does one that appeared since the watcher
    started, which a save's merge may have brought."""
    known = seen.get(path) if path.endswith(".progress") else None
    st = os.stat(path)
    rewritten = known is not None and (st.st_ino != known["ino"] or st.st_size < offsets.get(path, 0))
    with open(path) as f:
        f.seek(0 if rewritten else offsets.get(path, 0))
        chunk = f.read()
        offsets[path] = f.tell()
    if not path.endswith(".progress"):
        return printed(path, chunk)
    lines = chunk.splitlines()
    done = known["lines"] if known else set()
    unread = [x for x in lines if digest(x) not in done] if rewritten else lines
    seen[path] = {"ino": st.st_ino, "lines": done | {digest(x) for x in lines}}
    found = printed(path, "\n".join(unread))
    return found if not found or known is not None and not rewritten or mine(path) else []


def printed(path, chunk):
    """The lines to print for a chunk of `path`: its requests, or its COMMITTED and FAILED progress lines."""
    found = []
    for line in chunk.splitlines():
        if not line.strip():
            continue
        if path.endswith("requests.jsonl"):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            found.append(f"REQUEST {r.get('action')} {r.get('story') or ''}".rstrip() + request_tail(r))
        elif line.split()[1:2] in (["COMMITTED"], ["FAILED"]):
            found.append(f"PROGRESS {os.path.basename(path)[:-len('.progress')]} {line}")
    return found


def reviewed(p, before, after):
    """REVIEWED lines for the `reviewed` events in `after` that `before` lacks, made by someone else on a PR of a
    milestone this person owns."""
    seen, out = set(before), []
    for raw in after:
        if raw in seen or not raw.strip():
            continue
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("type") == "reviewed" and e.get("owner") == p.me and e.get("by") != p.me:
            out.append(f"REVIEWED {e.get('milestone')} {e.get('repo') or ''}#{e.get('number')} by={e.get('by')}")
    return out


def pull(p, offsets, seen):
    """The lines to print after a pull: the progress logged here that the watcher had not read when the pull rewrote
    its file, then SYNCED <sha> <summary> when the pull brought someone else's saves. A rewritten file's offset moves
    past the lines the pull brought, the other machine's stories."""
    events = os.path.join(p.dir, "events.jsonl")
    before = lines_of(events)
    out, found = sync.pull(p, from_watcher=True), []
    for path in watched(p.dir)[1:]:
        here, written = p.rewritten.get(os.path.relpath(path, p.root).replace(os.sep, "/"), (None, None))
        if written is not None:
            found += printed(path, (here or b"")[offsets.get(path, 0):].decode(errors="replace"))
            offsets[path] = len(written)
            seen[path] = {"ino": os.stat(path).st_ino,
                          "lines": {digest(x) for x in written.decode(errors="replace").splitlines()}}
    for path in [x for x in offsets if not os.path.exists(x)]:
        del offsets[path]
        seen.pop(path, None)
    if out.startswith("PULLED "):
        sha = out.split()[1]
        after = lines_of(events)
        found.append(f"SYNCED {sha} {summary(before, after) or subject(p, sha)}".rstrip())
        found += reviewed(p, before, after)
    return found


def unsynced(p, warned):
    """UNSYNCED lines for the documents of this person's milestones that no save can carry, each path not yet in
    `warned`, which gains it."""
    out = []
    for mid, path, why in sync.unsynced(p):
        if path not in warned:
            warned.add(path)
            out.append(f"UNSYNCED {mid} {path} {why}")
    return out


def duplicated(p, warned):
    """DUPLICATE lines for the milestone ids two milestones hold, each not yet in `warned`, which gains it and drops
    the ones gone, so a duplicate prints once while it lasts and again when it comes back."""
    now = duplicate_lines(p.data)
    warned -= {line for line in warned if line.startswith("DUPLICATE ") and line not in now}
    out = [line for line in now if line not in warned]
    warned |= set(out)
    return out


def sync_turn(p, offsets, seen, warned):
    """The lines to print for a turn of a synced run: the pull's, then UNSYNCED ones. Then it saves, silently, when a
    document the run references changed since the last save here, unless another podium command took the lock, and
    adds the DUPLICATE lines of the state it left."""
    found = pull(p, offsets, seen) + unsynced(p, warned)
    if not busy(p) and sync.unsaved_documents(p):
        sync.save(p, "documents changed")
    return found + duplicated(p, warned)


def published_at(text):
    """The UTC time of a report's `publishedAt` (a date or an ISO time), None when it reads as neither."""
    try:
        at = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def report_in_season(p, now):
    """Whether the newest of the quest's published reports has a url and was published under REPORT_CHECK_DAYS before
    `now` (epoch seconds)."""
    reports = [r for r in report_of(p, "reports", list) if isinstance(r, dict)]
    newest = max(reports, key=lambda r: str(r.get("publishedAt") or ""), default=None)
    at = published_at(newest.get("publishedAt")) if newest and isinstance(newest.get("url"), str) and newest["url"] else None
    return at is not None and datetime.fromtimestamp(now, timezone.utc) - at < timedelta(days=REPORT_CHECK_DAYS)


def comments_turn(p, last_ask, now):
    """(lines, last_ask): REQUEST report-comments once REPORT_CHECK_EVERY seconds have passed since `last_ask` while the
    newest report is in season, and `last_ask` moved to `now` whenever the interval passed."""
    if now - last_ask < REPORT_CHECK_EVERY:
        return [], last_ask
    return (["REQUEST report-comments"] if p and report_in_season(p, now) else []), now


def main(argv=None):
    ap = argparse.ArgumentParser(prog="podium watch")
    ap.add_argument("--dir")
    ap.add_argument("--paseo")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args(argv)
    root = run_dir(args.dir)

    def human():
        return availability()["mode"]

    beat = os.path.join(podium_dir(root), "watcher.json")
    try:
        with open(beat) as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = {}
    if time.time() - last.get("at", 0) < 600 and "offsets" in last:
        offsets, mode = dict(last["offsets"]), last.get("mode") or human()
        waiting, idle = set(last.get("waiting", [])), set(last.get("idle", []))
        since, warned = dict(last.get("since") or {}), set(last.get("warned") or [])
        seen = {path: {"ino": v["ino"], "lines": set(v["lines"])} for path, v in (last.get("seen") or {}).items()}
        for path in watched(podium_dir(root)):
            if path.endswith(".progress") and path in offsets and path not in seen and os.path.exists(path):
                seen[path] = handled(path, offsets[path])
            offsets.setdefault(path, 0)
    else:
        offsets, seen = fresh(podium_dir(root))
        mode, waiting, idle, warned = human(), set(), set(), set()
        since = dict(offsets)

    def needed(now_mode):
        return now_mode == "available" or any(s.get("status") == "working" for m in load_run(root)[0] for s in m.get("stories", []))

    def save():
        os.makedirs(os.path.dirname(beat), exist_ok=True)
        write_atomic(beat, json.dumps({"pid": os.getpid(), "at": time.time(), "offsets": offsets, "mode": mode,
                                       "since": {path: since.get(path, 0) for path in offsets},
                                       "seen": {path: {"ino": v["ino"], "lines": sorted(v["lines"])} for path, v in seen.items()},
                                       "waiting": sorted(waiting), "idle": sorted(idle), "warned": sorted(warned)}))

    first = None
    def emit(line):
        nonlocal first
        first = first or time.time()
        print(line, flush=True)

    last_paseo = last_human = last_need = last_beat = last_sync = 0.0
    last_ask = time.time()
    while True:
        if args.once and first and time.time() - first > 2:
            save()
            return
        if time.time() - last_beat > 5:
            last_beat = time.time()
            save()
        if time.time() - last_need > 60:
            last_need = time.time()
            now_mode = human()
            if not needed(now_mode):
                save()
                emit(f"LAPSE {now_mode}, nothing building")
                return

        for path in watched(podium_dir(root)):
            if os.path.exists(path):
                for line in news(path, offsets, seen, lambda x: built_here(root, x)):
                    if line == "REQUEST report-comments":
                        last_ask = time.time()
                    emit(line)

        if time.time() - last_ask >= REPORT_CHECK_EVERY:
            lines, last_ask = comments_turn(load_podium(root), last_ask, time.time())
            for line in lines:
                emit(line)

        if time.time() - last_sync > SYNC_EVERY:
            last_sync = time.time()
            p = load_podium(root)
            if p and sync.enabled(p):
                lines = [] if busy(p) else sync_turn(p, offsets, seen, warned)
            else:
                lines = duplicated(p, warned) if p else []
            for line in lines:
                emit(line)

        if time.time() - last_human > 15:
            last_human = time.time()
            now_mode = human()
            if now_mode != mode:
                emit(f"HUMAN {now_mode}")
            mode = now_mode

        if args.paseo and time.time() - last_paseo > 10:
            last_paseo = time.time()
            stories = [s for m in load_run(root)[0] for s in m.get("stories", [])]  # every milestone: two can build at once
            lines, waiting, idle = paseo.watch(args.paseo, stories, waiting, idle)
            for line in lines:
                emit(line)

        time.sleep(1)


if __name__ == "__main__":
    main()
