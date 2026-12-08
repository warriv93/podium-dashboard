"""Repair a milestone record by command: `renumber` gives it a free id and `rm` takes it out of the run, each
rewriting every place in podium.json that names it. Neither syncs nor prompts: `doctor --fix` and the sync heal call
them too."""
import glob
import json
import os
import re
import sys
from dataclasses import dataclass

from podium_dashboard.files import write_atomic
from podium_dashboard.state import (find_milestone, homed_milestones, milestone_homes, next_id, prefix_of, ref_of,
                                    split_ref, tell, valid_id)


class Refused(Exception):
    """Why a renumber or rm changed nothing, as one line."""


@dataclass(frozen=True)
class Removed:
    id: str
    epic: str
    stripped: list


@dataclass(frozen=True)
class Renumbered:
    old: str
    new: str
    epic: str
    moved: list


def listed(obj, key):
    found = obj.get(key) if isinstance(obj, dict) else None
    return found if isinstance(found, list) else []


def mentions(data):
    """[(path, holder, field, value)]: each place in a podium.json's data holding a milestone ref, as `<id>` or
    `<id>@<epic>`. `path` is the keys from the top down to it; `holder` the record holding it: `active`,
    `people.<name>`, a milestone's ref or a decision's id; `field` the key naming what it is."""
    named = lambda value: isinstance(value, str)
    found = []
    if isinstance(data.get("active"), dict) and named(data["active"].get("milestone")):
        found.append((("active", "milestone"), "active", "active", data["active"]["milestone"]))
    people = data.get("people") if isinstance(data.get("people"), dict) else {}
    for name, person in people.items():
        active = person.get("active") if isinstance(person, dict) else None
        if isinstance(active, dict) and named(active.get("milestone")):
            found.append((("people", name, "active", "milestone"), f"people.{name}", "active", active["milestone"]))
    for i, e in enumerate(listed(data, "epics")):
        for j, m in enumerate(listed(e, "milestones")):
            if not isinstance(m, dict):
                continue
            at, holder = ("epics", i, "milestones", j), ref_of(data, m)
            found += [((*at, "deps", k), holder, "deps", x) for k, x in enumerate(listed(m, "deps")) if named(x)]
            found += [((*at, "waitsFor", k, "milestone"), holder, "waitsFor", w["milestone"])
                      for k, w in enumerate(listed(m, "waitsFor")) if isinstance(w, dict) and named(w.get("milestone"))]
            if named(m.get("movedTo")):
                found.append(((*at, "movedTo"), holder, "movedTo", m["movedTo"]))
            found += [((*at, "includes", k), holder, "includes", x) for k, x in enumerate(listed(m, "includes")) if named(x)]
    for i, d in enumerate(listed(data, "decisions")):
        found += [(("decisions", i, "affects", k), str(d.get("id")), "affects", x)
                  for k, x in enumerate(listed(d, "affects")) if named(x)]
    return found


def references(data, mid):
    """[(path, holder)]: each place in a podium.json's data naming milestone `mid`."""
    return [(path, holder) for path, holder, _, value in mentions(data) if split_ref(value)[0] == mid]


def live(p, m, force=False):
    """Why milestone `m` must not move or go, or None: a `repos/<id>/` checkout in the run dir, or a story's progress
    file, which `force` passes once the milestone is done."""
    repos = os.path.join(p.root, "repos")
    for name in sorted(os.listdir(repos)) if os.path.isdir(repos) else []:
        if name in (m["id"], m["id"].lower()) and os.path.isdir(os.path.join(repos, name)):
            return f"{m['id']} has a checkout at repos/{name}/"
    progress = sorted(glob.glob(os.path.join(p.dir, "stories", glob.escape(m["id"]), "*.progress")))
    if progress and not (force and m.get("status") == "done"):
        return f"{m['id']} has a story in progress: {os.path.relpath(progress[0], p.root)}"
    return None


RUN_DOC = r"(.+-){id}(\.md|\.html|\.logs)"
RUN_DOC_FOLDERS = ("spec", "mock")


def id_named_files(p, mid, new):
    """[(src, dst)]: the files and folders carrying milestone id `mid` that a renumber to `new` moves: its stories
    folder, and the run dir's documents whose name holds the id, lowercase, as a whole segment."""
    pairs = [(os.path.join(p.dir, "stories", mid), os.path.join(p.dir, "stories", new))]
    pairs += [(os.path.join(p.root, d, mid.lower()), os.path.join(p.root, d, new.lower())) for d in RUN_DOC_FOLDERS]
    named = re.compile(RUN_DOC.format(id=re.escape(mid.lower())))
    for name in sorted(os.listdir(p.root)):
        found = named.fullmatch(name)
        if found:
            pairs.append((os.path.join(p.root, name), os.path.join(p.root, f"{found[1]}{new.lower()}{found[2]}")))
    return [(src, dst) for src, dst in pairs if os.path.lexists(src)]


