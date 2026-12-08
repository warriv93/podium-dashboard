"""Writes an older client made to podium.json on a log-synced ref become lines of the log."""
import json
import sys

from podium_dashboard.files import comparable
from podium_dashboard.logsync import podium_rel
from podium_dashboard.oplog import LogSkipped, diff
from podium_dashboard.state import with_uids

TRAILER = "Podium-Log: 1"


def absorb(p, g, tip):
    """Log what each commit up to `tip` that a client writing only podium.json made, and this machine has not yet
    seen, changed in it: one `absorbed` line per commit, whichever machine absorbs it."""
    for sha in unseen(g, tip):
        if already_absorbed(p, sha):
            continue
        ops = changed(p, g, sha)
        if ops:
            try:
                p.oplog.append(p.me, "absorbed", ops, None, sha=sha)
            except LogSkipped as e:
                print(f"LOG SKIPPED {e}", file=sys.stderr)


def unseen(g, tip):
    """The commits up to `tip`, oldest first, past this machine's own sync ref (else past the newest commit a
    log-synced machine made) that no log-synced machine built on: one that did absorbed them first."""
    if not tip:
        return []
    local = g.rev(g.ref + "^{commit}")
    if local:
        built_on = [sha for sha in g.out("rev-list", tip, f"^{local}").split() if logged(g, sha)] + [local]
    else:
        built_on = next(([sha] for sha in g.out("rev-list", "--topo-order", tip).split() if logged(g, sha)), [])
    if not built_on:
        return []
    return g.out("rev-list", "--reverse", "--topo-order", tip, *(f"^{sha}" for sha in built_on)).split()


def logged(g, sha):
    """Whether a log-synced machine made commit `sha`: its message ends on the trailer."""
    return g.out("log", "-1", "--format=%(trailers:key=Podium-Log,valueonly)", sha).strip() == "1"


def changed(p, g, sha):
    """The ops commit `sha` made to podium.json, against the parent a log-synced machine made when it merged one, so
    a merge brings only what the older client had. A milestone without a uid gets one from its place, the same on
    every machine."""
    parents = g.out("rev-list", "--parents", "-n1", sha).split()[1:]
    base = next((x for x in parents if logged(g, x)), parents[0] if parents else None)
    return diff(state_at(p, g, base) if base else {}, state_at(p, g, sha))


def state_at(p, g, commit):
    data = blob_json(g, commit, podium_rel(p))
    data = data if isinstance(data, dict) else {}
    return comparable(with_uids(data, lambda epic, m: f"older/{epic}/{m.get('id')}"))


def already_absorbed(p, sha):
    return any(line.get("type") == "absorbed" and line.get("sha") == sha
               for lines in p.oplog.everyone().values() for line in lines)


def blob_json(g, commit, rel):
    sha = g.rev(f"{commit}:{rel}")
    try:
        return json.loads(g.cat(sha)) if sha else None
    except (ValueError, RecursionError):
        return None
