"""The files of a run's `podium/` folder, the one way they are written (whole, through a temp file), and the one way
the tool runs git on folders a pull may have written."""
import glob
import copy
import json
import os
from datetime import datetime, timezone

NOW = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
SHARED_FILES = ["podium.json", "events.jsonl", "handoffs.json", "stories/**"]
MACHINE_SYNC_KEYS = ("enabled", "remote", "ref", "include", "exclude")
MACHINE_PATHS = (("updatedAt",), ("orchestrator", "extension"), *(("sync", k) for k in MACHINE_SYNC_KEYS))
MACHINE_FILES = ["cursor.json", "requests.jsonl", "watcher.json", "server.log", "synced.json", "presses-taken.json"]
EMPTY_WHEN_MISSING = {"handoffs.json": {}, "events.jsonl": "", "requests.jsonl": ""}


def progress_files(folder):
    return glob.glob(os.path.join(folder, "stories", "*", "*.progress"))


def watched(folder):
    """requests.jsonl first, then every story's progress file."""
    return [os.path.join(folder, "requests.jsonl"), *progress_files(folder)]


def git_argv(*args):
    """The argv of a git command that takes no folder for a bare repository unless --git-dir names it: a pull may have
    written a bare repository's files, with config that runs commands, anywhere in the run dir."""
    return ["git", "-c", "safe.bareRepository=explicit", *args]


def write_atomic(path, content):
    """Replace `path` with `content` (str or bytes) at once: a reader sees the old file or the new one, never part."""
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "wb" if isinstance(content, bytes) else "w") as f:
        f.write(content)
    os.replace(tmp, path)


def dump(data):
    """`data` as podium.json's bytes."""
    return (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()


def comparable(state):
    """`state` as two machines must agree on it: without `updatedAt`, this machine's own `sync` keys and the
    orchestrator's `extension`."""
    out = copy.deepcopy(state)
    for *steps, last in MACHINE_PATHS:
        holder = out
        for step in steps:
            holder = holder.get(step) if isinstance(holder, dict) else None
        if isinstance(holder, dict):
            holder.pop(last, None)
    if out.get("sync") == {}:
        out.pop("sync")
    return out


def records(data):
    """The JSON objects of a JSONL file's bytes, one per line, skipping lines that are no object."""
    found = []
    for raw in data.split(b"\n"):
        line = raw.decode(errors="replace")
        try:
            r = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(r, dict):
            found.append(r)
    return found
