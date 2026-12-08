"""Opt-in git sync of the run state, podium.json's `sync` block: {enabled, remote, ref, include, exclude}.

The state is committed onto `ref` (default refs/heads/podium-run/<run slug>) through a throwaway index, never touching a working
tree, index or HEAD, and pushed to `remote`: a remote name of the run's own repo (default origin), or a URL, whose
commits live in a private bare cache per run under ~/.podium/sync, so a run outside any repo syncs too. `include`
globs (relative to the run dir) pick the files, and `exclude` ones drop some: each list the run's own, else this
machine's default (sync.json beside human.json), else the state files plus the planning docs (Markdown files anywhere in
the run dir, spec/, mock/, domain-stories/) and no exclude; this machine's own files never go: the request queue and its cursor,
the watcher's heartbeat, the server log; nor does Python code or a native module. A document podium.json references (an
artifact, a brief, a spec, a ledger, the quest doc) inside the run dir syncs even when no include covers it, unless
excluded. The whole `sync` block, `include` and `exclude` too,
is this machine's and stays out of the synced podium.json: a remote's save never widens what lands here. The
orchestrator's `extension` is this machine's too: the run carries the value its first save seeded, and only a first
pull or merge here sets it, on a machine that has none.
Two machines that both moved merge per file against their common save: podium.json as concurrent commands do
(rebase), except that a milestone both gave an owner keeps the remote's, the claim that reached it first;
events.jsonl and *.progress as the union of their lines in time order (a progress file of a milestone this person
owns stays as it is here), any other text through `git merge-file`; a conflict keeps this machine's file, writes the other beside
it as `<file>.remote`, or the first free `<file>.<n>.remote` (n = 2, 3, ...) while an earlier conflict's copy is
unresolved, and adds to this person's needsYou; so does a file the run dir holds that the remote's save
brings with other content. The common save survives a lost cache through synced.json in the run dir; without one, a
file both sides hold is the remote's, with this machine's beside it as `<file>.remote` and in needsYou, an append-only
one their union. A merge that would drop a milestone this machine never deleted fails and changes nothing. A pull or
merge writes only files this machine's include and exclude lists carry, or a document either side's podium.json references, and
deletes only a file that common save had, unchanged here, that those lists still carry; a save carries the files
those lists leave out as the last save had them, so a machine that shares fewer files never drops another's.
"""
import fnmatch
import glob
import hashlib
import json
import os
import posixpath
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

from podium_dashboard import cutover, extension, human, legacy, logsync, renumber
from podium_dashboard.files import (MACHINE_FILES, MACHINE_SYNC_KEYS, SHARED_FILES, dump, git_argv, records,
                                    write_atomic)
from podium_dashboard.merge import DuplicateIds, rebase
from podium_dashboard.oplog import GENESIS
from podium_dashboard.state import (find_milestone, homed_milestones, next_id, person_of, prefix_of, tell, valid_id,
                                    watcher_running)

ALWAYS_MAJOR = {"finding", "finding-resolved", "reviewed"}
MAJOR = {"status", "grilled", "failed", "landed", "settled", "owner", "moved", "decision", "decision-closed", "added", "removed",
         "renumbered", *ALWAYS_MAJOR}
MAJOR_PHASES = {"spec", "architecture", "build"}
REMOTE = "origin"
LOCAL = [*MACHINE_FILES, "*.tmp", "*.remote", "*.py", "*.pyc", "*.pth", "*.so", "*.dylib", "*.pyd", "repos/**", "worktrees/**", "**/*.logs/**", "*.logs/**",
         "**/__pycache__/**", "__pycache__/**",
         "log/*.jsonl", "podium/log/*.jsonl", "log/*.before-log-sync", "podium/log/*.before-log-sync"]
IGNORABLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
APPEND_ONLY = ["events.jsonl", "*.progress"]
PLANNING_DOCS = ["*.md", "**/*.md", "spec/**", "mock/**", "domain-stories/**"]
DOCUMENT_KEYS = ("brief", "spec", "archive")
LISTS = ("include", "exclude")
CACHE = "~/.podium/sync"
USAGE = ("sync on [--remote <name or URL>] [--ref <ref>] | off | save [<message>] | pull | cutover | status"
         " | defaults [include=<JSON list>] [exclude=<JSON list>]")


class SyncError(Exception):
    pass


class Git:
    def __init__(self, base, remote, ref):
        self.base, self.remote, self.ref = base, remote, ref

    def run(self, *args, input=None, env=None, text=True):
        return subprocess.run([*self.base, *args], input=input, env=env, capture_output=True, text=text)

    def out(self, *args, **kwargs):
        r = self.run(*args, **kwargs)
        if r.returncode:
            err = r.stderr if isinstance(r.stderr, str) else r.stderr.decode(errors="replace")
            raise SyncError((err.strip().splitlines() or [f"git {args[0]} failed"])[0])
        return r.stdout

    def rev(self, name):
        return self.run("rev-parse", "--verify", "-q", name).stdout.strip() or None

    def tree_of(self, commit):
        return commit and self.rev(commit + "^{tree}")

    def ancestor(self, a, b):
        return self.run("merge-base", "--is-ancestor", a, b).returncode == 0

    def merge_base(self, a, b):
        return self.run("merge-base", a, b).stdout.strip() or None

    def commit(self, tree, parents, message):
        return self.out("commit-tree", tree, *[a for c in parents for a in ("-p", c)], "-m", message).strip()

    def update_ref(self, sha, old):
        """Move the ref to `sha` only while it is still at `old` (None: absent)."""
        self.out("update-ref", self.ref, sha, old or "")

    def blob(self, data):
        return self.out("hash-object", "-w", "--stdin", input=data, text=False).decode().strip()

    def cat(self, sha):
        return self.out("cat-file", "blob", sha, text=False)

    def files(self, p, commit):
        """{path: blob sha} of the commit's files that may land in the run dir."""
        found = {}
        for entry in self.out("ls-tree", "-r", "-z", "--full-tree", commit).split("\0"):
            meta, _, rel = entry.partition("\t")
            if meta.split()[:2] in (["100644", "blob"], ["100755", "blob"]) and restorable(p, rel, {}):
                found[rel] = meta.split()[2]
        return found

    def remote_tip(self):
        """(the remote's commit on the ref, fetched, or None; why the remote can't be reached, or None)."""
        r = self.run("ls-remote", self.remote, self.ref)
        if r.returncode:
            return None, (r.stderr.strip().splitlines() or [f"{self.remote} unreachable"])[0]
        tip = next((line.split()[0] for line in r.stdout.splitlines() if line.split()[1:] == [self.ref]), None)
        if tip and self.run("cat-file", "-e", tip + "^{commit}").returncode:
            f = self.run("fetch", "--quiet", "--no-write-fetch-head", self.remote, self.ref)
            if f.returncode:
                return None, (f.stderr.strip().splitlines() or ["fetch failed"])[0]
        return tip, None

    def push(self, sha):
        return self.run("push", "--quiet", self.remote, f"{sha}:{self.ref}").returncode == 0


