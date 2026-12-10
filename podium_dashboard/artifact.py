"""podium artifact build [--out <path>] [--budget <MiB>] | record <url> [--out <path>] | stale | presses <file>

The Podium page with the run's files inlined in place of `BAKED_SOURCE`, to publish as one Claude artifact, and the
record of its last publish in `project.artifact`.

    build    PUBLISH <path> Podium · <title> <new|changed> <bytes> left-out=<n>
             CURRENT <url>                  nothing changed since the last publish; no file
             OLDER <url> <publishedFrom>    this install is behind the one that last published; no file
             TOOBIG <bytes> <budget>        over the budget with every raster image left out; no file
    record   RECORDED <url>                 project.artifact = {url, by, at, publishedFrom, digest of the built page}
    stale    STALE-NEW (the first time) | STALE    sets project.artifact.staleSince
    presses  APPLIED|REFUSED|SKIP <id> ... and MARK <id> <doc> per press record, then DRAINED applied=<n> refused=<n>
             skipped=<n>; sets project.artifact.drainedAt. REFUSED file: <why> alone for a file it can't read.
"""
import base64
import glob
import hashlib
import html
import json
import mimetypes
import os
import posixpath
import re
import sys

from podium_dashboard import commands, presses, sync, version
from podium_dashboard.files import NOW, write_atomic
from podium_dashboard.sync import dicts

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "podium.html")
SEASON = os.path.join(os.path.dirname(PAGE), "season")
BAKED = "const BAKED_SOURCE = null;"
PAGE_TITLE = "<title>Podium</title>"
SERVER_ONLY = '<script src="/podium-season/season.js" defer></script>\n'
MIB = 1024 * 1024
BUDGET = 12 * MIB
FINISHED = {"done", "dropped", "moved"}
LIVE = {"working", "approval"}
NEVER_BUNDLED = {"handoffs.json"}
PLANS = "plan-*.html"
RASTER = {"image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "image/tiff", "image/avif"}
CONVENTION = [re.compile(r"-(m\w+?)\.[^./]+$", re.I), re.compile(r"(?:^|/)(?:spec|mock)/(m\w+)/", re.I)]
UNSAFE = str.maketrans({c: f"\\u{ord(c):04x}" for c in "<>&\u2028\u2029"})


class TooBig(Exception):
    def __init__(self, size):
        super().__init__(size)
        self.size = size


def drawn_paths(x):
    """The paths of an epic's or milestone's mock and domain stories."""
    mock, drawn = (x.get(k) if isinstance(x.get(k), dict) else {} for k in ("mock", "domainStories"))
    return [mock.get("path"), drawn.get("questions"), *(d.get(k) for d in dicts(drawn.get("stories")) for k in ("path", "spec"))]


def progress_path(p, mid, sid):
    return posixpath.join(posixpath.dirname(sync.podium_json(p)), "stories", str(mid), f"{sid}.progress")


def claims(p, data):
    """[(milestone id, run dir path)] of each file or folder a milestone owns by reference: what `sync.references`
    names, a milestone's mock and domain stories, its stories' progress files, and its epic's mock and domain stories,
    which every milestone of the epic owns."""
    found = [(mid, path, base) for mid, path, base, _ in sync.references(data) if mid]
    for e in dicts(data.get("epics")):
        milestones = [m for m in dicts(e.get("milestones")) if isinstance(m.get("id"), str)]
        found += [(m["id"], path, "run") for m in milestones for path in drawn_paths(e)]
        for m in milestones:
            found += [(m["id"], path, "run") for path in drawn_paths(m)]
            found += [(m["id"], progress_path(p, m["id"], s.get("id")), "run") for s in dicts(m.get("stories"))]
    found = [(mid, path, base) for mid, path, base in found if isinstance(path, str) and path.strip() and "://" not in path]
    top = sync.toplevel(p) if any(base == "repo" for _, _, base in found) else None
    return [(mid, rel) for mid, path, base in found for rel in sync.named(p, path, base, top)]


def owners(claimed, ids, rel):
    """The milestones owning the run dir's `rel`: those claiming it or a folder above it, and those its name points to
    by convention (`-m<id>` before the extension, a `spec/m<id>/` or `mock/m<id>/` folder); empty for a run-wide file."""
    by_reference = {mid for mid, path in claimed if rel == path or rel.startswith(path + "/")}
    by_name = {ids[m.group(1).lower()] for pattern in CONVENTION for m in [pattern.search(rel)] if m and m.group(1).lower() in ids}
    return by_reference | by_name


def run_files(p, rels):
    return {rel for rel in rels if sync.restorable(p, rel) and sync.inside_run(p, rel) and os.path.isfile(os.path.join(p.root, *rel.split("/")))}


def candidates(p, data):
    docs = sync.documents(p, data, everyone=True) | {rel for _, rel in claims(p, data)}
    plans = {os.path.relpath(path, p.root).replace(os.sep, "/") for path in glob.glob(os.path.join(glob.escape(p.root), PLANS))}
    state = {posixpath.join(posixpath.dirname(sync.podium_json(p)), "events.jsonl"), *live_progress(p, data)}
    return sorted(set(sync.synced_files(p, docs)) | run_files(p, plans | state))


def live_progress(p, data):
    return {progress_path(p, m.get("id"), s.get("id")) for e in dicts(data.get("epics")) for m in dicts(e.get("milestones"))
            for s in dicts(m.get("stories")) if s.get("status") in LIVE}


def entry(path):
    with open(path, "rb") as f:
        raw = f.read()
    kind = mimetypes.guess_type(path)[0]
    try:
        return {"text": raw.decode("utf-8"), **({"type": kind} if kind else {})}
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(raw).decode("ascii"), "type": kind or "application/octet-stream"}


