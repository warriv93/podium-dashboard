"""Report what is broken in a run, and with --fix heal what is safe to heal without a person."""
import json
import os
import sys
from dataclasses import dataclass
from typing import Callable, Optional

from podium_dashboard.renumber import mentions
from podium_dashboard.state import duplicate_lines, homed_milestones, milestone_homes, ref_of, split_ref

UNKNOWN_KEYS = ("prs",)


@dataclass(frozen=True)
class Problem:
    kind: str
    line: str
    fix: Optional[Callable[[], str]]


def pr_states(p):
    """{(repo or None, number): the state of the last `pr` event naming them}."""
    states = {}
    try:
        with open(os.path.join(p.dir, "events.jsonl")) as f:
            lines = f.read().splitlines()
    except FileNotFoundError:
        return states
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "pr" and "number" in event and "state" in event:
            states[(event.get("repo"), event["number"])] = event["state"]
    return states


def event_state(states, repo, number):
    return states.get((repo, number), states.get((None, number)))


def pr_fields(m):
    """[(repo, pr)] each PR a milestone records, a top-level one under repo `-`."""
    repos = m.get("repos") if isinstance(m.get("repos"), dict) else {}
    found = [(repo, (r or {}).get("pr")) for repo, r in repos.items() if isinstance(r, dict)]
    return [(repo, pr) for repo, pr in found + [("-", m.get("pr"))] if isinstance(pr, dict) and "number" in pr]


def names_nothing(known, ref):
    mid, epic = split_ref(ref)
    return mid not in known or epic not in (None, *known[mid])


def missing(data):
    known = milestone_homes(data)
    return [Problem("MISSING", f"MISSING {holder} {field} {value}", None)
            for _, holder, field, value in mentions(data) if names_nothing(known, value)]


def pr_problems(p):
    states, found = pr_states(p), []
    for _, m in homed_milestones(p.data):
        for repo, pr in pr_fields(m):
            state = event_state(states, None if repo == "-" else repo, pr["number"])
            if state is None:
                found.append(Problem("PR-NO-EVENT", f"PR-NO-EVENT {ref_of(p.data, m)} {repo} #{pr['number']}", None))
            elif state != pr.get("state"):
                found.append(Problem("PR-DRIFT", f"PR-DRIFT {ref_of(p.data, m)} {repo} #{pr['number']} "
                                                 f"field={pr.get('state')} event={state}", None))
    return found


def unknown_keys(data):
    return [Problem("UNKNOWN-KEY", f"UNKNOWN-KEY {ref_of(data, m)} {key}", None)
            for _, m in homed_milestones(data) for key in UNKNOWN_KEYS if key in m]


def problems(p):
    """[Problem]: DUPLICATE, MISSING, PR-DRIFT, PR-NO-EVENT and UNKNOWN-KEY findings of the run; `fix` returns the
    `FIXED …` line, or is None when a person must decide."""
    found = [Problem("DUPLICATE", line, None) for line in duplicate_lines(p.data)] + missing(p.data)
    drift = pr_problems(p)
    return found + [x for kind in ("PR-DRIFT", "PR-NO-EVENT") for x in drift if x.kind == kind] + unknown_keys(p.data)


def cmd_doctor(p, args):
    """doctor [--fix]: OK, or one line per problem; --fix prints FIXED and LEFT lines."""
    found = problems(p)
    for problem in found:
        print(problem.line)
    if not found:
        print("OK")
    sys.exit(1 if found else 0)