def settings(p):
    s = p.data.get("sync")
    return s if isinstance(s, dict) else {}


def enabled(p):
    return p.synced()


def default_ref(p):
    """refs/heads/podium-run/<the run dir's name, or its repo's for a hidden run dir like .deep-plan, in kebab case>."""
    name = os.path.basename(p.root)
    if name.startswith("."):
        name = os.path.basename(os.path.dirname(p.root))
    return "refs/heads/podium-run/" + (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "run")


def is_url(remote):
    return "://" in remote or remote.startswith(("/", "~", ".")) or bool(re.match(r"[^/:]+@[^/:]+:", remote))


def bare_cache(cache, url, ref):
    """(Git on the private bare repository `cache`, made when missing, for `url` and `ref`, None), or (None, why)."""
    if not os.path.isdir(cache):
        r = subprocess.run(git_argv("init", "--bare", "-q", cache), capture_output=True, text=True)
        if r.returncode:
            return None, (r.stderr.strip().splitlines() or ["git init failed"])[0]
    return Git(git_argv("--git-dir", cache), url, ref), None


def open_git(p, remote=None, ref=None):
    """(Git, None) where the run's sync plumbing runs, or (None, why it can't)."""
    s = settings(p)
    remote, ref = remote or s.get("remote") or REMOTE, ref or s.get("ref") or default_ref(p)
    if subprocess.run(git_argv("check-ref-format", ref), capture_output=True).returncode or not ref.startswith("refs/"):
        return None, f"not a full ref name: {ref}"
    if is_url(remote):
        url = os.path.expanduser(remote) if remote.startswith("~") else remote
        url = os.path.normpath(os.path.join(p.root, url)) if url.startswith(".") else url
        key = hashlib.sha1(f"{url}\n{ref}\n{os.path.realpath(p.root)}".encode()).hexdigest()[:16]
        return bare_cache(os.path.join(os.path.expanduser(CACHE), key), url, ref)
    top = subprocess.run(git_argv("-C", p.root, "rev-parse", "--show-toplevel"), capture_output=True, text=True)
    if top.returncode:
        return None, "not in a git repo"
    return Git(git_argv("-C", top.stdout.strip()), remote, ref), None


def podium_json(p):
    return os.path.relpath(p.path, p.root).replace(os.sep, "/")


def defaults_path():
    return os.path.join(os.path.dirname(human.HUMAN_FILE), "sync.json")


def machine_defaults():
    """This machine's default include and exclude lists, sync.json beside human.json; a key only when set."""
    try:
        with open(defaults_path()) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    data = data if isinstance(data, dict) else {}
    return {key: [str(g) for g in data[key]] for key in LISTS if isinstance(data.get(key), list)}


def in_podium_dir(p, globs):
    """`globs` relative to the podium dir as globs relative to the run dir."""
    prefix = os.path.relpath(p.dir, p.root).replace(os.sep, "/")
    return [g if prefix == "." else f"{prefix}/{g}" for g in globs]


def built_in(p, key):
    if key == "exclude":
        return []
    return in_podium_dir(p, SHARED_FILES) + PLANNING_DOCS


def log_file(p, rel):
    """Whether the run dir's `rel` is one of the files a log-synced run carries whatever its lists say."""
    return p.log_synced() and any(glob_pattern(g).fullmatch(rel) for g in in_podium_dir(p, logsync.LOG_FILES))


def resolved(p):
    """{include|exclude: (globs, run|default|built-in)}: each the run's own list, else this machine's default, else
    the built-in one."""
    own, default, out = settings(p), machine_defaults(), {}
    for key in LISTS:
        if isinstance(own.get(key), list):
            out[key] = ([str(g) for g in own[key]], "run")
        elif key in default:
            out[key] = (default[key], "default")
        else:
            out[key] = (built_in(p, key), "built-in")
    return out


def includes(p, block=None):
    logs = in_podium_dir(p, logsync.LOG_FILES) if p.log_synced() else []
    if block is None:
        return lists(p)["include"] + logs
    found = block.get("include")
    return ([str(g) for g in found] if isinstance(found, list) else built_in(p, "include")) + logs


def glob_pattern(pattern):
    parts = re.split(r"(\*\*|\*|\?)", pattern)
    return re.compile("".join({"**": ".*", "*": "[^/]*", "?": "[^/]"}.get(x, re.escape(x)) for x in parts))


def folded(name):
    """`name` as a case-insensitive or Unicode-folding file system compares it."""
    return IGNORABLE.sub("", name).casefold()


def local_only(p, rel, block=None):
    """Whether the run dir's `rel` is this machine's alone: LOCAL or the block's exclude, in any case. A pattern with a
    `/` matches the path from the run dir, one without it the file name."""
    if log_file(p, rel):
        return False
    patterns = LOCAL + (lists(p)["exclude"] if block is None else [str(g) for g in block.get("exclude") or []])
    rel = folded(rel)
    return any(glob_pattern(folded(pattern)).fullmatch(rel) if "/" in pattern
               else fnmatch.fnmatchcase(posixpath.basename(rel), folded(pattern)) for pattern in patterns)


def git_dir_name(part):
    """Whether a path component names a .git folder on a case-insensitive or Unicode-folding file system."""
    return folded(part).rstrip(". ") == ".git"


def restorable(p, rel, block=None):
    parts = rel.split("/")
    return (bool(rel) and not rel.startswith("/") and not {"", ".", ".."} & set(parts)
            and not any(git_dir_name(x) for x in parts) and not local_only(p, rel, block))


def inside_run(p, rel):
    """Whether the run dir's `rel` lands inside the run dir without passing through a symlink."""
    path = p.root
    for part in rel.split("/"):
        path = os.path.join(path, part)
        if os.path.islink(path):
            return False
    return os.path.realpath(path).startswith(os.path.realpath(p.root) + os.sep)


def covered(p, rel, block=None):
    """Whether the `sync` block's include and exclude lists, by default the run's resolved ones, carry the run dir's
    `rel`."""
    return any(glob_pattern(g).fullmatch(rel) for g in includes(p, block)) and restorable(p, rel, block)


def lists(p):
    return {key: globs for key, (globs, _) in resolved(p).items()}


def dicts(value):
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def mock_path(item):
    mock = item.get("mock")
    return mock.get("path") if isinstance(mock, dict) else None