def selected(p, data, skip=()):
    """({rel: entry} of the files the bundle carries, [{path, reason: finished}] of those left out): the state, the
    progress files of live stories, run-wide files and those of an unfinished milestone."""
    status = {m.get("id"): m.get("status") for e in dicts(data.get("epics")) for m in dicts(e.get("milestones"))}
    ids = {mid.lower(): mid for mid in status if isinstance(mid, str)}
    claimed = claims(p, data)
    live = live_progress(p, data)
    files, left_out = {}, []
    for rel in candidates(p, data):
        if posixpath.basename(rel) in NEVER_BUNDLED or rel in skip:
            continue
        owned = owners(claimed, ids, rel)
        if owned and all(status.get(mid) in FINISHED for mid in owned):
            left_out.append({"path": rel, "reason": "finished"})
        elif not rel.endswith(".progress") or rel in live:
            files[rel] = entry(os.path.join(p.root, *rel.split("/")))
    state = sync.podium_json(p)
    files[state] = {"text": (sync.on_disk(p, state) or b"{}").decode("utf-8"), "type": "application/json"}
    return files, left_out


def inlined(config):
    return json.dumps(config, ensure_ascii=False).translate(UNSAFE)


def page(template, config):
    return template.replace(BAKED, f"const BAKED_SOURCE = {inlined(config)};", 1).encode("utf-8")


def weight(path, value):
    return len(inlined({path: value}).encode("utf-8")) - len(inlined({"path": path, "reason": "size"}).encode("utf-8"))


def fitted(template, config, budget, mtime):
    """The built page within `budget` bytes, the raster images among its files left out for size, oldest first."""
    images = sorted((rel for rel, e in config["files"].items() if e.get("type") in RASTER), key=mtime)
    while True:
        built = page(template, config)
        over = len(built) - budget
        if over <= 0:
            return built
        if not images:
            raise TooBig(len(built))
        while over > 0 and images:
            rel = images.pop(0)
            over -= weight(rel, config["files"].pop(rel))
            config["leftOut"].append({"path": rel, "reason": "size"})


def digest(template, config):
    """sha256 of the page with what a publish itself changes taken out: the snapshot's time and author,
    `project.artifact`, `updatedAt` and `artifact` events."""
    files = dict(config["files"])
    for rel, e in list(files.items()):
        if rel.endswith("podium.json"):
            data = sync.podium_data(e["text"])
            data.pop("updatedAt", None)
            (data.get("project") or {}).pop("artifact", None)
            files[rel] = {**e, "text": json.dumps(data, sort_keys=True)}
        elif rel.endswith("events.jsonl"):
            kept = "".join(line + "\n" for line in e["text"].splitlines() if not is_artifact_event(line))
            if kept:
                files[rel] = {**e, "text": kept}
            else:
                del files[rel]
    return hashlib.sha256(page(template, {"files": files, "leftOut": config["leftOut"]})).hexdigest()


def is_artifact_event(line):
    try:
        return json.loads(line).get("type") == "artifact"
    except (ValueError, AttributeError):
        return False


def template_page(title):
    with open(PAGE, encoding="utf-8") as f:
        text = f.read()
    if text.count(BAKED) != 1:
        sys.exit(f"podium artifact: {PAGE} has no single `{BAKED}` to replace")
    return text.replace(SERVER_ONLY, season_inline()).replace(PAGE_TITLE, f"<title>Podium · {html.escape(title)}</title>", 1)


def project_title(p):
    return (p.data.get("project") or {}).get("title") or os.path.basename(p.root)


def season_inline():
    """The seasonal layer as inline scripts: the hosted page can't fetch `/podium-season/`, so its scripts and
    animations travel in the page, and season.js runs once the page has parsed, as its `defer` did."""
    def read(name):
        with open(os.path.join(SEASON, name), encoding="utf-8") as f:
            return f.read().replace("</script", "<\\/script").replace("</SCRIPT", "<\\/SCRIPT")
    animations = ", ".join(f"{json.dumps(name)}: {read(name)}" for name in sorted(os.listdir(SEASON)) if name.endswith(".json"))
    scripts = [read("lottie_light.min.js"), read("snowpack.js"), f"window.podiumSeasonAssets = {{{animations}}};",
               f'addEventListener("DOMContentLoaded", () => {{\n{read("season.js")}\n}});']
    return "".join(f"<script>\n{s}\n</script>\n" for s in scripts)


