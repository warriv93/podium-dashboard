"""Report what is broken in a run, and with --fix heal what is safe to heal without a person."""
import os
import re
import sys
from dataclasses import dataclass
from typing import Callable, Optional

from podium_dashboard import fold, sync
from podium_dashboard.files import records
from podium_dashboard.pr import STATES, record_pr
from podium_dashboard.renumber import Refused, dig, mentions, renumber
from podium_dashboard.state import homed_milestones, milestone_homes, ref_of, split_ref

FINAL = ("merged", "closed")

UNKNOWN_KEYS = ("prs",)


@dataclass(frozen=True)
class Problem:
    kind: str
    line: str
    fix: Optional[Callable[[], str]]
    why: str = "a person must decide"


def pr_states(p):
    """{(milestone or None, repo or None, number): the state of the last `pr` event naming them}."""
    states = {}
    try:
        with open(os.path.join(p.dir, "events.jsonl"), "rb") as f:
            events = records(f.read())
    except FileNotFoundError:
        return states
    for event in events:
        if event.get("type") == "pr" and "number" in event and "state" in event:
            states[(event.get("milestone"), event.get("repo"), event["number"])] = event["state"]
    return states


def event_state(states, milestone, repo, number):
    """The state of the last `pr` event for this PR, one naming the milestone before one naming none."""
    keys = [(mid, r, number) for mid in (milestone, None) for r in (repo, None)]
    return next((states[k] for k in keys if k in states), None)


def pr_fields(m):
    """[(repo, pr)] each PR a milestone records, a top-level one under repo `-`."""
    repos = m.get("repos") if isinstance(m.get("repos"), dict) else {}
    found = [(repo, (r or {}).get("pr")) for repo, r in repos.items() if isinstance(r, dict)]
    return [(repo, pr) for repo, pr in found + [("-", m.get("pr"))] if isinstance(pr, dict) and "number" in pr]


MILESTONE_ID = re.compile(r"[A-Za-z]+\d+")


def names_nothing(known, field, ref):
    """Whether `ref` names no milestone; a decision's `affects` may also hold a free-text area, never a finding."""
    mid, epic = split_ref(ref)
    if field == "affects" and not MILESTONE_ID.fullmatch(mid):
        return False
    return mid not in known or epic not in (None, *known[mid])


def clearing_active(p, path, value):
    def clear():
        del dig(p.data, path[:-1])[path[-1]]
        return f"FIXED cleared active {value}"
    return clear


def my_active(p, path):
    return path[0] == "active" or path[:2] == ("people", p.me)


def missing(p):
    known = milestone_homes(p.data)
    return [Problem("MISSING", f"MISSING {holder} {field} {value}",
                    clearing_active(p, path, value) if field == "active" and my_active(p, path) else None)
            for path, holder, field, value in mentions(p.data) if names_nothing(known, field, value)]


def renumbering(p, ref):
    def renumber_mine():
        done = renumber(p, ref, reason="doctor")
        return f"FIXED renumbered {ref} -> {done.new}"
    return renumber_mine


def duplicates(p):
    found = []
    for mid, epics in milestone_homes(p.data).items():
        if len(epics) < 2:
            continue
        mine = [e for e, m in homed_milestones(p.data) if m.get("id") == mid and m.get("owner") == p.me]
        line = f"DUPLICATE {mid} in {', '.join(epics)}"
        if len(set(epics)) < len(epics):
            found.append(Problem("DUPLICATE", line, None, "one epic holds it twice: fix it by hand"))
        elif len(mine) == 1:
            found.append(Problem("DUPLICATE", line, renumbering(p, f"{mid}@{mine[0]}")))
        else:
            found.append(Problem("DUPLICATE", line, None, "both copies are mine" if mine else "neither copy is mine"))
    return found


def pr_repair(p, kind, line, m, repo, pr, state):
    """The Problem whose fix records `state` as milestone `m`'s PR through `record_pr`; left to a person when the
    milestone is a colleague's or there is no state to record."""
    owner = m.get("owner")
    if owner and owner != p.me:
        return Problem(kind, line, None, f"{m['id']} is owned by {owner}")
    if state not in STATES:
        return Problem(kind, line, None, "the PR field names no state")

    def record():
        record_pr(p, m, None if repo == "-" else repo, pr["number"], pr.get("url"), state)
        return f"FIXED {kind} {ref_of(p.data, m)} {repo} #{pr['number']} {state}"
    return Problem(kind, line, record)