def references(data):
    """[(milestone id or None, path, base, key)] of each document podium.json's `data` points to, as the Podium opens
    it: the quest's doc, an epic's spec, mock and artifacts, a milestone's mock and its or a story's brief, spec, archive and artifact paths. A mock path with a `..` segment is left out.
    `base` is `repo` for a milestone's spec, which the Podium reads from the run dir's git toplevel, else `run`."""
    data, found = data if isinstance(data, dict) else {}, []
    project = data.get("project")
    quest = project.get("quest") if isinstance(project, dict) else None
    if isinstance(quest, dict):
        found.append((None, quest.get("doc"), "run", "doc"))
    for e in dicts(data.get("epics")):
        found += [(None, e.get("spec"), "run", "spec"), (None, mock_path(e), "run", "mock"),
                  *((None, a.get("path"), "run", "artifacts") for a in dicts(e.get("artifacts")))]
        for m in dicts(e.get("milestones")):
            found.append((m.get("id"), mock_path(m), "run", "mock"))
            for x in [m, *dicts(m.get("stories"))]:
                found += [(m.get("id"), x.get(k), "repo" if k == "spec" and x is m else "run", k) for k in DOCUMENT_KEYS]
                found += [(m.get("id"), a.get("path"), "run", "artifacts") for a in dicts(x.get("artifacts"))]
    return [ref for ref in found if isinstance(ref[1], str) and ref[1].strip() and "://" not in ref[1]
            and not (ref[3] == "mock" and ".." in ref[1].replace("\\", "/").split("/"))]


def own_references(p, data):
    """The `references` a save here counts, so another person's podium.json never widens what this machine uploads:
    in a run with owners or a `people` block, those of the milestones this person owns, an epic's spec, mock and artifacts
    and the quest's doc; in any other run, all of them."""
    refs, owned = references(data), owners(data)
    if not (isinstance(data, dict) and isinstance(data.get("people"), dict) or any(owned.values())):
        return refs
    mine = {mid for mid, owner in owned.items() if mid and p.me and owner == p.me}
    return [ref for ref in refs if ref[0] is None or ref[0] in mine]


