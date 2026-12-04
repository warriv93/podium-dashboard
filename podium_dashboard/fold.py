"""Whether folding this person's op log rebuilds podium.json, and the snapshot that makes it so again."""
from dataclasses import dataclass
from typing import List, Optional


@dataclass(frozen=True)
class FoldReport:
    events: int
    ms: int
    drift: Optional[List[list]]


def check(p):
    """FoldReport(events, ms, drift): the lines folded, how long it took, and the first paths where the fold and
    podium.json differ; drift is None when this person has no log."""
    raise NotImplementedError


def heal(p):
    """Append a snapshot of podium.json to this person's log, so it folds to the file again; returns the FIXED line."""
    raise NotImplementedError
