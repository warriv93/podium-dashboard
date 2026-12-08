"""`podium history [<N>]` lists the op log's last lines; `podium replay --until <ref|time>` shows the run's state at
one of them, copies it out as a run of its own, or sets the run back to it with one `restored` line."""
import os
import sys

from podium_dashboard import logfold, rewind, sync
from podium_dashboard.files import dump
from podium_dashboard.fold import SHOWN
from podium_dashboard.undo import number, refusing, written

USAGE = "replay --until <ref|time> [--out <dir> | --restore [--force]]"
HISTORY_USAGE = "history [<N>]"
HISTORY = 20


def parsed(args):
    """(until, out, restore, force) of the arguments; exits with the usage on any other shape."""
    options, flags, rest = {}, set(), list(args)
    while rest:
        word = rest.pop(0)
        if word in ("--until", "--out") and rest and not rest[0].startswith("--") and word not in options:
            options[word] = rest.pop(0)
        elif word in ("--restore", "--force") and word not in flags:
            flags.add(word)
        else:
            sys.exit(USAGE)
    restore, force = "--restore" in flags, "--force" in flags
    if "--until" not in options or ("--out" in options and restore) or (force and not restore):
        sys.exit(USAGE)
    return options["--until"], options.get("--out"), restore, force


def cmd_replay(p, args):
    """replay --until <ref|time> [--out <dir> | --restore [--force]]: the paths differing at that point; writes
    nothing in the run."""
    until, out, restore, force = parsed(args)
    if restore:
        return restored(p, until, force)
    with p.locked():
        p.load()
        state, line = refusing(rewind.state_at, rewind.source_of(p), until)
    print(f"AT {rewind.ref(line)} {line.get('at') or '-'}")
    if out:
        extension = (p.data.get("orchestrator") or {}).get("extension")
        if extension is not None and isinstance(state.get("orchestrator"), dict):
            state = {**state, "orchestrator": {**state["orchestrator"], "extension": extension}}
        return copied(state, out)
    paths = rewind.changed(logfold.comparable(p.data), state)
    for path in paths[:SHOWN]:
        print(f"DIFF {path}")
    print(f"{len(paths)} paths differ")


def copied(state, folder):
    """Write `state` as `<folder>/podium/podium.json` with no `sync` block and no log, in a `podium` folder it makes
    itself, so nothing already there is overwritten or folded in."""
    run = os.path.join(folder, "podium")
    os.makedirs(folder, exist_ok=True)
    try:
        os.mkdir(run)
    except FileExistsError:
        sys.exit(f"EXISTS {run}")
    target = os.path.join(run, "podium.json")
    with open(target, "xb") as f:
        f.write(dump({k: v for k, v in state.items() if k != "sync"}))
    print(f"WROTE {target}")


def restored(p, until, force):
    if p.synced():
        sync.pull(p)
    with p.locked():
        p.load()
        plan = refusing(rewind.restore, rewind.source_of(p), until, p.me, p.data, force=force)
        shown = rewind.ref(plan.at)
        written(p, plan, f"restored the run to {shown} over your", "restored", f"restore {shown}", {"until": shown},
                {"until": rewind.reference(plan.at), "over": plan.reverts})
    print(f"RESTORED {shown}")


def cmd_history(p, args):
    """history [<N>]: the last N op log lines (default 20), oldest first, each with the paths it changed."""
    if len(args) > 1 or (args and not (number(args[0]) and int(args[0]) > 0)):
        sys.exit(HISTORY_USAGE)
    for e in rewind.entries(rewind.source_of(p), int(args[0]) if args else HISTORY):
        taken = f" reverted by {e.reverted_by}" if e.reverted_by else ""
        print(" ".join([e.ref, *(str(x or "-") for x in (e.at, e.by, e.type)), *e.paths]) + taken)
