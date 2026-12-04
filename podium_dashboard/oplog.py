"""The per-person op log beside podium.json, `log/<person>.jsonl`: one line per write, holding the ops that took
podium.json from what was on disk to what was written, so folding a person's log rebuilds the file.

An op is `{"path": [...], "op": "=" | "del", "value"?}`. A path step is a dict key, or `{"id": <id>}` for the item
with that id in a list of dicts whose ids are all unique; any other list that changed is set whole.
"""
import copy
import json
import os

from podium_dashboard.files import NOW, records

VERSION = 1
RESETS = {"genesis", "snapshot"}
ENVELOPE = {"v", "id", "at", "by", "type", "ops"}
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


def ids(items):
    """The ids of a list of dicts whose ids are all unique, else None."""
    found = [x.get("id") if isinstance(x, dict) else None for x in items]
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
        return ops + [{"path": [*path, k], "op": "=", "value": after[k]} for k in after if k not in before]
    if isinstance(before, list) and isinstance(after, list):
        old, new = ids(before), ids(after)
        if old is not None and new is not None and keeps_order(old, new):
            ops = [{"path": [*path, {"id": i}], "op": "del"} for i in old if i not in new]
            mine = dict(zip(old, before))
            for i, item in zip(new, after):
                ops += diff(mine[i], item, (*path, {"id": i})) if i in mine else [{"path": [*path, {"id": i}], "op": "=", "value": item}]
            return ops
    return [{"path": list(path), "op": "=", "value": after}]


def at(container, step):
    """The index or key `step` names in `container`; an id no item holds is None."""
    if isinstance(step, dict):
        return next((n for n, x in enumerate(container) if isinstance(x, dict) and x.get("id") == step["id"]), None)
    return step


def holder_of(state, steps):
    """The container `steps` lead to in `state`, else None when one of them names nothing there."""
    holder = state
    for step in steps:
        if not isinstance(holder, (dict, list)) or isinstance(holder, list) is not isinstance(step, dict):
            return None
        key = at(holder, step)
        if key is None or (isinstance(holder, dict) and key not in holder):
            return None
        holder = holder[key]
    return holder if isinstance(holder, (dict, list)) else None


def patch(state, ops):
    """`state` with `ops` applied in order; it changes `state` in place and returns it. An op under a path `state`
    lacks is skipped, so a log that missed a write still folds and the difference shows as drift."""
    for op in ops:
        if not op["path"]:
            state = copy.deepcopy(op["value"])
            continue
        *steps, last = op["path"]
        holder = holder_of(state, steps)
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
        can't be written. A log with no lines yet starts with a `genesis` line holding `before`."""
        self.write(person, type_, ops=ops, genesis=before, **fields)

    def snapshot(self, person, state):
        self.write(person, "snapshot", state=state)

    def lines(self, person):
        try:
            with open(self.path(person), "rb") as f:
                return records(f.read())
        except (FileNotFoundError, LogSkipped):
            return []

    def write(self, person, type_, genesis=None, **body):
        path = self.path(person)
        try:
            os.makedirs(self.folder, exist_ok=True)
            with open(path, "ab+") as f:
                seq, torn = self.tail(f)
                out = b"\n" if torn else b""
                if genesis is not None and os.fstat(f.fileno()).st_size == 0:
                    out += self.encode(person, 0, "genesis", state=genesis)
                f.write(out + self.encode(person, seq + 1, type_, **body))
        except (OSError, TypeError, ValueError) as e:
            raise LogSkipped(str(e)) from e

    @staticmethod
    def encode(person, seq, type_, **body):
        line = {"v": VERSION, "id": f"{person}:{seq}", "at": NOW(), "by": person, "type": type_, **body}
        return json.dumps(line, ensure_ascii=False).encode() + b"\n"

    @staticmethod
    def tail(f):
        """(seq of the last parseable line, whether the file ends mid-line), reading back from the end only as far as
        that line."""
        end = f.seek(0, os.SEEK_END)
        f.seek(max(0, end - 1))
        torn = end > 0 and f.read(1) != b"\n"
        size = TAIL
        while True:
            start = max(0, end - size)
            f.seek(start)
            chunk = f.read(end - start)
            whole = chunk if start == 0 else chunk.partition(b"\n")[2]
            seqs = [s for s in map(seq_of, records(whole)) if s is not None]
            if seqs or start == 0:
                return (seqs[-1] if seqs else 0), torn
            size *= 4
