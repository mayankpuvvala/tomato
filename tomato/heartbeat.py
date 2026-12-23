"""Health of the workers, which serve no HTTP: each touches a file while it can do its job.

    python -m tomato.heartbeat trace|evals    # exit 0 if that worker reported in recently
"""
import os
import sys
import tempfile
import time
from pathlib import Path

MAX_AGE_S = 30


def path(name):
    return Path(os.environ.get("HEARTBEAT_DIR") or tempfile.gettempdir()) / f"tomato-{name}.heartbeat"


def beat(name):
    path(name).touch()


def alive(name, max_age=MAX_AGE_S):
    try:
        return time.time() - path(name).stat().st_mtime < max_age
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(0 if len(sys.argv) == 2 and alive(sys.argv[1]) else 1)
