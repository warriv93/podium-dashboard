"""The run's state as the fold of `log/genesis.json` plus every person's log, in one order every machine agrees on.

A person's segment is their lines with an `hlc` from their first `joined` line naming the genesis on; segments merge
by `key`. The fold's rules (who keeps a claimed milestone, which of two milestones holding one id keeps it) are
applied here, so two machines folding the same lines reach the same state.
"""
import copy
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

from podium_dashboard.files import comparable  # noqa: F401
from podium_dashboard.oplog import VERSION, holder_of, key, micros, patch
from podium_dashboard.state import homed_milestones, next_id, prefix_of

OUTSIDE = {"genesis", "snapshot", "pulled"}
BEFORE_EVERY_LINE = (-1, "", -1)


@dataclass(frozen=True)
class Relabel:
    uid: str
    old: str
    new: str
    adder: str
    keeper: str


@dataclass
class Folded:
    state: Any
    relabelled: List[Relabel] = field(default_factory=list)
    lost: List[dict] = field(default_factory=list)
    lines: int = 0
    last: Optional[Tuple[int, str, int]] = None


def segment(genesis_id, lines):
    """A person's lines that fold: those with an `hlc` at or after their first `joined` line naming `genesis_id`."""
    start = min((key(x) for x in lines if x.get("type") == "joined" and x.get("genesis") == genesis_id
                 and x.get("hlc") is not None), default=None)
    if start is None:
        return []
    return [x for x in lines if x.get("hlc") is not None and x.get("type") not in OUTSIDE and key(x) >= start]


def order(genesis, logs):
    """Every person's segment merged into one list by `key`, each of their lines left out unless well formed."""
    return sorted((x for person, lines in logs.items()
                   for x in segment(genesis.get("id"), [x for x in lines if well_formed(x, person)])), key=key)


def well_formed(line, person):
    """Whether `line`, read from `person`'s log, is theirs and every field the fold reads has its type."""
    if line.get("by") != person or not all(isinstance(line.get(k), str) for k in ("id", "type")):
        return False
    if not all(isinstance(line[k], str) for k in ("sha", "line", "genesis") if k in line):
        return False
    if line.get("hlc") is not None and (not isinstance(line["hlc"], str) or micros(line["hlc"]) is None):
        return False
    if "labels" in line and not isinstance(line["labels"], dict):
        return False
    ops = line.get("ops", [])
    return isinstance(ops, list) and all(map(well_formed_op, ops))


def well_formed_op(op):
    if not isinstance(op, dict) or op.get("op") not in ("=", "del") or not isinstance(op.get("path"), list):
        return False
    if op["op"] == "=" and "value" not in op:
        return False
    if not op["path"]:
        return op["op"] == "=" and isinstance(op["value"], dict)
    return all(isinstance(step, str) or isinstance(step, dict) and len(step) == 1 and next(iter(step)) in ("uid", "id")
               and type(next(iter(step.values()))) in (str, int) for step in op["path"])


def bound(until, lines):
    """The highest `key` a fold up to `until` applies: `until` itself when a key, the key of the line whose id it is,
    else past every line at the time it is; None for no bound or an id no line holds."""
    if until is None or isinstance(until, tuple):
        return until
    us = micros(until)
    if us is None:
        return next((key(x) for x in lines if x.get("id") == until), None)
    return us, chr(0x10FFFF), float("inf")


def fold_run(genesis, logs, until=None, skip=frozenset()):
    """The state `genesis` plus `logs` ({person: lines}) fold to, up to and including the line `until` names (its id,
    a time or a `key`), leaving out the lines whose id is in `skip`. An `absorbed` line applies once per `sha`; a
    `claimed` line the claim rule refuses is skipped whole and listed lost until its author's `claim-lost` names it."""
    start = genesis.get("state")
    state, absorbed, applied, last = copy.deepcopy(start) if isinstance(start, dict) else {}, set(), 0, None
    history = {m["uid"]: {"created": BEFORE_EVERY_LINE, "by": m.get("owner") or "", "pin": None}
               for m in uid_milestones(state)}
    lost, acknowledged = [], set()
    lines = order(genesis, logs)
    stop = bound(until, lines)
    for line in lines:
        if stop is not None and key(line) > stop:
            break
        if line.get("v") != VERSION or line.get("id") in skip or seen(line, absorbed):
            continue
        if not claims(state, line):
            lost.append(line)
            continue
        state = patch(state, line.get("ops", []))
        record(history, state, line)
        if line.get("type") == "claim-lost":
            acknowledged.add((line.get("by"), line.get("line")))
        applied, last = applied + 1, key(line)
    state, relabelled = labels(state, history)
    return Folded(state, relabelled, [x for x in lost if (x.get("by"), x.get("id")) not in acknowledged], applied, last)


def uid_milestones(state):
    return [m for _, m in homed_milestones(state) if isinstance(m.get("uid"), str)]


def record(history, state, line):
    """Note in `history` each milestone `line` created (its key and author) and each it pinned: the first line by
    someone other than a milestone's adder whose ops name its uid, written while its writer saw it under its id."""
    ids = {}
    for m in uid_milestones(state):
        history.setdefault(m["uid"], {"created": key(line), "by": line.get("by", ""), "pin": None})
        ids[m["uid"]] = m.get("id")
    seen = line.get("labels") or {}
    for op in line.get("ops", []):
        for step in op.get("path", []):
            uid = step.get("uid") if isinstance(step, dict) else None
            h = history.get(uid)
            if h is not None and h["pin"] is None and h["by"] != line.get("by") and seen.get(uid) == ids.get(uid):
                h["pin"] = key(line)


def seen(line, absorbed):
    """Whether `line` is an `absorbed` line for a sha an earlier one already absorbed; records its sha."""
    if line.get("type") != "absorbed":
        return False
    if line.get("sha") in absorbed:
        return True
    absorbed.add(line.get("sha"))
    return False


def claims(state, line):
    """Whether `line` applies to `state` under the claim rule: any line but a `claimed` one does; a `claimed` one only
    while each `owner` it sets is still its `from` or already its `owner`, nobody (missing, None, "") counting as one."""
    if line.get("type") != "claimed":
        return True
    allowed = [line.get("from") or None, line.get("owner") or None]
    return all((value_at(state, op["path"]) or None) in allowed
               for op in line.get("ops", []) if op.get("path", [])[-1:] == ["owner"])


def value_at(state, path):
    *steps, last = path
    holder = holder_of(state, steps)
    return holder.get(last) if isinstance(holder, dict) and not isinstance(last, dict) else None


def labels(state, history):
    """(`state` with each milestone id two or more milestones hold run-wide kept by the first in rank (pinned first by
    pin key, then by creation key, then uid) and the next free id of its prefix given to each other in turn, [Relabel])."""
    holders = {}
    for _, m in homed_milestones(state):
        if isinstance(m.get("id"), str) and m["id"]:
            holders.setdefault(m["id"], []).append(m)
    relabelled = []
    for mid, held in holders.items():
        if len(held) < 2:
            continue
        keeper, *others = sorted(held, key=lambda m: rank(history, m))
        for m in others:
            m["id"] = next_id(state, prefix_of(mid))
            relabelled.append(Relabel(m.get("uid"), mid, m["id"], adder(history, m), adder(history, keeper)))
    return state, relabelled


def rank(history, m):
    h = history.get(m.get("uid"), {})
    pin = h.get("pin")
    return pin is None, pin or (), h.get("created", BEFORE_EVERY_LINE), str(m.get("uid") or "")


def adder(history, m):
    return history.get(m.get("uid"), {}).get("by", "")

