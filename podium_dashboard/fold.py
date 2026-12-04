"""Whether folding this person's op log rebuilds podium.json, and the snapshot that makes it so again."""
import time
from dataclasses import dataclass
from typing import List, Optional

from podium_dashboard import oplog

SHOWN = 20


@dataclass(frozen=True)
class FoldReport:
    events: int
    ms: int
    drift: Optional[List[list]]


def check(p):
    """FoldReport(events, ms, drift): the lines folded, how long it took, and the first paths where the fold and
    podium.json differ; drift is None when this person has no log."""
    started = time.perf_counter()
    lines = p.oplog.lines(p.me)
    folded = oplog.fold(lines)
    ms = round((time.perf_counter() - started) * 1000)
    if not lines:
        return FoldReport(0, ms, None)
    return FoldReport(len(lines), ms, [op["path"] for op in oplog.diff(folded, p.read())[:SHOWN]])


def heal(p):
    """Append a snapshot of podium.json to this person's log, so it folds to the file again; returns the FIXED line."""
    p.oplog.snapshot(p.me, p.read())
    return "FIXED fold snapshot"