def settled(field, event):
    """The state a PR-DRIFT repair records: the field's when it is merged or closed and the last event's isn't, since
    a PR field only reaches those from a fresher source than that event, else the last event's."""
    return field if field in FINAL and event not in FINAL else event


def pr_problems(p):
    states, found = pr_states(p), []
    for _, m in homed_milestones(p.data):
        for repo, pr in pr_fields(m):
            state = event_state(states, m["id"], None if repo == "-" else repo, pr["number"])
            if state is None:
                found.append(pr_repair(p, "PR-NO-EVENT", f"PR-NO-EVENT {ref_of(p.data, m)} {repo} #{pr['number']}",
                                       m, repo, pr, pr.get("state")))
            elif state != pr.get("state"):
                found.append(pr_repair(p, "PR-DRIFT", f"PR-DRIFT {ref_of(p.data, m)} {repo} #{pr['number']} "
                                                      f"field={pr.get('state')} event={state}", m, repo, pr,
                                       settled(pr.get("state"), state)))
    return found


def unknown_keys(data):
    return [Problem("UNKNOWN-KEY", f"UNKNOWN-KEY {ref_of(data, m)} {key}", None)
            for _, m in homed_milestones(data) for key in UNKNOWN_KEYS if key in m]


def problems(p):
    """[Problem]: DUPLICATE, MISSING, PR-DRIFT, PR-NO-EVENT and UNKNOWN-KEY findings of the run; `fix` returns the
    `FIXED …` line, or is None when a person must decide."""
    found = duplicates(p) + missing(p)
    drift = pr_problems(p)
    return found + [x for kind in ("PR-DRIFT", "PR-NO-EVENT") for x in drift if x.kind == kind] + unknown_keys(p.data)


def path_text(path):
    """An op path as `epics[e].milestones[M1].status`, a uid step showing its uid."""
    text = ""
    for step in path:
        text += f"[{step.get('id', step.get('uid'))}]" if isinstance(step, dict) else f"{'.' if text else ''}{step}"
    return text


def fold_lines(p, fix):
    """FOLD OK, one FOLD-DRIFT line per differing path or, with `fix`, the one snapshot that heals them all, and
    FOLD-NO-LOG before this person's first save."""
    report = fold.check(p)
    if report.drift is None:
        return ["LEFT FOLD-NO-LOG: your next save starts the log" if fix else "FOLD-NO-LOG"]
    if not report.drift:
        return [f"FOLD OK {report.events} events {report.ms} ms"]
    if fix:
        return [fold.heal(p)]
    return [f"FOLD-DRIFT {path_text(path)}" for path in report.drift]


def healed(problem):
    if problem.fix is None:
        return f"LEFT {problem.line}: {problem.why}"
    try:
        return problem.fix()
    except Refused as e:
        return f"LEFT {problem.line}: {e}"


def cmd_doctor(p, args):
    """doctor [--fold] [--fix]: OK, or one line per problem; --fix prints FIXED and LEFT lines. --fold checks the op
    log's fold instead, and its fix writes only the log."""
    if args not in ([], ["--fix"], ["--fold"], ["--fold", "--fix"]):
        sys.exit("doctor [--fold] [--fix]")
    if "--fold" in args:
        lines = fold_lines(p, "--fix" in args)
        print("\n".join(lines))
        sys.exit(0 if lines[0].startswith(("FOLD OK", "FIXED")) else 1)
    found = problems(p)
    if "--fix" in args:
        lines = [healed(problem) for problem in found]
        if lines:
            print("\n".join(lines))
        fixed = [line for line in lines if line.startswith("FIXED")]
        if fixed:
            p.save()
            if sync.enabled(p):
                print(sync.save(p, "doctor: " + "; ".join(line[len("FIXED "):] for line in fixed)))
        sys.exit(1 if any(line.startswith("LEFT") for line in lines) else 0)
    for problem in found:
        print(problem.line)
    if not found:
        print("OK")
    sys.exit(1 if found else 0)
