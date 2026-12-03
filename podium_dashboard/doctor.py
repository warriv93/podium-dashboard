"""Report what is broken in a run, and with --fix heal what is safe to heal without a person."""
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class Problem:
    kind: str
    line: str
    fix: Optional[Callable[[], str]]


def problems(p):
    """[Problem]: DUPLICATE, MISSING, PR-DRIFT, PR-NO-EVENT and UNKNOWN-KEY findings of the run; `fix` returns the
    `FIXED …` line, or is None when a person must decide."""
    raise NotImplementedError


def cmd_doctor(p, args):
    """doctor [--fix]: OK, or one line per problem; --fix prints FIXED and LEFT lines."""
    raise NotImplementedError
