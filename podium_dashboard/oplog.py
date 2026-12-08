"""The per-person op log beside podium.json, `log/<person>.jsonl`: one line per write, holding the ops that took
podium.json from what was on disk to what was written, so folding a person's log rebuilds the file.

An op is `{"path": [...], "op": "=" | "del", "value"?}`. A path step is a dict key, or `{"uid": <uid>}` for the item
with that uid in a list of dicts whose uids are all unique strings, else `{"id": <id>}` likewise by id; any other list
that changed is set whole. Every line carries `hlc`, a time above every line on this machine, so lines of several
people fold in one order.
"""
import copy
import json
import os
from datetime import datetime, timedelta, timezone

from podium_dashboard.files import NOW, records, write_atomic

VERSION = 1
RESETS = {"genesis", "snapshot"}
ENVELOPE = {"v", "id", "at", "hlc", "by", "type", "ops", "labels"}
GENESIS = "genesis.json"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MICRO = timedelta(microseconds=1)
DAY = timedelta(days=1)
CLOCK = lambda: datetime.now(timezone.utc)
TAIL = 64 * 1024


class LogSkipped(Exception):
    pass


def same(a, b):
    """Equal as JSON: 1 and True, or 1 and 1.0, differ."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(map(same, a, b))
    return a == b


def item_key(items):
    """`uid` when every item of the list is a dict holding a string `uid`, else `id`."""
    return "uid" if items and all(isinstance(x, dict) and isinstance(x.get("uid"), str) for x in items) else "id"


def ids(items, key=None):
    """The `key` values (default `item_key`'s) of a list of dicts whose values are all unique, else None."""
    key = key or item_key(items)
    found = [x.get(key) if isinstance(x, dict) else None for x in items]
    if any(type(i) not in (str, int) for i in found) or len(set(found)) < len(found):
        return None
    return found


def keeps_order(before, after):
    """Whether `after`'s ids are `before`'s that stay, in their order, then the new ones: what item ops can express."""
    kept = [i for i in after if i in before]
    return kept == [i for i in before if i in after] and after[:len(kept)] == kept


def diff(before, after, path=()):
    """The ops that take `before` to `after`; none for equal subtrees."""
    if same(before, after):
        return []
    if isinstance(before, dict) and isinstance(after, dict):
        ops = []
        for k in before:
            ops += diff(before[k], after[k], (*path, k)) if k in after else [{"path": [*path, k], "op": "del"}]
        return ops + [op for k in after if k not in before for op in added((*path, k), after[k])]
    if isinstance(before, list) and isinstance(after, list):
        key = item_key(before + after)
        old, new = ids(before, key), ids(after, key)
        if old is not None and new is not None and keeps_order(old, new):
            ops = [{"path": [*path, {key: i}], "op": "del"} for i in old if i not in new]
            mine = dict(zip(old, before))
            for i, item in zip(new, after):
                step = {key: i}
                ops += diff(mine[i], item, (*path, step)) if i in mine else [{"path": [*path, step], "op": "=", "value": item}]
            return ops
    return [{"path": list(path), "op": "=", "value": after}]


def added(path, value):
    """The ops that add `value` at `path`: a dict key by key, so two writers adding keys under one new dict keep both."""
    if isinstance(value, dict) and value:
        return diff({}, value, path)
    return [{"path": list(path), "op": "=", "value": value}]


def at(container, step):
    """The index or key `step` names in `container`; an id no item holds is None."""
    if isinstance(step, dict):
        key = "uid" if "uid" in step else "id"
        return next((n for n, x in enumerate(container) if isinstance(x, dict) and x.get(key) == step[key]), None)
    return step


def holder_of(state, steps, make=False):
    """The container `steps` lead to in `state`, else None when one of them names nothing there; `make` adds a dict
    for a key step after the last item step that names nothing."""
    holder = state
    last_item = max((n for n, step in enumerate(steps) if isinstance(step, dict)), default=-1)
    for n, step in enumerate(steps):
        if not isinstance(holder, (dict, list)) or isinstance(holder, list) is not isinstance(step, dict):
            return None
        if make and n > last_item and isinstance(holder, dict) and holder.get(step) is None:
            holder[step] = {}
        key = at(holder, step)
        if key is None or (isinstance(holder, dict) and key not in holder):
            return None
        holder = holder[key]
    return holder if isinstance(holder, (dict, list)) else None


def value_at(state, path):
    """(whether `path` names something in `state`, its value there, else None)."""
    if not path:
        return True, state
    *steps, last = path
    holder = holder_of(state, steps)
    if holder is None or isinstance(holder, list) is not isinstance(last, dict):
        return False, None
    key = at(holder, last)
    if key is None or (isinstance(holder, dict) and key not in holder):
        return False, None
    return True, holder[key]


def patch(state, ops):
    """`state` with `ops` applied in order; it changes `state` in place and returns it. An op under a path `state`
    lacks is skipped, so a log that missed a write still folds and the difference shows as drift, but for a set, which
    adds the dicts its key steps after the last item step need."""
    for op in ops:
        if not op["path"]:
            state = copy.deepcopy(op["value"])
            continue
        *steps, last = op["path"]
        holder = holder_of(state, steps, make=op["op"] == "=")
        if holder is None or isinstance(holder, list) is not isinstance(last, dict):
            continue
        key = at(holder, last)
        if op["op"] == "del":
            if isinstance(holder, dict):
                holder.pop(key, None)
            elif key is not None:
                del holder[key]
        elif key is None:
            holder.append(copy.deepcopy(op["value"]))
        else:
            holder[key] = copy.deepcopy(op["value"])
    return state


def fold(lines):
    """The state a log's lines, in file order, build: from {}, reset by genesis and snapshot, every other line's ops
    applied, whatever its type names. A line of a later version is skipped."""
    state = {}
    for line in lines:
        if line.get("v") != VERSION:
            continue
        if line.get("type") in RESETS:
            state = copy.deepcopy(line.get("state", {}))
        else:
            state = patch(state, line.get("ops", []))
    return state


def micros(text):
    """Integer microseconds since the epoch of an ISO-8601 time, a naive one read as UTC; None when it is none."""
    try:
        t = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ((t if t.tzinfo else t.replace(tzinfo=timezone.utc)) - EPOCH) // MICRO


def stamp(us):
    return (EPOCH + us * MICRO).isoformat(timespec="microseconds")


def key(line):
    """Where a line sits in the run's one order: (microseconds of its `hlc`, else its `at`, its author, its seq)."""
    us = micros(line.get("hlc")) if line.get("hlc") is not None else None
    us = micros(line.get("at")) if us is None else us
    return us or 0, str(line.get("by", "")), seq_of(line) or 0


def seq_of(line):
    _, colon, n = str(line.get("id", "")).rpartition(":")
    return int(n) if colon and n.isdigit() else None


class OpLog:
    def __init__(self, folder):
        self.folder = folder

    def path(self, person):
        if not person or person.startswith(".") or any(sep and sep in person for sep in ("/", "\\", os.sep, os.altsep)):
            raise LogSkipped(f"{person!r} names no file in {self.folder}")
        return os.path.join(self.folder, f"{person}.jsonl")

    def append(self, person, type_, ops, before, **fields):
        """Append one line `{v, id: "<person>:<seq>", at, by, type, ops, …fields}`; raises LogSkipped when the log
        can't be written. A log with no lines yet starts with a `genesis` line holding `before`, and a person's first
        line on a log-synced run with a `joined` line naming its genesis, so the fold takes their lines."""
        genesis = self.genesis()
        if genesis and not self.joined(person, genesis.get("id")):
            self.write(person, "joined", before=before, genesis=genesis.get("id"), ops=[])
        self.write(person, type_, ops=ops, before=before, **fields)

    def joined(self, person, genesis_id):
        return any(x.get("type") == "joined" and x.get("genesis") == genesis_id for x in self.lines(person))

    def snapshot(self, person, state):
        self.write(person, "snapshot", state=state)

    def lines(self, person):
        try:
            with open(self.path(person), "rb") as f:
                return records(f.read())
        except (FileNotFoundError, LogSkipped):
            return []

    def everyone(self):
        """{person: their lines} of every `<person>.jsonl` in the folder."""
        return {n[:-len(".jsonl")]: self.lines(n[:-len(".jsonl")]) for n in sorted(self.logs())}

    def genesis(self):
        """The run's genesis.json record, None when the run has none."""
        try:
            with open(os.path.join(self.folder, GENESIS)) as f:
                found = json.load(f)
        except (OSError, ValueError, RecursionError):
            return None
        return found if isinstance(found, dict) else None

    def write_genesis(self, record):
        os.makedirs(self.folder, exist_ok=True)
        write_atomic(os.path.join(self.folder, GENESIS), json.dumps(record, ensure_ascii=False))

    def clock(self):
        """The highest `key` of the last line of every log in the folder, None when none has one."""
        found = []
        for name in self.logs():
            try:
                with open(os.path.join(self.folder, name), "rb") as f:
                    last = self.last_line(f)
            except OSError:
                continue
            if last is not None:
                found.append(key(last))
        return max(found, default=None)

    def logs(self):
        try:
            return [n for n in os.listdir(self.folder) if n.endswith(".jsonl") and not n.startswith(".")]
        except OSError:
            return []

    def write(self, person, type_, before=None, **body):
        path = self.path(person)
        try:
            os.makedirs(self.folder, exist_ok=True)
            with open(path, "ab+") as f:
                seq, torn = self.tail(f)
                out = b"\n" if torn else b""
                us = self.next_hlc()
                if before is not None and os.fstat(f.fileno()).st_size == 0:
                    out += self.encode(person, 0, "genesis", stamp(us), state=before)
                    us += 1
                f.write(out + self.encode(person, seq + 1, type_, stamp(us), **body))
        except (OSError, TypeError, ValueError, OverflowError) as e:
            raise LogSkipped(str(e)) from e

    def next_hlc(self):
        """Microseconds of now, or one past the highest line on this machine when the clock reads earlier, never more
        than a day ahead of now."""
        highest = self.clock()
        now = (CLOCK() - EPOCH) // MICRO
        return now if highest is None else max(now, min(highest[0] + 1, now + DAY // MICRO))

    @staticmethod
    def encode(person, seq, type_, hlc, **body):
        line = {"v": VERSION, "id": f"{person}:{seq}", "at": NOW(), "hlc": hlc, "by": person, "type": type_, **body}
        return json.dumps(line, ensure_ascii=False).encode() + b"\n"

    @staticmethod
    def tail(f):
        """(seq of the last parseable line, whether the file ends mid-line)."""
        last = OpLog.last_line(f)
        end = f.seek(0, os.SEEK_END)
        f.seek(max(0, end - 1))
        torn = end > 0 and f.read(1) != b"\n"
        return (seq_of(last) if last is not None else 0), torn

    @staticmethod
    def last_line(f):
        """The last parseable line holding a seq, None when none does, reading back from the end only as far as it."""
        end = f.seek(0, os.SEEK_END)
        size = TAIL
        while True:
            start = max(0, end - size)
            f.seek(start)
            chunk = f.read(end - start)
            whole = chunk if start == 0 else chunk.partition(b"\n")[2]
            found = [r for r in records(whole) if seq_of(r) is not None]
            if found or start == 0:
                return found[-1] if found else None
            size *= 4
