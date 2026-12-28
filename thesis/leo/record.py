"""Where a result came from: the command, the version of the code, and the date. And saving it to a file."""
import io
import platform
import shlex
import subprocess
import sys
from contextlib import contextmanager, redirect_stdout
from datetime import datetime
from pathlib import Path

import numpy
import scipy

ROOT = Path(__file__).resolve().parents[2]  # the repository
RESULTS = ROOT / "thesis" / "results"
CODE = ["thesis", "src/dsns", ":(exclude)thesis/results"]  # a saved result is not a change of the code


def git(*args):
    """The output of a git command, or None if git does not work here."""
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None


class Record:
    """Make it before the run starts: the code may be edited while the run is busy."""

    def __init__(self):
        self.command = shlex.join(["python", *sys.argv])
        self.time = datetime.now().astimezone()
        self.commit = (git("rev-parse", "--short", "HEAD") or "unknown").strip()
        status = git("status", "--porcelain", "--", *CODE)
        self.changed = None if status is None else [line[3:] for line in status.splitlines()]

    @property
    def traceable(self):
        return self.commit != "unknown" and self.changed == []

    def show(self):
        print(f"  Command:  {self.command}")
        print(f"  Code:     commit {self.commit}, Python {platform.python_version()}, numpy {numpy.__version__}, "
              f"scipy {scipy.__version__}")
        print(f"  Started:  {self.time:%Y-%m-%d %H:%M:%S %z}")
        if not self.traceable:
            files = "git does not work here" if self.changed is None else ", ".join(self.changed[:5]) or "no commit yet"
            more = f" and {len(self.changed) - 5} more" if self.changed and len(self.changed) > 5 else ""
            print(f"  WARNING:  NOT TRACEABLE, the code is not (all) in this commit: {files}{more}")

    def file(self, experiment):
        mark = "" if self.traceable else "_uncommitted"
        return RESULTS / f"{experiment}_{self.time:%Y%m%d-%H%M%S}_{self.commit}{mark}.txt"


class Both(io.StringIO):
    """Keeps everything that is printed, and still shows it."""

    def __init__(self, screen):
        super().__init__()
        self.screen = screen

    def write(self, text):
        self.screen.write(text)
        return super().write(text)

    def flush(self):
        self.screen.flush()


@contextmanager
def saved(path):
    """Save what is printed, but only if the run finishes. Never overwrites a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    both = Both(sys.stdout)
    with redirect_stdout(both):
        yield
    with open(path, "x", encoding="utf-8") as file:
        file.write(both.getvalue())
    print(f"\nSaved in {path}", file=sys.stderr)