def bundle(p, budget=BUDGET, skip=()):
    """(built page, config, digest) of the run as one snapshot within `budget` bytes; raises TooBig."""
    data = p.read()
    template = template_page(project_title(p))
    files, left_out = selected(p, data, skip)
    config = {"kind": "snapshot", "at": NOW(), "by": p.me, "files": files, "leftOut": left_out}
    built = fitted(template, config, budget, lambda rel: os.path.getmtime(os.path.join(p.root, *rel.split("/"))))
    return built, config, digest(template, config)


def published(p):
    found = (p.data.get("project") or {}).get("artifact")
    return found if isinstance(found, dict) else {}


def output(p, opts):
    return os.path.abspath(opts.get("--out") or os.path.join(p.dir, "artifact.html"))


def digest_file(out):
    return out + ".digest"


def run_rel(p, path):
    rel = os.path.relpath(path, p.root).replace(os.sep, "/")
    return None if rel.startswith("../") else rel


def options(args, allowed, usage):
    opts = dict(zip(args[::2], args[1::2]))
    if len(args) % 2 or set(opts) - allowed:
        sys.exit(usage)
    return opts


def mebibytes(value, usage):
    try:
        budget = float(value)
    except ValueError:
        sys.exit(usage)
    if not budget > 0:
        sys.exit(usage)
    return int(budget * MIB)


def behind_publisher(last):
    mine, url = version.running()
    if not (mine and last.get("publishedFrom")):
        return False
    return (version.behind(url, mine, last["publishedFrom"]) or 0) > 0


def build(p, args):
    usage = "artifact build [--out <path>] [--budget <MiB>]"
    opts = options(args, {"--out", "--budget"}, usage)
    out = output(p, opts)
    budget = mebibytes(opts.get("--budget", BUDGET / MIB), usage)
    if not os.path.isdir(os.path.dirname(out)):
        sys.exit(f"podium artifact: no folder {os.path.dirname(out)}")
    last = published(p)
    if behind_publisher(last):
        return f"OLDER {last.get('url')} {last['publishedFrom']}"
    try:
        built, config, sha = bundle(p, budget, {rel for rel in (run_rel(p, out), run_rel(p, digest_file(out))) if rel})
    except TooBig as e:
        return f"TOOBIG {e.size} {budget}"
    if last.get("digest") == sha:
        return f"CURRENT {last.get('url')}"
    write_atomic(out, built)
    write_atomic(digest_file(out), sha)
    return f"PUBLISH {out} Podium · {project_title(p)} {'changed' if last.get('url') else 'new'} {len(built)} left-out={len(config['leftOut'])}"


def record(p, args):
    usage = "artifact record <url> [--out <path>]"
    if not args:
        sys.exit(usage)
    out = output(p, options(args[1:], {"--out"}, usage))
    try:
        with open(digest_file(out), encoding="utf-8") as f:
            sha = f.read().strip()
    except FileNotFoundError:
        sys.exit(f"podium artifact: {out} was never built; run `podium artifact build` first")
    project = p.data.setdefault("project", {})
    project["artifact"] = {"url": args[0], "by": p.me, "at": NOW(), "publishedFrom": version.running()[0], "digest": sha}
    p.save()
    p.event("artifact", url=args[0])
    return f"RECORDED {args[0]}"


def stale(p, args):
    if args:
        sys.exit("artifact stale")
    project = p.data.setdefault("project", {})
    if not isinstance(project.get("artifact"), dict):
        project["artifact"] = {}
    last = project["artifact"]
    if last.get("staleSince"):
        return "STALE"
    last["staleSince"] = NOW()
    p.save()
    return "STALE-NEW"


def drain(p, args):
    if len(args) != 1:
        sys.exit("artifact presses <file>")
    try:
        found = presses.read(args[0])
    except OSError as e:
        sys.exit(f"podium artifact: {e.strerror}: {args[0]}")
    except presses.Unreadable as e:
        return f"REFUSED file: {e}"
    lines = presses.apply(p, found, presses.taken_ids(p))
    last = p.data.setdefault("project", {})
    if not isinstance(last.get("artifact"), dict):
        last["artifact"] = {}
    last["artifact"]["drainedAt"] = NOW()
    commands.saved(p, f"presses drained by {p.me}")
    return "\n".join(lines)


VERBS = {"build": build, "record": record, "stale": stale, "presses": drain}


def cmd_artifact(p, args):
    verb = VERBS.get(args[0]) if args else None
    if not verb:
        sys.exit(__doc__.split("\n\n")[0])
    print(verb(p, args[1:]))
