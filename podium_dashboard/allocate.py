"""Hand out milestone ids: `add` appends a milestone to an epic with the next free id, so no agent picks one."""
import re
import sys

from podium_dashboard import sync
from podium_dashboard.state import next_id, parse_value

USAGE = "add <epic> '<json>' [--prefix R]"


def add_milestone(p, epic_id, record, prefix="M"):
    """Append `record` to epic `epic_id` under the next free id with `prefix`, pulling first when the run syncs, with
    an `added` event, and save. Returns the id."""
    if "id" in record:
        sys.exit(f"the milestone JSON carries an id ({record['id']!r}): add hands one out")
    sync.pull(p)
    with p.locked():
        p.refresh()
        epic = next((e for e in p.epics() if e.get("id") == epic_id), None)
        if not epic:
            sys.exit(f"no epic {epic_id!r}")
        mid = next_id(p.data, prefix)
        epic.setdefault("milestones", []).append({"id": mid, **record})
        p.event("added", mid, epic=epic_id)
        p.change("milestone-added", milestone=mid, epic=epic_id)
        p.save()
    return mid


def cmd_add(p, args):
    """add <epic> '<json>' [--prefix R]: prints the new milestone's id."""
    prefix = args[3] if len(args) == 4 and args[2] == "--prefix" else "M"
    if len(args) not in (2, 4) or args[2:3] not in ([], ["--prefix"]) or not re.fullmatch("[A-Za-z]+", prefix):
        sys.exit(USAGE)
    record = parse_value(args[1])
    if not isinstance(record, dict):
        sys.exit(f"expected the milestone as a JSON object, got {args[1][:60]!r}")
    print(add_milestone(p, args[0], record, prefix))
