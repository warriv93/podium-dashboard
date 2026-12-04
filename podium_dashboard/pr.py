"""`podium pr`: a milestone's PR field and its `pr` event, in one write."""
import re
import sys

from podium_dashboard.commands import require_owner, saved
from podium_dashboard.state import ref_of

STATES = ("draft", "open", "merged", "closed")
USAGE = "pr <milestone>[@<epic>] [<repo>] <number|url> <state> [--force]"
PULL_URL = re.compile(r"https?://[^\s/@?#]+(?:/[^\s/?#]+)*/pull/(\d+)(?:[/?#]\S*)?")


def record_pr(p, m, repo, number, url, state):
    """Set milestone `m`'s PR, or its repo's when `repo` is given, append the matching `pr` event and name the change;
    the caller saves."""
    holder = m.setdefault("repos", {}).setdefault(repo, {}) if repo else m
    kept = holder.get("pr") or {}
    if kept.get("number") != number:
        kept = {k: v for k, v in kept.items() if k != "url"}
    holder["pr"] = {**kept, "number": number, **({"url": url} if url else {}), "state": state}
    named = {**({"repo": repo} if repo else {}), **({"url": url} if url else {})}
    p.event("pr", m["id"], number=number, state=state, **named)
    p.change("pr", milestone=m["id"], number=number, state=state, **named)


def parse_pr(value):
    """(number, url or None) of a PR number or a `.../pull/<n>` URL, else None."""
    if re.fullmatch(r"\d+", value):
        return int(value), None
    found = PULL_URL.fullmatch(value)
    return (int(found[1]), value) if found else None


def usage_error(why):
    print(f"podium: {why}\nusage: {USAGE}", file=sys.stderr)
    sys.exit(2)


def cmd_pr(p, args):
    """pr <milestone>[@<epic>] [<repo>] <number|url> <state> [--force]"""
    force, args = "--force" in args, [a for a in args if a != "--force"]
    if len(args) not in (3, 4):
        usage_error("expected a milestone, an optional repo, a PR number or URL and a state")
    ref, repo, value, state = args[0], (args[1] if len(args) == 4 else None), args[-2], args[-1]
    if state not in STATES:
        usage_error(f"state {state!r} is none of {' '.join(STATES)}")
    parsed = parse_pr(value)
    if parsed is None:
        usage_error(f"{value!r} is neither a PR number nor a .../pull/<n> URL")
    require_owner(p, ref, force)
    m = p.milestone(ref)
    record_pr(p, m, repo, *parsed, state)
    saved(p, f"{m['id']} PR #{parsed[0]} {state}")
    print(f"PR {ref_of(p.data, m)}{f' {repo}' if repo else ''} #{parsed[0]} {state}")
