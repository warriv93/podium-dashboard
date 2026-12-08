"""Taking lines back without rewriting a log: the compensating ops that set back what a line changed, read from the
fold just before and just after it. A log-synced run folds everyone's lines through the run's rules; any other run
folds my own log.

A line is named by its ref, `<id>@<hlc>`, or `<id>` for a line without `hlc` or an id only one line holds."""
import copy
from itertools import islice
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from podium_dashboard import logfold, oplog

NEVER_UNDONE = {"genesis", "snapshot", "pulled", "joined"}


class Refused(Exception):
    def __init__(self, lines):
        super().__init__("\n".join(lines))
        self.lines = lines


@dataclass(frozen=True)
class Plan:
    ops: list
    reverts: List[dict]
    authors: Dict[str, List[str]] = field(default_factory=dict)
    at: Optional[dict] = None


@dataclass(frozen=True)
class Entry:
    ref: str
    at: Optional[str]
    by: Optional[str]
    type: Optional[str]
    paths: List[str]
    reverted_by: Optional[str]


class Source:
    """The lines of a run in fold order; `state_through(i)`, the comparable state after line `i` (-1: before every
    line), is folded once per `i` and must not be changed by its readers."""

    def state_through(self, i):
        i = max(i, -1)
        if i not in self.folded:
            self.folded[i] = self.fold_through(i)
        return self.folded[i]


class RunSource(Source):
    """A log-synced run: every person's lines in the run's one order, each state through M28's fold."""

    def __init__(self, genesis, logs):
        self.genesis, self.logs, self.folded = genesis, logs, {}
        self.lines = logfold.order(genesis, logs)
        record = [{**genesis, "type": "genesis"}] if genesis.get("id") is not None else []
        self.known = [*record, *(x for lines in logs.values() for x in lines)]

    def fold_through(self, i):
        if i < 0:
            return logfold.comparable(self.genesis.get("state", {}))
        return logfold.comparable(logfold.fold_run(self.genesis, self.logs, until=oplog.key(self.lines[i])).state)


class LocalSource(Source):
    """A run that isn't log-synced: my own log, folded in file order."""

    def __init__(self, lines):
        self.lines = self.known = lines
        self.folded = {}

    def fold_through(self, i):
        return logfold.comparable(oplog.fold(self.lines[:i + 1]))


def source_of(p):
    if p.log_synced():
        return RunSource(p.oplog.genesis() or {}, p.oplog.everyone())
    return LocalSource(p.oplog.lines(p.me))


def identity(line):
    return line.get("id"), line.get("hlc")


def reference(line):
    return {"id": line.get("id"), "hlc": line.get("hlc")}


def ref(line):
    return f"{line.get('id')}@{line['hlc']}" if line.get("hlc") else str(line.get("id"))


def named(line, text):
    return text in (ref(line), str(line.get("id")))


def taken_back(lines):
    """{identity: the `reverted` line} of each line a `reverted` line still in force took back, newest first, so
    undoing an undo puts its lines back."""
    taken = {}
    for line in reversed(lines):
        if line.get("type") == "reverted" and identity(line) not in taken:
            reverts = line.get("reverts")
            for r in reverts if isinstance(reverts, list) else []:
                if isinstance(r, dict) and all(isinstance(r.get(k), (str, type(None))) for k in ("id", "hlc")):
                    taken.setdefault((r.get("id"), r.get("hlc")), line)
    return taken


