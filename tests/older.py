"""A podium from before log sync, as a colleague who hasn't updated runs it: the package at `RELEASE`, exported
from this repo's history into a temp dir and run as a subprocess."""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RELEASE = "ea1d474"


def export(into):
    """`into`, holding the `podium_dashboard` package as it was at `RELEASE`."""
    archive = subprocess.run(["git", "-C", ROOT, "archive", "--format=tar", RELEASE, "podium_dashboard"],
                             capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", into], input=archive, check=True)
    return into


class Older:
    def __init__(self, test_case):
        if subprocess.run(["git", "-C", ROOT, "cat-file", "-e", f"{RELEASE}^{{commit}}"], capture_output=True).returncode:
            test_case.skipTest(f"{RELEASE} is not in this clone's history")
        self.home = tempfile.mkdtemp()
        test_case.addCleanup(shutil.rmtree, self.home, True)
        export(self.home)

    def podium(self, run, *args):
        """Run `podium --dir <run> <args>` as the older podium; its stdout, stripped."""
        r = subprocess.run([sys.executable, "-m", "podium_dashboard", "--dir", run, *args], capture_output=True,
                           text=True, cwd=self.home, env={**os.environ, "PYTHONPATH": self.home})
        if r.returncode:
            raise AssertionError(f"older podium {' '.join(args)}: {r.stderr or r.stdout}")
        return r.stdout.strip()
