"""Repair a milestone record by command: `renumber` gives it a free id and `rm` takes it out of the run, each
rewriting every place in podium.json that names it. Neither syncs nor prompts: `doctor --fix` and the sync heal call
them too."""
from dataclasses import dataclass

from podium_dashboard.state import ref_of, split_ref


class Refused(Exception):
    """Why a renumber or rm changed nothing, as one line."""


@dataclass(frozen=True)
class Renumbered:
    old: str
    new: str
    epic: str
    moved: list


def listed(obj, key):
    found = obj.get(key) if isinstance(obj, dict) else None
    return found if isinstance(found, list) else []


def references(data, mid):
    """[(path, holder)]: each place in a podium.json's data naming milestone `mid`, as `<mid>` or `<mid>@<epic>`.
    `path` is the keys from the top down to it; `holder` the record holding it: `active`, `people.<name>`, a
    milestone's ref or a decision's id."""
    names = lambda value: isinstance(value, str) and split_ref(value)[0] == mid
    found = []
    if isinstance(data.get("active"), dict) and names(data["active"].get("milestone")):
        found.append((("active", "milestone"), "active"))
    people = data.get("people") if isinstance(data.get("people"), dict) else {}
    for name, person in people.items():
        active = person.get("active") if isinstance(person, dict) else None
        if isinstance(active, dict) and names(active.get("milestone")):
            found.append((("people", name, "active", "milestone"), f"people.{name}"))
    for i, e in enumerate(listed(data, "epics")):
        for j, m in enumerate(listed(e, "milestones")):
            if not isinstance(m, dict):
                continue
            at, holder = ("epics", i, "milestones", j), ref_of(data, m)
            found += [((*at, "deps", k), holder) for k, x in enumerate(listed(m, "deps")) if names(x)]
            found += [((*at, "waitsFor", k, "milestone"), holder) for k, w in enumerate(listed(m, "waitsFor"))
                      if isinstance(w, dict) and names(w.get("milestone"))]
            if names(m.get("movedTo")):
                found.append(((*at, "movedTo"), holder))
            found += [((*at, "includes", k), holder) for k, x in enumerate(listed(m, "includes")) if names(x)]
    for i, d in enumerate(listed(data, "decisions")):
        found += [(("decisions", i, "affects", k), str(d.get("id"))) for k, x in enumerate(listed(d, "affects")) if names(x)]
    return found


def live(p, m):
    """Why milestone `m` must not move or go, or None: a `repos/<id>/` checkout in the run dir, or a story's progress
    file."""
    raise NotImplementedError


def id_named_files(p, mid, new):
    """[(src, dst)]: the files and folders carrying milestone id `mid` that a renumber to `new` moves."""
    raise NotImplementedError


def renumber(p, ref, new=None, reason=None):
    """Give the milestone `ref` names the id `new`, else the next free one, moving its files and rewriting every
    reference to it; the caller saves. Raises Refused and changes nothing when it may not."""
    raise NotImplementedError


def remove(p, ref, force=False):
    """Take the milestone `ref` names out of the run; `force` strips the references to it. Returns those stripped.
    Raises Refused and changes nothing when it may not."""
    raise NotImplementedError


def cmd_renumber(p, args):
    """renumber <ref> [<new id>] [--force]: RENUMBERED <old>@<epic> -> <new> (<n> files)."""
    raise NotImplementedError


def cmd_rm(p, args):
    """rm <ref> [--force]: REMOVED <id>@<epic>."""
    raise NotImplementedError