def undo(source, me, current, count=None, refs=None, force=False):
    """The Plan taking back my last `count` undoable lines (default 1), or the lines `refs` name, newest first; raises
    Refused with every reason it can't."""
    taken, positions = taken_back(source.lines), {id(x): n for n, x in enumerate(source.lines)}
    if refs:
        targets = list({id(x) if isinstance(x, dict) else x: x for x in (resolved(source, t) for t in refs)}.values())
    else:
        targets = list(islice((x for x in reversed(source.lines) if x.get("by") == me and x.get("type") != "reverted"
                               and not refusal(x, positions, taken, me, force)
                               and writes_shared(x)), count or 1))
        if not targets:
            raise Refused(["NOTHING TO UNDO"])
    reasons, kept = [], []
    for target in targets:
        why = target if isinstance(target, str) else refusal(target, positions, taken, me, force)
        if why:
            reasons.append(why)
        else:
            kept.append(target)
    kept.sort(key=lambda x: positions[id(x)], reverse=True)
    ops, conflicts = inverse(source, [positions[id(x)] for x in kept], current, force)
    reasons += conflicts
    if reasons:
        raise Refused(reasons)
    return Plan(ops, [reference(x) for x in kept], others(kept, me))


def writes_shared(line):
    """Whether one of the line's ops reaches past the keys the comparison leaves out: a save that only stamped
    `updatedAt` changed nothing to take back."""
    return any(not any(tuple(op.get("path") or [])[:len(kept)] == kept for kept in logfold.MACHINE_PATHS)
               for op in line.get("ops") or [])


def others(lines, me):
    """{each other person whose line is among `lines`: the refs of theirs}."""
    found = {}
    for x in lines:
        if x.get("by") != me:
            found.setdefault(str(x.get("by")), []).append(ref(x))
    return found


def state_at(source, until):
    """(the state through the point `until` names, the line there); raises Refused when it names none."""
    i, line = point(source, until)
    return source.state_through(i), line


def restore(source, until, me, current, force=False):
    """The Plan setting `current` back to the state at `until`, over every line after it that changed something;
    another person's such line is refused unless `force`."""
    i, line = point(source, until)
    later = [x for x in reversed(source.lines[i + 1:]) if x.get("ops")]
    pulled = [x for x in later if x.get("type") == "pulled"]
    if not force and (pulled or any(x.get("by") != me for x in later)):
        raise Refused([f"NOT YOURS {ref(x)} by {x.get('by')}" for x in later if x.get("by") != me]
                      + [f"NOT YOURS {ref(x)} pulled" for x in pulled])
    target, now, ops = source.state_through(i), logfold.comparable(current), []
    for path in [op["path"] for op in oplog.diff(now, target)]:
        set_back(ops, now, path, target)
    return Plan(ops, [reference(x) for x in later], others(later, me), line)


def entries(source, count):
    """The last `count` lines, oldest first, each with the paths it changed and the line that took it back."""
    taken, start = taken_back(source.lines), max(len(source.lines) - count, 0)
    before, found = source.state_through(start - 1), []
    for i in range(start, len(source.lines)):
        line, after = source.lines[i], source.state_through(i)
        back = taken.get(identity(line))
        found.append(Entry(ref(line), line.get("at"), line.get("by"), line.get("type"), changed(before, after),
                           back and ref(back)))
        before = after
    return found


def changed(before, after):
    """Each path differing from `before` to `after` once, as people read it."""
    return list(dict.fromkeys(shown(op["path"], after, before) for op in oplog.diff(before, after)))


def point(source, until):
    """(the position in the fold of the line `until` names, that line): a ref, or a time naming the last line whose
    key is at or before it. The run's genesis sits before every line."""
    if oplog.micros(until) is not None:
        stop = logfold.bound(until, source.lines)
        at_or_before = [n for n, x in enumerate(source.lines) if oplog.key(x) <= stop]
        if not at_or_before:
            raise Refused([f"NO SUCH POINT {until}"])
        return at_or_before[-1], source.lines[at_or_before[-1]]
    line = resolved(source, until, missing="NO SUCH POINT")
    if isinstance(line, str):
        raise Refused([line])
    n = next((n for n, x in enumerate(source.lines) if x is line), None)
    if n is None and line.get("type") != "genesis":
        raise Refused([f"NO SUCH POINT {until}"])
    return -1 if n is None else n, line