def located(p, ref):
    """(epic id, milestone) `ref` names."""
    m = find_milestone(p.data, ref)
    return next(e for e, x in homed_milestones(p.data) if x is m), m


def holder_epic(data, path):
    """The epic a reference at `path` is written from, when it has one: its milestone's, or the active one's."""
    if path[0] == "epics":
        return str(data["epics"][path[1]].get("id"))
    if path[0] in ("active", "people"):
        return dig(data, path[:-1]).get("epic")
    return None


def naming(data, epic, mid):
    """`references` to the milestone `mid` of `epic`: those naming its epic, and a bare id that is unique or written
    from inside that epic."""
    unique = sum(1 for _, m in homed_milestones(data) if m.get("id") == mid) == 1
    names = lambda path, named: named == epic or (named is None and (unique or holder_epic(data, path) == epic))
    return [(path, holder) for path, holder in references(data, mid) if names(path, split_ref(dig(data, path))[1])]


def dig(data, path):
    for key in path:
        data = data[key]
    return data


def moved_path(p, value, moves):
    """`value`, a path podium.json holds, pointing into the moved files' new places; None when it points at none."""
    for base in (p.root, p.repo):
        full = os.path.normpath(os.path.join(base, value))
        for src, dst in moves:
            if full == src or full.startswith(src + os.sep):
                return os.path.relpath(dst + full[len(src):], base)
    return None


PATH_KEYS = ("path", "brief", "spec", "archive")


def repoint(p, node, moves):
    """Rewrite each path under a PATH_KEYS key below `node` that points at a moved file."""
    items = node.items() if isinstance(node, dict) else enumerate(node) if isinstance(node, list) else ()
    for key, value in items:
        if key in PATH_KEYS and isinstance(value, str) and "://" not in value:
            node[key] = moved_path(p, value, moves) or value
        else:
            repoint(p, value, moves)


def story_ids(data, mid, epic):
    return {s.get("id") for e, m in homed_milestones(data) if m.get("id") == mid and e == epic
            for s in listed(m, "stories") if isinstance(s, dict)}


def rekey_handoffs(p, old, new, epic, homes):
    """Point handoffs.json's keys for milestone `old` of `epic` at `new`: its `<old>@<epic>/` keys, and the bare
    `<old>/<story>` ones naming a story only it holds. A namesake left holding `old` alone gets its `@<epic>` keys
    bare."""
    path = os.path.join(p.dir, "handoffs.json")
    try:
        with open(path) as f:
            handoffs = json.load(f)
    except (OSError, ValueError):
        return
    if not isinstance(handoffs, dict):
        return
    others = [e for e in homes if e != epic]
    theirs = set().union(*(story_ids(p.data, old, e) for e in others))
    bare = (f"{old}@{others[0]}/",) if len(others) == 1 else ()

    def rekeyed(key):
        if key.startswith(f"{old}@{epic}/"):
            return f"{new}/{key.rsplit('/', 1)[1]}"
        if key.startswith(f"{old}/") and key[len(old) + 1:] not in theirs:
            return f"{new}/{key[len(old) + 1:]}"
        hit = next((k for k in bare if key.startswith(k)), None)
        return f"{old}/{key[len(hit):]}" if hit else key
    moved = {rekeyed(k): v for k, v in handoffs.items()}
    if list(moved) != list(handoffs):
        write_atomic(path, json.dumps(moved, indent=2, ensure_ascii=False) + "\n")


def free_id(p, new, prefix):
    if new is None:
        return next_id(p.data, prefix)
    if not valid_id(new):
        raise Refused(f"{new!r} is no milestone id")
    if any(m.get("id") == new for _, m in homed_milestones(p.data)):
        raise Refused(f"{new} is taken")
    return new


def renumber(p, ref, new=None, reason=None, force=False):
    """Give the milestone `ref` names the id `new`, else the next free one, moving its files and rewriting every
    reference to it; the caller saves. Raises Refused and changes nothing when it may not."""
    return renumber_milestone(p, *located(p, ref), new, reason, force)


