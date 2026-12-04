"""`podium pr`: a milestone's PR field and its `pr` event, in one write."""


def record_pr(p, m, repo, number, url, state):
    """Set milestone `m`'s PR, or its repo's when `repo` is given, append the matching `pr` event and name the change;
    the caller saves."""
    raise NotImplementedError


def cmd_pr(p, args):
    """pr <milestone>[@<epic>] [<repo>] <number|url> <state>"""
    raise NotImplementedError