def resolved(source, text, missing="NO SUCH LINE"):
    """The one line `text` names, else the reason there isn't one."""
    found = [x for x in source.known if named(x, text)]
    if len(found) == 1:
        return found[0]
    return f"AMBIGUOUS {text}: {', '.join(ref(x) for x in found)}" if found else f"{missing} {text}"


def refusal(line, positions, taken, me, force):
    if not isinstance(line.get("type"), str) or line["type"] in NEVER_UNDONE or id(line) not in positions:
        return f"NOT UNDOABLE {ref(line)} {line.get('type')}"
    if identity(line) in taken:
        return f"NOT UNDOABLE {ref(line)} reverted by {ref(taken[identity(line)])}"
    if line.get("by") != me and not force:
        return f"NOT YOURS {ref(line)} by {line.get('by')}"
    return None


def inverse(source, positions, current, force):
    """(the ops setting back each line's effect, newest first, each against `current` with the ones before applied;
    a CONFLICT line per path changed since that `force` doesn't override)."""
    now, ops, conflicts = logfold.comparable(current), [], []
    for i in positions:
        before, after = source.state_through(i - 1), source.state_through(i)
        for path in [op["path"] for op in oplog.diff(before, after)]:
            if not force and not same_at(now, after, path):
                conflicts.append(f"CONFLICT {shown(path, after, before)} changed by {changer(source, i, path)}")
                continue
            set_back(ops, now, path, before)
    return ops, conflicts


def set_back(ops, now, path, before):
    """Add to `ops`, and apply to `now`, the ops giving `path` its value in `before`: a key `before` lacks is deleted,
    with each dict above it `before` lacked too once nothing else is left in it. A dict holding a key the comparison
    leaves out is set key by key, since podium.json still holds those there."""
    found, value = oplog.value_at(before, path)
    held, current = oplog.value_at(now, path)
    if holds_machine_keys(path) and isinstance(current, dict) and (not found or isinstance(value, dict)):
        wanted = value if found else {}
        for k in [*current, *(k for k in wanted if k not in current)]:
            set_back(ops, now, [*path, k], before)
        return
    if found:
        if not (held and oplog.same(current, value)):
            applied(ops, now, {"path": list(path), "op": "=", "value": copy.deepcopy(value)})
        return
    if held:
        applied(ops, now, {"path": list(path), "op": "del"})
    for n in range(len(path) - 1, 0, -1):
        above = path[:n]
        if oplog.value_at(before, above)[0] or holds_machine_keys(above) or oplog.value_at(now, above)[1] != {}:
            return
        applied(ops, now, {"path": list(above), "op": "del"})


def applied(ops, now, op):
    ops.append(op)
    oplog.patch(now, [op])


def same_at(a, b, path):
    (found_a, value_a), (found_b, value_b) = oplog.value_at(a, path), oplog.value_at(b, path)
    return found_a == found_b and oplog.same(value_a, value_b)


def holds_machine_keys(path):
    return any(len(path) < len(kept) and tuple(path) == kept[:len(path)] for kept in logfold.MACHINE_PATHS)


def changer(source, i, path):
    for later in source.lines[i + 1:]:
        if any(touches(op.get("path") or [], path) for op in later.get("ops") or []):
            return ref(later)
    return "an unlogged write"


def touches(a, b):
    n = min(len(a), len(b))
    return oplog.same(list(a[:n]), list(b[:n]))


def shown(path, *states):
    """`path` as people read it, `epics/e/milestones/M4/phase`: an item step by the item's id in the first state
    holding it."""
    parts = []
    for n, step in enumerate(path):
        if not isinstance(step, dict):
            parts.append(str(step))
            continue
        item = next((v for found, v in (oplog.value_at(s, path[:n + 1]) for s in states) if found), None)
        label = item.get("id") if isinstance(item, dict) else None
        parts.append(str(label if label is not None else next(iter(step.values()))))
    return "/".join(parts)