def renumber_milestone(p, epic, m, new=None, reason=None, force=False):
    """`renumber` of milestone `m` of `epic`."""
    old = m["id"]
    if not valid_id(old):
        raise Refused(f"{old!r} is no milestone id: fix it by hand")
    new = free_id(p, new, prefix_of(old))
    why = live(p, m, force)
    if why:
        raise Refused(why)
    moves = id_named_files(p, old, new)
    taken = [dst for _, dst in moves if os.path.lexists(dst)]
    if taken:
        raise Refused(f"{os.path.relpath(taken[0], p.root)} is in the way")
    refs, homes = naming(p.data, epic, old), milestone_homes(p.data).get(old, [])
    rekey_handoffs(p, old, new, epic, homes)
    for src, dst in moves:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.rename(src, dst)
    for path, _ in refs:
        dig(p.data, path[:-1])[path[-1]] = new
    m["id"] = new
    repoint(p, p.data, moves)
    moved = [[os.path.relpath(src, p.root), os.path.relpath(dst, p.root)] for src, dst in moves]
    p.event("renumbered", **{"from": old, "to": new, "epic": epic, "moved": moved}, **({"reason": reason} if reason else {}))
    p.change("renumbered", **{"from": old, "to": new, "epic": epic, "moved": moved})
    return Renumbered(old, new, epic, moved)


REFERENCE_LISTS = ("deps", "waitsFor", "includes", "affects")


def strip(data, path):
    """Take the reference at `path` out: the entry of a reference list holding it, else its key."""
    at = next((i for i in (len(path) - 1, len(path) - 2) if isinstance(path[i], int) and path[i - 1] in REFERENCE_LISTS),
              len(path) - 1)
    del dig(data, path[:at])[path[at]]


def remove(p, ref, force=False):
    """Take the milestone `ref` names out of the run; `force` strips the references to it. Returns Removed.
    Raises Refused and changes nothing when it may not."""
    epic, m = located(p, ref)
    why = live(p, m, force)
    if why:
        raise Refused(why)
    refs = naming(p.data, epic, m["id"])
    if refs and not force:
        raise Refused(f"{m['id']} is referenced by {', '.join(dict.fromkeys(h for _, h in refs))}: --force strips them")
    for path, _ in sorted(refs, key=lambda r: [str(x).zfill(9) if isinstance(x, int) else x for x in r[0]], reverse=True):
        strip(p.data, path)
    milestones = next(e for e in p.epics() if str(e.get("id")) == epic)["milestones"]
    milestones[:] = [x for x in milestones if x is not m]
    p.event("removed", m["id"], epic=epic)
    p.change("removed", milestone=m["id"], epic=epic)
    return Removed(m["id"], epic, [h for _, h in refs])


def parsed(args, usage, most):
    rest = [a for a in args if a != "--force"]
    if not 1 <= len(rest) <= most or any(a.startswith("--") for a in rest):
        sys.exit(usage)
    return rest, "--force" in args


def cmd_renumber(p, args):
    """renumber <ref> [<new id>] [--force]: RENUMBERED <old>@<epic> -> <new> (<n> files)."""
    rest, force = parsed(args, "renumber <milestone> [<new id>] [--force]", 2)
    try:
        done = renumber(p, rest[0], rest[1] if len(rest) > 1 else None, force=force)
    except Refused as e:
        sys.exit(f"podium: {e}")
    p.save()
    print(f"RENUMBERED {done.old}@{done.epic} -> {done.new} ({len(done.moved)} files)")


def cmd_rm(p, args):
    """rm <ref> [--force]: REMOVED <id>@<epic>."""
    rest, force = parsed(args, "rm <milestone> [--force]", 1)
    try:
        done = remove(p, rest[0], force)
    except Refused as e:
        sys.exit(f"podium: {e}")
    p.save()
    print(f"REMOVED {done.id}@{done.epic}")


def follow(p, relabels):
    """Renumber each milestone this person added that the fold gave a new label, and tell its owner who kept the old
    one; saves. Raises Refused, moving nothing, while any of them is live. Returns [Renumbered]."""
    held = {m.get("uid"): (epic, m) for epic, m in homed_milestones(p.data)}
    mine = [(r, *held[r.uid]) for r in relabels if r.adder == p.me and r.uid in held]
    for r, epic, m in mine:
        why = live(p, m, force=m.get("status") == "done")
        if why:
            raise Refused(f"{r.old} clashes with {r.keeper}'s {r.old} but {why}: run podium renumber {m['id']}@{epic}"
                          " once it is free")
    done = []
    for r, epic, m in mine:
        done.append(renumber_milestone(p, epic, m, r.new, reason="sync", force=True))
        tell(p.data, m.get("owner") or p.me, f"{r.old} is now {r.new}: {r.keeper} added {r.old} first")
    if done:
        p.save()
    return done
