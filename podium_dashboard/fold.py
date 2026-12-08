"""Whether folding the op log rebuilds podium.json, and the line that makes it so again: this person's log alone in a
run that isn't log-synced, everyone's in one that is."""
import time
from dataclasses import dataclass
from typing import List, Optional

from podium_dashboard import logfold, logsync, oplog

SHOWN = 20


@dataclass(frozen=True)
class FoldReport:
    events: int
    ms: int
    drift: Optional[List[list]]


def check(p):
    """FoldReport(events, ms, drift): the lines folded, how long it took, and the first paths where the fold and
    podium.json differ; drift is None when this person has no log in a run that isn't log-synced."""
    if p.log_synced():
        return check_everyone(p)
    with p.locked():
        started = time.perf_counter()
        lines = p.oplog.lines(p.me)
        folded = oplog.fold(lines)
        ms = round((time.perf_counter() - started) * 1000)
        on_disk = p.read()
    if not lines:
        return FoldReport(0, ms, None)
    return FoldReport(len(lines), ms, [op["path"] for op in oplog.diff(folded, on_disk)[:SHOWN]])


def folded_everyone(p):
    """(the fold of every log, podium.json), both as `comparable` states."""
    folded = logsync.fold(p)
    return folded, logfold.comparable(folded.state), logfold.comparable(p.read())


def check_everyone(p):
    with p.locked():
        started = time.perf_counter()
        folded, state, on_disk = folded_everyone(p)
        ms = round((time.perf_counter() - started) * 1000)
    return FoldReport(folded.lines, ms, [op["path"] for op in oplog.diff(state, on_disk)[:SHOWN]])


def heal_everyone(p):
    try:
        with p.locked():
            _, state, on_disk = folded_everyone(p)
            p.oplog.append(p.me, "healed", oplog.diff(state, on_disk), on_disk)
    except oplog.LogSkipped as e:
        return f"LEFT fold healed: LOG SKIPPED {e}"
    return "FIXED fold healed"


def heal(p):
    """Append to this person's log what makes it fold to the file again: one `healed` line in a log-synced run,
    else a snapshot of podium.json; returns the FIXED line, or a LEFT line when the log can't be written."""
    if p.log_synced():
        return heal_everyone(p)
    try:
        with p.locked():
            p.oplog.snapshot(p.me, p.read())
    except oplog.LogSkipped as e:
        return f"LEFT fold snapshot: LOG SKIPPED {e}"
    return "FIXED fold snapshot"