def toplevel(p):
    r = subprocess.run(git_argv("-C", p.root, "rev-parse", "--show-toplevel"), capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else p.root


def named(p, path, base, top=None):
    """The run dir paths a document reference may name, those the Podium tries: a `run` one as given and under
    podium/, a `repo` one from `top` (default the run dir's git toplevel), then as a `run` one, as `/repo/` falls back
    to the run dir; [] when it lands outside the run dir."""
    if path.startswith(("~", "/")):
        return inside(p, os.path.expanduser(path))
    if base == "repo":
        return inside(p, os.path.join(top or toplevel(p), path)) + named(p, path, "run")
    rel = posixpath.normpath(path)
    return [] if rel in (".", "..") or rel.startswith("../") else [rel, posixpath.join("podium", rel)]


def inside(p, full):
    """`full` as a run dir path, in a list; [] when it lands outside the run dir."""
    rel = os.path.relpath(os.path.realpath(full), os.path.realpath(p.root)).replace(os.sep, "/")
    return [] if rel in (".", "..") or rel.startswith("../") else [rel]


def podium_data(raw):
    try:
        data = json.loads(raw) if raw else {}
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def documents(p, *datas, everyone=False):
    """The run dir paths of the documents the podium.json `datas` (default this machine's) reference, a folder
    standing for the files under it: those inside the run dir, of `own_references` unless `everyone` (what a pull may
    write). `carried` still asks `restorable` of each file."""
    datas = datas or (podium_data(on_disk(p, podium_json(p))),)
    refs = [(ref[1], ref[2]) for data in datas for ref in (references(data) if everyone else own_references(p, data))]
    top = toplevel(p) if any(base == "repo" for _, base in refs) else None
    return {rel for path, base in refs for rel in named(p, path, base, top) if inside_run(p, rel)}


def carried(p, rel, docs):
    """Whether the sync carries the run dir's `rel`: its lists cover it, or it is one of the documents `docs` or a
    file under one, and `restorable` (an explicit exclude wins; Python code and native modules never)."""
    return covered(p, rel) or any(rel == d or rel.startswith(d + "/") for d in docs) and restorable(p, rel)


def document_files(p, docs):
    """The run dir's files `docs` name, each one or under a folder one, that the sync may carry."""
    found = set()
    for d in docs:
        path = os.path.join(p.root, *d.split("/"))
        if os.path.isdir(path) and not os.path.islink(path) and restorable(p, d):
            found |= {posixpath.join(d, os.path.relpath(os.path.join(at, n), path).replace(os.sep, "/"))
                      for at, _, names in os.walk(path) for n in names}
        elif os.path.isfile(path):
            found.add(d)
    return {rel for rel in found if os.path.isfile(os.path.join(p.root, rel)) and inside_run(p, rel) and restorable(p, rel)}


def unsynced(p):
    """[(milestone id, path, why)] of each document a milestone this person owns references that no save can carry:
    outside the run dir, a file that never syncs (Python code, a native module or this machine's own), or excluded."""
    out, top, data = [], None, podium_data(on_disk(p, podium_json(p)))
    mine = {mid for mid, owner in owners(data).items() if mid and p.me and owner == p.me}
    for mid, path, base, _ in references(data):
        if mid not in mine:
            continue
        top = top or (toplevel(p) if base == "repo" else None)
        rels = [rel for rel in named(p, path, base, top) if inside_run(p, rel)]
        here = next((rel for rel in rels if os.path.exists(os.path.join(p.root, *rel.split("/")))), None)
        if not rels:
            why = "outside the run dir"
        elif here is None:
            continue
        elif not restorable(p, here, {}):
            why = "never syncs (Python code, a native module or this machine's own file)"
        elif not restorable(p, here):
            why = "excluded by the sync lists"
        else:
            continue
        out.append((mid, path, why))
    return out


def unsaved_documents(p):
    """Whether a document the run references differs on disk from this machine's last save, or is missing from it;
    False before the first save here. Hashes only those files."""
    g, _ = open_git(p)
    local = g and g.rev(g.ref + "^{commit}")
    if not local:
        return False
    rels = sorted(document_files(p, documents(p)))
    if not rels:
        return False
    try:
        saved = g.files(p, local)
        blobs = g.out("hash-object", "--no-filters", "--stdin-paths",
                      input="".join(os.path.join(p.root, r) + "\n" for r in rels)).split()
    except SyncError:
        return False
    return any(saved.get(rel) != blob for rel, blob in zip(rels, blobs))


def synced_record(p):
    """synced.json: {include, exclude} the lists of this machine's last save or pull, {ref, sha} the commit it left
    the ref at; {} when absent."""
    try:
        with open(os.path.join(p.dir, "synced.json")) as f:
            found = json.load(f)
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def record(p, **fields):
    found = synced_record(p)
    if any(found.get(k) != v for k, v in fields.items()):
        os.makedirs(p.dir, exist_ok=True)
        write_atomic(os.path.join(p.dir, "synced.json"), json.dumps({**found, **fields}))


def remember(p, g):
    """Record in the run dir the commit this machine's ref is at, so a cache that loses it (the run dir moved or
    renamed, the cache deleted) still finds the common save."""
    sha = g.rev(g.ref + "^{commit}")
    if sha:
        record(p, ref=g.ref, sha=sha)


def seed_ref(p, g):
    """Put the ref, when this machine's git lacks it, back at the commit synced.json recorded, when git has it."""
    found = synced_record(p)
    sha = found.get("sha")
    if (g.rev(g.ref + "^{commit}") or found.get("ref") != g.ref or not isinstance(sha, str)
            or g.run("cat-file", "-e", sha + "^{commit}").returncode):
        return
    g.update_ref(sha, None)


def widen(p, g):
    """Write the files of this machine's last save or pull that its lists cover now but did not then, and that the
    run dir lacks, then record the lists in synced.json: a file the lists start to cover is the run's, not one
    deleted here."""
    found = synced_record(p)
    last = {key: found[key] for key in LISTS} if all(key in found for key in LISTS) else None
    now, seed = lists(p), g.rev(g.ref + "^{commit}")
    if now == last:
        return
    if last and seed:
        apply(p, {rel: g.cat(sha) for rel, sha in g.files(p, seed).items() if rel != podium_json(p) and covered(p, rel)
                  and not covered(p, rel, last) and on_disk(p, rel) is None}, set())
    record(p, **now)


def synced_files(p, docs=None):
    """The run dir's files the sync carries, relative to the run dir, sorted: those its lists cover and the documents
    `docs` (default those this machine's podium.json references) name."""
    found = document_files(p, documents(p) if docs is None else docs)
    for pattern in includes(p):
        for path in glob.glob(os.path.join(glob.escape(p.root), pattern), recursive=True):
            rel = os.path.relpath(path, p.root).replace(os.sep, "/")
            if os.path.isfile(path) and inside_run(p, rel) and restorable(p, rel):
                found.add(rel)
    return sorted(found)


def shared(raw, extension=None):
    """podium.json as it syncs: without this machine's own `sync` keys, with `extension`, when given, as the
    orchestrator's; None when nothing else is in it."""
    try:
        data = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(data, dict):
        return raw
    block = data.get("sync")
    kept = {k: v for k, v in block.items() if k not in MACHINE_SYNC_KEYS} if isinstance(block, dict) else {}
    if kept:
        data["sync"] = kept
    else:
        data.pop("sync", None)
    if not set(data) - {"updatedAt"}:
        return None
    if extension:
        block = data.get("orchestrator")
        data["orchestrator"] = {**(block if isinstance(block, dict) else {}), "extension": extension}
    return dump(data)


def with_machine_keys(p, content, joining=False):
    """A synced podium.json with this machine's own `sync` keys, and only those, and `orchestrator.extension` put
    back; None when the save has none. Only a machine `joining` (never saved or pulled here) without an extension
    takes the one the save carries: a later pull or merge never changes the code a machine runs."""
    here = p.read()
    block, orchestrator = here.get("sync"), here.get("orchestrator")
    machine = {k: v for k, v in block.items() if k in MACHINE_SYNC_KEYS} if isinstance(block, dict) else {}
    extension = orchestrator.get("extension") if isinstance(orchestrator, dict) else None
    try:
        data = json.loads(content) if content is not None else None
    except ValueError:
        return content
    if not isinstance(data, dict):
        return content
    common = data.get("sync")
    common = {k: v for k, v in common.items() if k not in MACHINE_SYNC_KEYS} if isinstance(common, dict) else {}
    incoming = data.get("orchestrator")
    refused = not (extension or joining) and isinstance(incoming, dict) and "extension" in incoming
    if not (machine or extension or refused or common != data.get("sync", {})):
        return content
    if machine or common:
        data["sync"] = {**common, **machine}
    else:
        data.pop("sync", None)
    if extension:
        data["orchestrator"] = {**(incoming if isinstance(incoming, dict) else {}), "extension": extension}
    elif refused:
        incoming.pop("extension")
    return dump(data)


def seeded_extension(p, g, commit):
    """The `orchestrator.extension` the podium.json of `commit` carries, None when it carries none."""
    sha = commit and g.rev(f"{commit}:{podium_json(p)}")
    try:
        data = json.loads(g.cat(sha)) if sha else None
    except ValueError:
        return None
    block = data.get("orchestrator") if isinstance(data, dict) else None
    found = block.get("extension") if isinstance(block, dict) else None
    return found if isinstance(found, str) and found else None


def own_extension(p):
    orchestrator = p.read().get("orchestrator")
    return orchestrator.get("extension") if isinstance(orchestrator, dict) else None


def state_tree(p, g, seed=None):
    """The tree of this machine's run state, built in a throwaway index; None when there is none. `seed` (default this
    machine's last save) gives the files this machine's lists leave out, as it has them, and the extension its
    podium.json carries: this machine's own only when that has none, so the first save seeds it, and no machine
    changes it after."""
    seed = seed or g.rev(g.ref + "^{commit}")
    seeded = g.files(p, seed) if seed else {}
    docs = documents(p, podium_data(on_disk(p, podium_json(p))), podium_data(podium_blob(p, g, seeded)))
    kept = {rel: sha for rel, sha in seeded.items() if rel != podium_json(p) and not carried(p, rel, docs)}
    rels, blobs, paths = list(kept), list(kept.values()), []
    for rel in synced_files(p, docs):
        if rel != podium_json(p):
            paths.append(rel)
            continue
        if p.log_synced():
            content = shared(logsync.projection(p.oplog.genesis(), p.oplog.everyone()),
                             seeded_extension(p, g, seed) or own_extension(p))
        else:
            with open(p.path, "rb") as f:
                content = shared(f.read(), seeded_extension(p, g, seed))
        if content is not None:
            rels.append(rel)
            blobs.append(g.blob(content))
    if paths:
        rels += paths
        blobs += g.out("hash-object", "-w", "--no-filters", "--stdin-paths",
                       input="".join(os.path.join(p.root, r) + "\n" for r in paths)).split()
    if not rels:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index")}
        g.out("update-index", "--index-info", env=env, input="".join(f"100644 {b}\t{r}\n" for b, r in zip(blobs, rels)))
        return g.out("write-tree", env=env).strip()


def podium_blob(p, g, files):
    """The podium.json of a commit's `files` ({path: blob sha}), None when it has none."""
    sha = files.get(podium_json(p))
    return g.cat(sha) if sha else None


def on_disk(p, rel):
    """The run dir's `rel` as it would sync, None when absent."""
    try:
        with open(os.path.join(p.root, *rel.split("/")), "rb") as f:
            raw = f.read()
    except OSError:
        return None
    return shared(raw) if rel == podium_json(p) else raw


def apply(p, files, gone, joining=False, sha=None):
    """Write each of `files` ({path relative to the run dir: content}) that differs, with this machine's own keys kept
    in podium.json and the lines an append-only file gained meanwhile kept in it, and delete the files in `gone`;
    never a progress file of this person's milestones. podium.json is written only when `files` has it, and its
    change is logged as `pulled` from `sha`, the remote save merged."""
    files, pj = dict(files), podium_json(p)
    if pj in files:
        files[pj] = with_machine_keys(p, files[pj], joining)
    with p.locked():
        kept = own_progress(p)
        files = {rel: content for rel, content in files.items() if not kept(rel)}
        for rel in sorted(set(gone) - set(files) - {pj}):
            if inside_run(p, rel) and not kept(rel):
                try:
                    os.remove(os.path.join(p.root, *rel.split("/")))
                except FileNotFoundError:
                    pass
        for rel, content in files.items():
            if not inside_run(p, rel):
                continue
            path = os.path.join(p.root, *rel.split("/"))
            try:
                with open(path, "rb") as f:
                    here = f.read()
            except OSError:
                here = None
            if here is not None and appended(rel):
                content = union(here, content, appended(rel))
            if here == content:
                continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write_atomic(path, content)
            p.rewritten[rel] = (here, content)
            if rel == pj and not p.log_synced():
                p.log(podium_data(here), podium_data(content), "pulled", **({"sha": sha} if sha else {}))


def instant(text):
    try:
        t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()


def event_time(line):
    try:
        return instant(json.loads(line).get("at"))
    except (ValueError, AttributeError):
        return None


def union(mine, theirs, when):
    """Both sides' lines once each, in time order; a line without a time keeps to the line before it."""
    lines, seen = [], set()
    for line in theirs.decode(errors="surrogateescape").splitlines() + mine.decode(errors="surrogateescape").splitlines():
        if line.strip() and line not in seen:
            seen.add(line)
            lines.append(line)
    keyed, last = [], float("-inf")
    for line in lines:
        t = when(line)
        last = last if t is None else t
        keyed.append((last, line))
    keyed.sort(key=lambda x: x[0])
    return "".join(line + "\n" for _, line in keyed).encode(errors="surrogateescape")


def appended(rel):
    """The line timer of an append-only file, None for any other."""
    name = posixpath.basename(rel)
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in APPEND_ONLY):
        return event_time if name.endswith(".jsonl") else lambda line: instant(line.split(" ", 1)[0])
    return None


