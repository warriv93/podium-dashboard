"""The planning presses the hosted Podium writes to its artifact's storage: read from a saved `ArtifactData list`,
checked against fixed lists and the run's own milestones and people, and applied with the setters the local server
uses. A record is untrusted: only fields that passed a check are ever printed or written back."""
import json
import os
import re
from dataclasses import dataclass
from typing import Any

from podium_dashboard import commands
from podium_dashboard.commands import PRIORITIES, STATES, Building, Finished
from podium_dashboard.files import NOW, write_atomic
from podium_dashboard.state import Ambiguous, NotFound

MAX_BYTES = 1024 * 1024
MAX_RECORDS = 200
MAX_REF = 64
NO_RECORDS = {"", "No documents matched"}
VIA = "hosted"
ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")
TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})?")
TAKEN = "presses-taken.json"


class Unreadable(Exception):
    pass


@dataclass(frozen=True)
class Press:
    id: str
    kind: Any
    milestone: Any
    to: Any
    at: Any
    updated_at: Any
    handled: bool
    v: Any = None
    shaped: bool = True


def press(r):
    data = r.get("data")
    if not isinstance(data, dict):
        return Press(r["id"], None, None, None, None, r.get("updatedAt"), False, shaped=False)
    return Press(r["id"], data.get("kind"), data.get("milestone"), data.get("to"), data.get("at"), r.get("updatedAt"),
                 bool(data.get("handled")), data.get("v"))


def order(press_):
    u = press_.updated_at
    return (0, u, "") if isinstance(u, (int, float)) and not isinstance(u, bool) else (1, 0, str(u))


def read(path):
    """The presses of an `ArtifactData list` saved to `path` (a JSON list of `{id, data, version, updatedAt}`, or
    `{records: [...]}`, or its empty answer, "No documents matched"), oldest first: every handled one and at most the MAX_RECORDS oldest unhandled ones. A record
    whose id couldn't be written back is left out. Raises Unreadable for a file over MAX_BYTES or no record list."""
    if os.path.getsize(path) > MAX_BYTES:
        raise Unreadable("larger than 1 MiB")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
        if text.strip() in NO_RECORDS:
            return []
        found = json.loads(text)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Unreadable("not an ArtifactData record list")
    if isinstance(found, dict):
        found = found.get("records")
    if not isinstance(found, list):
        raise Unreadable("not an ArtifactData record list")
    kept = sorted((press(r) for r in found if isinstance(r, dict) and isinstance(r.get("id"), str) and ID.fullmatch(r["id"])),
                  key=order)
    room, out = MAX_RECORDS, []
    for x in kept:
        if not x.handled:
            if not room:
                continue
            room -= 1
        out.append(x)
    return out


KINDS = ("priority", "status", "owner")


def choices(p, kind):
    """The values a press of `kind` may set, and the refusal for any other."""
    if kind == "priority":
        return PRIORITIES, "to is not must, should or nice"
    if kind == "status":
        return STATES, f"to is not {', '.join(STATES[:-1])} or {STATES[-1]}"
    people = p.data.get("people") if isinstance(p.data.get("people"), dict) else {}
    return ("", *people), "to is not in this run's people"


def milestone_refusal(p, ref):
    if not isinstance(ref, str) or not 0 < len(ref) <= MAX_REF:
        return f"milestone is not a ref of at most {MAX_REF} characters"
    try:
        p.milestone(ref)
    except NotFound:
        return "no such milestone"
    except Ambiguous:
        return "the milestone ref names several milestones"
    return None


def to_refusal(p, press_):
    allowed, why = choices(p, press_.kind)
    return None if isinstance(press_.to, str) and press_.to in allowed else why


def check(p, press_):
    """Why `press_` is refused, or None when it may be applied."""
    if not press_.shaped:
        return "not a press record"
    if type(press_.v) is not int or press_.v != 1:
        return "v is not 1"
    if press_.kind not in KINDS:
        return "kind is not priority, status or owner"
    return milestone_refusal(p, press_.milestone) or to_refusal(p, press_)


def setter(p, press_):
    if press_.kind == "priority":
        return commands.set_priority(p, press_.milestone, press_.to, via=VIA)
    if press_.kind == "status":
        return commands.set_milestone_state(p, press_.milestone, press_.to, via=VIA)
    return commands.give_milestone(p, press_.milestone, press_.to or None, via=VIA)


def mark(p, press_, state, why=None):
    """`MARK <id> <doc>`: the record to write back, each of its fields that passes its own check and `handled`."""
    kind_ok = press_.kind in KINDS
    fields = {"v": 1, "kind": press_.kind if kind_ok else None,
              "milestone": None if milestone_refusal(p, press_.milestone) else press_.milestone,
              "to": press_.to if kind_ok and not to_refusal(p, press_) else None,
              "at": press_.at if isinstance(press_.at, str) and TIME.fullmatch(press_.at) else None}
    doc = {k: v for k, v in fields.items() if v is not None}
    doc["handled"] = {"state": state, **({"why": why} if why else {}), "at": NOW(), "by": p.me}
    return f"MARK {press_.id} {json.dumps(doc, separators=(',', ':'))}"


def taken_ids(p):
    """The ids this machine handled, each with the MARK line it printed (None from an older list of ids)."""
    try:
        with open(os.path.join(p.dir, TAKEN)) as f:
            found = json.load(f)
    except (OSError, ValueError):
        return {}
    if isinstance(found, list):
        return {x: None for x in found if isinstance(x, str)}
    return {k: v for k, v in found.items() if isinstance(v, str) or v is None} if isinstance(found, dict) else {}


def take(p, taken, press_id, marked):
    taken[press_id] = marked
    write_atomic(os.path.join(p.dir, TAKEN), json.dumps(taken, sort_keys=True))


def apply(p, presses, taken):
    """Apply each press neither handled nor in `taken` that passes `check`, adding its id and MARK to `taken`. Returns
    the output lines: APPLIED, REFUSED or SKIP for each, a MARK after each it handled (again for one in `taken` the db
    still holds unhandled, whose MARK never got written), and the DRAINED count."""
    lines, counts = [], {"applied": 0, "refused": 0, "skipped": 0}
    for x in presses:
        if x.handled or x.id in taken:
            lines.append(f"SKIP {x.id} handled")
            if not x.handled and taken.get(x.id):
                lines.append(taken[x.id])
            counts["skipped"] += 1
            continue
        why = check(p, x)
        if why:
            lines += [f"REFUSED {x.id}: {why}", mark(p, x, "refused", why)]
            counts["refused"] += 1
        else:
            said = f"{x.id} {x.milestone} {x.kind}={x.to}"
            try:
                setter(p, x)
                lines += [f"APPLIED {said}", mark(p, x, "applied")]
                counts["applied"] += 1
            except (Building, Finished, NotFound, Ambiguous) as e:
                why = str(e) if isinstance(e, (Building, Finished)) else milestone_refusal(p, x.milestone) or "no such milestone"
                lines += [f"REFUSED {said}: {why}", mark(p, x, "refused", why)]
                counts["refused"] += 1
        take(p, taken, x.id, lines[-1])
    return lines + ["DRAINED " + " ".join(f"{k}={n}" for k, n in counts.items())]
