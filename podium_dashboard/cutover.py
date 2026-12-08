"""A run that synced podium.json becomes log-synced when asked (`podium sync cutover`), and every other machine joins it."""
import hashlib
import json
import os
import secrets
from collections import Counter

from podium_dashboard.files import dump, write_atomic
from podium_dashboard.logfold import comparable, fold_run
from podium_dashboard.oplog import GENESIS, VERSION, diff, stamp
from podium_dashboard.state import with_uids

LEGACY_SUFFIX = ".before-log-sync"


def start(p, sha):
    """Make the run log-synced from the state the merge with the remote's commit `sha` left."""
    with p.locked():
        here = with_uids(p.read(), by_place())
        state = comparable(here)
        genesis = {"v": VERSION, "id": state_id(state), "hlc": stamp(p.oplog.next_hlc()), "by": p.me, "from": sha,
                   "state": state}
        p.oplog.write_genesis(genesis)
        write_atomic(p.path, dump(here))
        set_aside_legacy_log(p)
        p.oplog.write(p.me, "joined", genesis=genesis["id"], ops=[])


def join(p, genesis):
    """Join the log-synced run the ref's `genesis` starts, this machine's unsaved changes as one line."""
    with p.locked():
        here = with_uids(p.read(), lambda epic, m: secrets.token_hex(6))
        folded = fold_run(genesis, p.oplog.everyone()).state
        p.oplog.write_genesis(genesis)
        write_atomic(p.path, dump(here))
        set_aside_legacy_log(p)
        p.oplog.write(p.me, "joined", genesis=genesis["id"], ops=diff(comparable(folded), comparable(here)))


def rejoin(p, genesis):
    """Join again after the ref's `genesis` replaced the one this machine started: the run is legacy again, so the
    sync merges the ref's podium.json and then joins `genesis` with what this machine changed."""
    drop_genesis(p)


def leave(p):
    """Sync the legacy way again: drop the run's genesis; the log stays this machine's own."""
    drop_genesis(p)


def set_aside_legacy_log(p):
    """Keep a log this machine wrote before log sync on this machine only: it holds the machine's own sync keys."""
    own = p.oplog.path(p.me)
    if os.path.exists(own) and not any(x.get("type") == "joined" for x in p.oplog.lines(p.me)):
        os.replace(own, own + LEGACY_SUFFIX)


def drop_genesis(p):
    with p.locked():
        os.remove(os.path.join(p.oplog.folder, GENESIS))


def by_place():
    """A uid maker giving a milestone `<epic>/<id>`, `#2` on for a repeat, so two machines cutting over one state
    give its milestones the same uids."""
    seen = Counter()

    def make(epic, m):
        place = f"{epic}/{m.get('id')}"
        seen[place] += 1
        return place if seen[place] == 1 else f"{place}#{seen[place]}"
    return make


def state_id(state):
    canonical = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]