def owners(data):
    """{milestone id: owner} of a podium.json's data."""
    epics = data.get("epics") if isinstance(data, dict) else None
    return {m.get("id"): m.get("owner") for e in epics or [] if isinstance(e, dict)
            for m in e.get("milestones") or [] if isinstance(m, dict)}


def own_progress(p):
    """Whether a run dir path is a progress file of a story of a milestone this person owns, as this machine's
    podium.json has it: the agent building it here is that file's only writer."""
    try:
        here = p.read()
    except ValueError:
        here = {}
    epics = here.get("epics") if isinstance(here, dict) and isinstance(here.get("epics"), list) else []
    milestones = [m for e in epics if isinstance(e, dict) and isinstance(e.get("milestones"), list) for m in e["milestones"]]
    prefix = posixpath.dirname(podium_json(p))
    folders = {folded(posixpath.join(prefix, "stories", m["id"])) for m in milestones
               if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"] and p.me and m.get("owner") == p.me}
    return lambda rel: folded(rel).endswith(".progress") and posixpath.dirname(folded(rel)) in folders


def first_claim(base, mine, theirs, out):
    """`out`, the rebase of `mine` onto `theirs`, with the remote's owner kept for each milestone both gave a new one."""
    b, m, t = owners(base), owners(mine), owners(theirs)
    for e in (out.get("epics") if isinstance(out, dict) else None) or []:
        for ms in (e.get("milestones") if isinstance(e, dict) else None) or []:
            mid = ms.get("id") if isinstance(ms, dict) else None
            if t.get(mid) and t[mid] != b.get(mid) and m.get(mid) != b.get(mid):
                ms["owner"] = t[mid]
    return out


def merge_file(p, rel, base, mine, theirs):
    """(merged content, whether it merged cleanly) of a file both sides changed."""
    if rel == podium_json(p):
        try:
            b, m, t = json.loads(base) if base else {}, json.loads(mine), json.loads(theirs)
            return dump(first_claim(b, m, t, rebase(b, m, t))), True
        except ValueError:
            pass
        except DuplicateIds as e:
            raise SyncError(f"{rel}: {e}")
    if appended(rel):
        return union(mine, theirs, appended(rel)), True
    with tempfile.TemporaryDirectory() as tmp:
        paths = [os.path.join(tmp, n) for n in ("mine", "base", "theirs")]
        for path, content in zip(paths, (mine, base or b"", theirs)):
            with open(path, "wb") as f:
                f.write(content)
        r = subprocess.run(git_argv("merge-file", "-p", *paths), capture_output=True)
    return (r.stdout, True) if r.returncode == 0 else (mine, False)


def flag(p, data, conflicts, unbased):
    """Add the conflicts ({file: the copy holding the other side}) and the files merged without a common save ({file:
    the copy holding this machine's}) to this person's needsYou in podium.json's `data`, after any reason already
    pending."""
    tell(data, p.me, "; ".join(x for x in (
        conflicts and f"sync conflict in {', '.join(f'{rel} (theirs in {copy})' for rel, copy in conflicts.items())}",
        unbased and "sync without a common save kept the remote's "
                    f"{', '.join(f'{rel} (yours in {copy})' for rel, copy in unbased.items())}") if x))


def blank(value):
    return not value or isinstance(value, dict) and all(blank(v) for v in value.values())


def skeleton(p):
    """Whether this machine's run state is no more than the podium.json `podium init` writes: a project title, the
    orchestrator, and empty epics, people and assumptions."""
    if set(synced_files(p)) - {podium_json(p)}:
        return False
    content = on_disk(p, podium_json(p))
    try:
        data = json.loads(content) if content is not None else {}
    except ValueError:
        return False
    if not isinstance(data, dict) or set(data) - {"project", "orchestrator", "active", "needsYou", "assumptions",
                                                    "epics", "people", "updatedAt"}:
        return False
    project = data.get("project")
    return (isinstance(project, dict) and set(project) <= {"title"} or project is None) and all(
        blank(data.get(k)) for k in ("active", "needsYou", "assumptions", "epics", "people"))


def remote_copy(p, rel, content, out):
    """Put `content`, the other side of a conflict on `rel`, into `out` as the copy beside it, and return that copy:
    the `<rel>.remote` or `<rel>.<n>.remote` already holding it, else the first of them that is free, so the copy of
    an earlier conflict not yet resolved is never overwritten."""
    folder, name = posixpath.split(rel)
    copy = re.compile(re.escape(name) + r"(\.[0-9]+)?\.remote")
    try:
        names = os.listdir(os.path.join(p.root, *folder.split("/")))
    except OSError:
        names = []
    held = {posixpath.join(folder, n): on_disk(p, posixpath.join(folder, n)) for n in names if copy.fullmatch(n)}
    held.update({r: c for r, c in out.items()
                 if posixpath.dirname(r) == folder and copy.fullmatch(posixpath.basename(r))})
    free = [rel + ".remote", *(f"{rel}.{n}.remote" for n in range(2, len(held) + 2))]
    found = next((r for r, c in held.items() if c == content), None) or next(r for r in free if r not in held)
    out[found] = content
    return found


def dropped(base, mine, theirs, out):
    """The milestone ids of `theirs` the merge `out` lacks that neither side deleted since `base`: `mine` still has
    them, or `theirs` added them."""
    b, m, t, o = (set(owners(podium_data(x))) - {None} for x in (base, mine, theirs, out))
    return sorted(str(x) for x in t - o if x in m or x not in b)


def merged(p, g, base, mine, theirs):
    """(the files of commits `mine` and `theirs` merged against `base` (None: no common save), only those this
    machine's include and exclude lists carry, with the other side's copy beside each conflict; the files to delete). A file the run
    dir holds with content neither `mine` nor the merge has is a conflict too: it stays as it is. So does a progress
    file of this person's milestones, whatever either side has. Without a common save a file both changed is the
    remote's, with this machine's copy beside it, but for an append-only one, their union. A person's log is never
    deleted: one a side lacks is one an older client does not carry, so the other side's copy stays. Raises SyncError when the
    merged podium.json lacks a milestone of the remote's that neither side deleted (`dropped`)."""
    b, m, t = (g.files(p, c) if c else {} for c in (base, mine, theirs))
    pj, out, conflicts, unbased, kept = podium_json(p), {}, {}, {}, own_progress(p)
    docs = documents(p, podium_data(on_disk(p, pj)), *(podium_data(podium_blob(p, g, x)) for x in (b, m, t)), everyone=True)
    logs = p.log_synced()
    for rel in sorted(set(m) | set(t), key=lambda x: x != pj):
        if logs and rel == pj or rel != pj and not carried(p, rel, docs) or kept(rel):
            continue
        bs, ms, ts = b.get(rel), m.get(rel), t.get(rel)
        if ms == ts or ts == bs:
            chosen = ms
        elif ms == bs or not ms:
            chosen = ts
        elif not ts:
            chosen = ms
        elif logs and log_file(p, rel):
            out[rel] = g.cat(ts) if posixpath.basename(rel) == GENESIS else logsync.merge_log(g.cat(ms), g.cat(ts))
            continue
        elif base is None and not appended(rel):
            out[rel] = g.cat(ts)
            unbased[rel] = remote_copy(p, rel, g.cat(ms), out)
            continue
        else:
            out[rel], clean = merge_file(p, rel, *(g.cat(x) if x else None for x in (bs, ms, ts)))
            if not clean:
                conflicts[rel] = remote_copy(p, rel, g.cat(ts), out)
            continue
        if chosen:
            out[rel] = g.cat(chosen)
    for rel in [r for r in out if r != pj and not r.endswith(".remote")]:
        here = on_disk(p, rel)
        if here is not None and here != out[rel] and (rel not in m or here != g.cat(m[rel])):
            conflicts[rel] = remote_copy(p, rel, out.pop(rel), out)
    if pj in out:
        lost = dropped(*(g.cat(x[pj]) if pj in x else None for x in (b, m, t)), out[pj])
        if lost:
            raise SyncError(f"the merge would drop milestones {', '.join(lost)} this machine never deleted: nothing"
                            " changed here, nothing pushed")
    if conflicts or unbased:
        data = json.loads(out[pj]) if pj in out else json.loads(on_disk(p, pj) or b"{}")
        flag(p, data, conflicts, unbased)
        out[pj] = dump(data)
    gone = {rel for rel in set(b) - set(out) - set(conflicts) if carried(p, rel, docs) and not kept(rel)
            and not log_file(p, rel)
            and on_disk(p, rel) in (None, g.cat(b[rel]), g.cat(m[rel]) if rel in m else None)}
    return out, gone


def clashes(base, mine, theirs):
    """[(id, epic)]: the milestone ids both `mine` and `theirs`, podium.json datas, added since `base`, each with the
    epic of mine's record."""
    ids = lambda data: {m.get("id") for _, m in homed_milestones(data)}
    added = ids(theirs) - ids(base) - {None}
    return [(m["id"], epic) for epic, m in homed_milestones(mine) if m.get("id") in added and valid_id(m["id"])
            and valid_id(epic)]


def commit_data(p, g, commit):
    return podium_data(podium_blob(p, g, g.files(p, commit))) if commit else {}


def adder(p, g, files, mid):
    """Who added milestone `mid` in a commit's `files`: its `added` event's author, else the record's owner."""
    sha = files.get(posixpath.join(posixpath.dirname(podium_json(p)), "events.jsonl"))
    for e in records(g.cat(sha)) if sha else []:
        if e.get("type") == "added" and e.get("milestone") == mid and e.get("by"):
            return e["by"]
    return owners(podium_data(podium_blob(p, g, files))).get(mid) or "the remote"


def heal(p, g, base, remote):
    """Renumber each milestone this machine added since commit `base` under an id the remote's commit added too, to
    the next id free on both sides, and tell its owner: the remote keeps the id. A live one fails the sync, moving
    nothing, and tells its owner how to free it. Returns [Renumbered]; the caller snapshots the tree again. A
    log-synced run settles ids in the fold instead."""
    if not base or p.log_synced():
        return []
    files = g.files(p, remote)
    theirs = podium_data(podium_blob(p, g, files))
    p.refresh()
    found = [(mid, f"{mid}@{epic}") for mid, epic in clashes(commit_data(p, g, base), p.data, theirs)]
    owner = lambda ref: find_milestone(p.data, ref).get("owner") or p.me
    for mid, ref in found:
        m = find_milestone(p.data, ref)
        why = renumber.live(p, m, force=m.get("status") == "done")
        if why:
            tell(p.data, owner(ref), f"{ref} clashes with the remote's {mid} and cannot move ({why}): once it is free,"
                                     f" run podium renumber {ref}")
            p.save()
            raise SyncError(f"{mid} clashes with the remote's {mid} but {why}: run podium renumber {ref} once it is"
                            " free; nothing changed here, nothing pushed")
    done = []
    for mid, ref in found:
        who = owner(ref)
        new = next_id({"epics": p.epics() + (theirs.get("epics") or [])}, prefix_of(mid))
        done.append(renumber.renumber(p, ref, new, reason="sync", force=True))
        tell(p.data, who, f"{mid} is now {new}: {adder(p, g, files, mid)} added {mid} first")
    if done:
        p.save()
    return done


def renumbered(done):
    return "".join(f" RENUMBERED {r.old} -> {r.new}" for r in done)


def settled(p, g, remote):
    """Whether this machine renumbered a milestone of its own that the fold with the remote's logs relabels."""
    return p.log_synced() and bool(logsync.settle(p, logsync.ref_logs(p, g, remote)))


def merge_into(p, g, head, remote, message, mine=None):
    """Merge the remote's commit into this machine's, `mine` (default `head`) the tree that stands for this machine's
    files: the run dir gets the merged files, the ref a commit with both parents, or, when `head` is None or shares no
    save with the remote, a commit on the remote's alone, so no history of this machine's can win. Returns that
    commit."""
    joining = not g.rev(g.ref + "^{commit}")
    base = head and g.merge_base(head, remote)
    take(p, g, base, mine or head, remote, joining)
    tree = state_tree(p, g, remote) or g.out("mktree", input="").strip()
    return g.commit(tree, [head, remote] if base else [remote], commit_message(p, message))


def take(p, g, base, mine, remote, joining):
    """Write the merge of the remote's commit into the run dir. A log-synced run then logs what an older client
    changed in it, and rebuilds podium.json from the logs."""
    out, gone = merged(p, g, base, mine, remote)
    flagged = podium_data(out.pop(podium_json(p))) if p.log_synced() and podium_json(p) in out else None
    apply(p, out, gone, joining, sha=remote)
    if p.log_synced():
        legacy.absorb(p, g, remote)
        extension = seeded_extension(p, g, remote)
        logsync.refold(p, lambda content: with_machine_keys(p, shared(content, extension), joining))
        if flagged:
            keep_needs_you(p, flagged)


def keep_needs_you(p, flagged):
    """Log the needsYou the merge `flagged` in podium.json's data, which the refold rebuilt without it."""
    p.refresh()
    wanted = person_of(flagged, p.me).get("needsYou")
    if wanted and person_of(p.data, p.me).get("needsYou") != wanted:
        person_of(p.data, p.me)["needsYou"] = wanted
        p.save()


def commit_message(p, message):
    """A log-synced machine's commits say so in a trailer, so another one knows which tips an older client made."""
    return f"{message}\n\n{legacy.TRAILER}" if p.log_synced() else message


def remote_genesis(p, g, commit):
    """The genesis.json record `commit` carries, None when it carries none."""
    sha = commit and g.rev(f"{commit}:{posixpath.join(posixpath.dirname(podium_json(p)), 'log', GENESIS)}")
    found = podium_data(g.cat(sha)) if sha else None
    return found or None


def cut_over(p, g, remote, start):
    """After a legacy run's merge with the remote's commit, make it log-synced when the remote is or `start` asks:
    join the remote's genesis, or start the log when it has none. Whether the run is log-synced now."""
    genesis = remote_genesis(p, g, remote)
    if genesis is None:
        if start:
            cutover.start(p, remote)
        return start
    cutover.set_aside_legacy_log(p)
    p.oplog.write_genesis(genesis)
    logs = {rel: g.cat(sha) for rel, sha in g.files(p, remote).items() if log_file(p, rel)}
    own = os.path.relpath(p.oplog.path(p.me), p.root).replace(os.sep, "/")
    if own in logs:
        logs[own] = logsync.merge_log(on_disk(p, own) or b"", logs[own])
    apply(p, logs, set())
    cutover.join(p, genesis)
    return True


def follow_genesis(p, g, remote):
    """Follow how the remote syncs: join its genesis again when it replaced the one this machine started, and sync
    the legacy way when a run never synced meets a remote synced without one. Whether it changed anything."""
    if not (remote and p.log_synced()):
        return False
    theirs = remote_genesis(p, g, remote)
    if theirs is None and not g.rev(g.ref + "^{commit}"):
        cutover.leave(p)
    elif theirs and theirs != p.oplog.genesis():
        cutover.rejoin(p, theirs)
    else:
        return False
    return True


def is_major(p, event):
    """Whether an event changes what the run is, so sync saves after it: a finding, its resolution or a reviewed PR always, else the
    extension's SYNC_MAJOR(event) when it defines one."""
    if event.get("type") in ALWAYS_MAJOR:
        return True
    module, _ = extension.load(p)
    override = extension.sync_major(module)
    if override:
        return bool(override(event))
    kind = event.get("type")
    return kind in MAJOR or (kind == "phase" and event.get("phase") in MAJOR_PHASES) or (kind == "merged" and bool(event.get("wave")))


def referenced(p, data):
    return {(path, base) for _, path, base, _ in own_references(p, data)}


def autosave(p):
    """Save after a command that appended a major event or changed which documents the run references, its own
    change: `p.opened` moves past what a pull or a save's merge brought."""
    if not enabled(p):
        return
    reasons = [describe(e) for e in p.new_events if is_major(p, e)]
    before, now = referenced(p, p.opened), referenced(p, podium_data(on_disk(p, podium_json(p))))
    if before != now:
        reasons.append(" ".join(["documents", *sorted(path for path, _ in now - before)]))
    if reasons:
        print(save(p, "; ".join(reasons)))


def describe(event):
    where = "/".join(str(x) for x in (event.get("milestone"), event.get("story"), event.get("decision")) if x)
    what = event.get("phase") or event.get("status") or ("wave" if event.get("wave") else "")
    return " ".join(str(x) for x in (where, event.get("type"), what) if x)


def save(p, message="save", start_log=False):
    """Commit the run state onto the sync ref and push it. One line: SAVED <sha> <message>[ (not pushed: <why>)],
    UNCHANGED, BEHIND (the remote has newer saves and this machine nothing new: pull), FAILED <why>, or OFF."""
    if not enabled(p):
        return "OFF"
    g, why = open_git(p)
    if not g:
        return f"OFF ({why})"
    try:
        out = _save(p, g, message or "save", start_log)
    except (SyncError, renumber.Refused) as e:
        return f"FAILED {e}"
    remember(p, g)
    return out


def _save(p, g, message, start_log=False):
    err, head, merged_here, healed = None, None, False, []
    for _ in range(3):
        remote, err = g.remote_tip()
        with p.locked():
            follow_genesis(p, g, remote)
            legacy_run = not p.log_synced()
            starting = legacy_run and start_log
            seed_ref(p, g)
            widen(p, g)
            local, tree = g.rev(g.ref + "^{commit}"), state_tree(p, g)
            if not tree:
                return "UNCHANGED"
            if remote and tree == g.tree_of(remote) and (not local or g.ancestor(local, remote)) and not starting:
                if remote != local:
                    g.update_ref(remote, local)
                return "UNCHANGED"
            if remote and local and not g.ancestor(remote, local):
                now = heal(p, g, g.merge_base(local, remote), remote)
                healed += now
                tree = state_tree(p, g) if now or settled(p, g, remote) else tree
            head = local if tree == g.tree_of(local) else g.commit(tree, [local] if local else [],
                                                                   commit_message(p, f"podium: {message}"))
            if remote and not g.ancestor(remote, head):
                if g.ancestor(head, remote):
                    return "BEHIND"
                head, merged_here = merge_into(p, g, head, remote, f"podium: {message}"), True
            if head != local:
                g.update_ref(head, local)
            if legacy_run and cut_over(p, g, remote, start_log):
                head, cut = g.commit(state_tree(p, g), [head], commit_message(p, f"podium: {message}")), head
                g.update_ref(head, cut)
        if merged_here:
            p.refresh()
            p.opened = p.base
        if err:
            return f"SAVED {head[:7]} {message}{renumbered(healed)} (not pushed: {err})" if head != local else "UNCHANGED"
        if head == remote:
            return "UNCHANGED"
        if g.push(head):
            return f"SAVED {head[:7]} {message}{renumbered(healed)}"
        err = "push rejected three times"
    return f"SAVED {head[:7]} {message}{renumbered(healed)} (not pushed: {err})"


def pull(p, from_watcher=False):
    """Bring this machine's run state up to the remote's saves, merging them with changes made here since the last
    save, which stay unsaved until the next save unless the two sides had diverged (then the merge commit holds
    them; a pull never pushes). One line: PULLED <sha>, UP-TO-DATE, KEPT <why> (a live watcher, or the remote out of
    reach), FAILED <why>, or OFF. The watcher itself pulls `from_watcher`, past its own heartbeat. A run never saved or pulled here whose state is only the
    skeleton `podium init` writes takes the remote's state whole, keeping this machine's `sync` keys. `p.rewritten`
    then holds {path relative to the run dir: (content before, content written)} for each file the pull rewrote."""
    p.rewritten = {}
    if not enabled(p):
        return "OFF"
    g, why = open_git(p)
    if not g:
        return f"OFF ({why})"
    try:
        out = _pull(p, g, from_watcher)
    except (SyncError, renumber.Refused) as e:
        return f"FAILED {e}"
    remember(p, g)
    if out.startswith("PULLED"):
        p.refresh()
        p.opened = p.base
    return out


def _pull(p, g, from_watcher):
    remote, err = g.remote_tip()
    if err:
        return f"KEPT {err}"
    if not remote:
        return "UP-TO-DATE"
    with p.locked():
        seed_ref(p, g)
        widen(p, g)
        local, tree = g.rev(g.ref + "^{commit}"), state_tree(p, g)
        if not local and skeleton(p):
            tree = None
        if local and g.ancestor(remote, local):
            return "UP-TO-DATE"
        if tree == g.tree_of(remote):
            if not local or g.ancestor(local, remote):
                g.update_ref(remote, local)
            return "UP-TO-DATE"
        if not from_watcher and watcher_running(p.dir):
            return "KEPT the watcher is running"
        if follow_genesis(p, g, remote) and tree:
            tree = state_tree(p, g)
        legacy_run = not p.log_synced()
        healed = heal(p, g, g.merge_base(local, remote), remote) if local and tree else []
        tree = state_tree(p, g) if healed or local and tree and settled(p, g, remote) else tree
        if tree and not local:
            head = merge_into(p, g, None, remote, "podium: merge", tree)
        elif local and not g.ancestor(local, remote):
            head = merge_into(p, g, local, remote, "podium: merge", tree)
        else:
            take(p, g, local, tree or local, remote, not local)
            head = remote
        g.update_ref(head, local)
        if legacy_run:
            cut_over(p, g, remote, False)
    return f"PULLED {head[:7]}{renumbered(healed)}"


def status(p):
    """`ref <ref>` first, so another machine can pass it to `sync on --ref`, then OFF or ON and the last save here."""
    ref = settings(p).get("ref") or default_ref(p)
    if not enabled(p):
        return f"ref {ref} OFF"
    g, why = open_git(p)
    if not g:
        return f"ref {ref} OFF ({why})"
    local = g.rev(g.ref + "^{commit}")
    if not local:
        return f"ref {ref} ON {g.remote}, never saved here"
    try:
        changed = state_tree(p, g) != g.tree_of(local)
    except SyncError as e:
        return f"ref {ref} ON {g.remote}, last save {local[:7]}; FAILED {e}"
    return f"ref {ref} ON {g.remote}, last save {local[:7]}" + ("; changed since" if changed else "")


def sources(p):
    """`include <JSON> (<source>) exclude <JSON> (<source>)`: each list as the run resolves it, and where from."""
    return " ".join(f"{key} {json.dumps(globs)} ({source})" for key, (globs, source) in resolved(p).items())


def defaults_line():
    found = machine_defaults()
    return "DEFAULTS " + " ".join(f"{key} {json.dumps(found[key]) if key in found else 'none'}" for key in LISTS)


def cmd_defaults(args):
    """Print this machine's default lists, or set them: `include=<JSON list of globs>`, an empty value clears one."""
    changes = {}
    for arg in args:
        key, eq, value = arg.partition("=")
        if not eq or key not in LISTS or key in changes:
            sys.exit(USAGE)
        try:
            globs = json.loads(value) if value else None
        except ValueError:
            globs = value
        if value and not (isinstance(globs, list) and all(isinstance(g, str) for g in globs)):
            sys.exit(f"podium: sync defaults {key} must be a JSON list of strings, got {value}")
        changes[key] = globs
    if changes:
        found = machine_defaults()
        found.update(changes)
        os.makedirs(os.path.dirname(defaults_path()), exist_ok=True)
        write_atomic(defaults_path(), json.dumps({key: found[key] for key in LISTS if found.get(key) is not None}))
    print(defaults_line())


def cmd_sync(p, args):
    verb, rest = (args[0], args[1:]) if args else ("status", [])
    if verb == "defaults":
        cmd_defaults(rest)
    elif verb == "on":
        opts = dict(zip(rest[::2], rest[1::2]))
        if len(rest) % 2 or set(opts) - {"--remote", "--ref"}:
            sys.exit(USAGE)
        s = settings(p)
        remote, ref = opts.get("--remote") or s.get("remote") or REMOTE, opts.get("--ref") or s.get("ref") or default_ref(p)
        g, why = open_git(p, remote, ref)
        if not g:
            sys.exit(f"podium: sync on refused: {why}")
        p.data["sync"] = {**s, "enabled": True, "remote": remote, "ref": ref}
        p.save()
        print(f"ON {remote} ref {ref}")
    elif verb == "off" and not rest:
        p.data["sync"] = {**settings(p), "enabled": False}
        p.save()
        print("OFF")
    elif verb == "save":
        print(save(p, " ".join(rest) or "save"))
    elif verb == "pull" and not rest:
        print(pull(p))
    elif verb == "cutover" and not rest:
        pulled = pull(p)
        print(pulled if pulled.startswith("FAILED") else save(p, "cutover", start_log=True))
    elif verb == "status" and not rest:
        print(status(p))
        print(sources(p))
    else:
        sys.exit(USAGE)
