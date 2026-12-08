"""`podium undo [<N> | <ref>...] [--force]`: take back my last change, my last N, or the named lines, with one
`reverted` line of compensating ops."""
import sys

from podium_dashboard import commands, oplog, rewind, sync
from podium_dashboard.state import tell

USAGE = "undo [<N> | <ref>...] [--force]"


def parsed(args):
    """(count, refs, force) of the arguments; exits with the usage on any other shape."""
    force, rest = "--force" in args, [a for a in args if a != "--force"]
    if any(a.startswith("--") for a in rest):
        sys.exit(USAGE)
    if len(rest) == 1 and number(rest[0]):
        if int(rest[0]) < 1:
            sys.exit(USAGE)
        return int(rest[0]), None, force
    if any(number(a) for a in rest):
        sys.exit(USAGE)
    return None, rest or None, force


def number(text):
    return text.isascii() and text.isdecimal()


def refusing(rewinding, *args, **kwargs):
    """What `rewinding` returns; when it refuses, every reason on stderr and exit 1."""
    try:
        return rewinding(*args, **kwargs)
    except rewind.Refused as e:
        print("\n".join(e.lines), file=sys.stderr)
        sys.exit(1)


def written(p, plan, what, type_, message, event, change):
    """Apply `plan` to the loaded run, tell each other person whose lines it takes back (`<me> <what> <their refs>`)
    and save it as one `type_` line; its event is appended only once the save went through."""
    oplog.patch(p.data, plan.ops)
    for author, refs in plan.authors.items():
        tell(p.data, author, f"{p.me} {what} {', '.join(refs)}")
    p.held = []
    p.event(type_, **event, **({"authors": sorted(plan.authors)} if plan.authors else {}))
    p.change(type_, **change)
    commands.saved(p, message)
    p.release()


def cmd_undo(p, args):
    """undo [<N> | <ref>...] [--force]: REVERTED <ref> per line taken back."""
    count, refs, force = parsed(args)
    if p.synced():
        sync.pull(p)
    with p.locked():
        p.load()
        plan = refusing(rewind.undo, rewind.source_of(p), p.me, p.data, count=count, refs=refs, force=force)
        shown = [rewind.ref(r) for r in plan.reverts]
        written(p, plan, "undid your", "reverted", f"undo {' '.join(shown)}", {"refs": shown},
                {"reverts": plan.reverts})
    for r in shown:
        print(f"REVERTED {r}")
