"""How a log-synced run's files travel: every person's log and the genesis go whatever the run's lists say, and
podium.json on the ref is the fold of the logs it carries, for clients that still read it."""
import json
import os
import posixpath

from podium_dashboard import logfold, renumber
from podium_dashboard.files import dump, records, write_atomic
from podium_dashboard.oplog import holder_of, key, seq_of
from podium_dashboard.state import homed_milestones, tell

LOG_FILES = ["log/*.jsonl", "log/genesis.json"]


def merge_log(mine, theirs):
    """Both sides' lines of one person's log, each once, by seq then `key`: a log forked on two machines keeps both
    branches, and the next line continues past the higher seq."""
    lines = {}
    for raw in (mine + b"\n" + theirs).split(b"\n"):
        try:
            line = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(line, dict):
            lines.setdefault(raw, line)
    ordered = sorted(lines.items(), key=lambda item: (seq_of(item[1]) or 0, key(item[1])))
    return b"".join(raw + b"\n" for raw, _ in ordered)


def projection(genesis, logs):
    """The podium.json bytes a log-synced commit carries: the fold of `logs` from `genesis`."""
    return projected(logfold.fold_run(genesis, logs).state)


def projected(state):
    return dump(logfold.comparable(state))


def refold(p, keep):
    """Write podium.json as the fold of the logs on disk, `keep` putting this machine's own keys back: after this
    person's relabelled milestones follow the fold and each claim of theirs that lost is told once. A relabel that
    may not move raises renumber.Refused, naming how to free it, before anything is written."""
    with p.locked():
        folded = fold(p)
        mine = [r for r in folded.relabelled if r.adder == p.me]
        if mine:
            renumber.follow(p, mine)
            folded = fold(p)
        lost = [x for x in folded.lost if x.get("by") == p.me]
        if lost:
            for line in lost:
                tell_lost(p, folded.state, line)
            folded = fold(p)
        content = keep(projected(folded.state))
        here = read(p.path)
        if content != here:
            write_atomic(p.path, content)
            p.rewritten[podium_rel(p)] = (here, content)


def settle(p, incoming):
    """Before a pull writes anything, renumber this person's milestones the fold of the logs here and `incoming`
    ({person: lines}) relabels, so the files the pull brings land beside them. Raises renumber.Refused, moving
    nothing, while one is live. Returns [Renumbered]."""
    with p.locked():
        logs = p.oplog.everyone()
        for person, lines in incoming.items():
            both = {json.dumps(x, sort_keys=True): x for x in logs.get(person, []) + lines}
            logs[person] = list(both.values())
        mine = [r for r in logfold.fold_run(p.oplog.genesis() or {}, logs).relabelled if r.adder == p.me]
        return renumber.follow(p, mine) if mine else []


def podium_rel(p):
    return os.path.relpath(p.path, p.root).replace(os.sep, "/")


def ref_logs(p, g, commit):
    """{person: lines} of every log the ref's `commit` carries."""
    folder = posixpath.join(posixpath.dirname(podium_rel(p)), "log")
    return {posixpath.basename(rel)[:-len(".jsonl")]: records(g.cat(sha)) for rel, sha in g.files(p, commit).items()
            if posixpath.dirname(rel) == folder and rel.endswith(".jsonl")}


def read(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def fold(p):
    """The fold of the genesis and every log on disk."""
    return logfold.fold_run(p.oplog.genesis() or {}, p.oplog.everyone())


def tell_lost(p, state, line):
    """Tell this person their `claimed` line lost: on stdout, in needsYou, and as a `claim-lost` line naming it."""
    ref, owner = claimed_ref(state, line), owner_of(state, line)
    print(f"CLAIM LOST {ref} to {owner}")
    p.refresh()
    tell(p.data, p.me, f"{ref} went to {owner}, who claimed it first")
    p.change("claim-lost", line=line.get("id"))
    p.save()


def owner_of(state, line):
    """Who holds what `line` claimed in `state`: the value at its first `owner` op path."""
    for op in line.get("ops", []):
        *steps, last = op.get("path") or [None]
        holder = holder_of(state, steps) if last == "owner" else None
        if isinstance(holder, dict) and holder.get("owner"):
            return holder["owner"]
    return "someone else"


def claimed_ref(state, line):
    """`<id>@<epic>` of the milestone a `claimed` line's owner op names by uid in `state`, else the line's `item`."""
    uids = {step.get("uid") for op in line.get("ops", []) if op.get("path", [])[-1:] == ["owner"]
            for step in op["path"] if isinstance(step, dict)}
    return next((f"{m['id']}@{epic}" for epic, m in homed_milestones(state) if m.get("uid") in uids),
                line.get("item"))

