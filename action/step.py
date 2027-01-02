"""What the action's own steps share: how a step hands something to the next, and how it fails."""
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS / "lib"))
from common import NO_KEY, NO_PLUGIN  # noqa: E402

USAGE_LIMIT, TIME_LIMIT, CRASH, NO_ANSWER = "usage limit", "time limit", "crash", "ended without an answer"
CANCELLED, UNSAVED, NOT_HANDLED = "cancelled", "unsaved work", "output not handled"
KEYS_IN = ("container", "outside", "handling")  # the folders of a run's memory that hold keys
REASONS = (NO_KEY, NO_PLUGIN, USAGE_LIMIT, TIME_LIMIT, CRASH, NO_ANSWER, UNSAVED, NOT_HANDLED, CANCELLED)


class Failed(Exception):
    def __init__(self, reason, detail):
        super().__init__(detail)
        self.reason, self.detail = reason, detail


def plain(text, most=700):
    """One line without a sign that means something to GitHub's runner or in Markdown's code."""
    return re.sub(r"[^A-Za-z0-9 .,;:'()/_=-]+", "?", re.sub(r"\s+", " ", text)).strip()[:most]


def log(text):
    print(f"run-agent: {plain(text)}", flush=True)


def output(**values):
    """For the steps after this one, in whose environment GitHub shows it in the log. The end of a value is
    a line that nobody can guess."""
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        for name, value in values.items():
            end = secrets.token_hex(16)
            file.write(f"{name}<<{end}\n{value}\n{end}\n")


def removed(folder, seconds):
    """Whether the folder is gone. What was killed a moment ago may still be writing there."""
    until = time.monotonic() + seconds
    while os.path.lexists(folder):
        shutil.rmtree(folder, ignore_errors=True)
        if time.monotonic() > until:
            return False
        time.sleep(0.02)
    return True


def main(step):
    """Runs the step. Whatever goes wrong becomes a reason; the last step says it."""
    os.umask(0o077)
    try:
        step()
        return 0
    except Failed as e:
        failed = e
    except Exception as e:  # noqa: BLE001 - its own text could repeat a key
        failed = Failed(CRASH, f"an error in the action itself, {type(e).__name__}")
    log(f"{failed.reason}: {failed.detail}")
    output(reason=failed.reason, detail=plain(failed.detail))
    return 1
