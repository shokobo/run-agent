"""Runs work that fetches keys so that, however it ends, nothing more is fetched and nothing stays.

Three processes. The one that was started (the keeper) only waits. The worker fetches, in a process
group of its own with everything it starts. The watcher acts only if the keeper itself is killed.
A signal to the keeper only sets a mark, so no signal can break off its clean-up. A CI system signals
the shell around this program, not the program; so the keeper also stops when a process above it is gone.
"""
import json
import os
import shutil
import signal
import time

from common import NO_KEY, Stop

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
DONE = b"done"


class Cancelled(Exception):
    """Somebody ended the run. `signal` is None when it was a process above this one that ended."""

    def __init__(self, number=None):
        super().__init__()
        self.signal = number


def ancestors():
    """The processes above this one. When one of them ends, the one below it gets another parent."""
    pid = os.getppid()
    chain = [pid]
    while pid > 1:
        try:
            with open(f"/proc/{pid}/stat", "rb") as file:
                pid = int(file.read().rpartition(b")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            break  # not Linux, or hidden: the parent alone has to do
        chain.append(pid)
    return chain


def empty(folder):
    for entry in folder.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def end_group(group):
    """Ends the worker and all it started, and waits until they are gone."""
    try:
        os.killpg(group, signal.SIGKILL)
        until = time.monotonic() + 5
        while time.monotonic() < until:
            try:
                os.waitpid(group, os.WNOHANG)
            except ChildProcessError:
                pass  # it is not this process's child, or is gone already
            os.killpg(group, 0)
            time.sleep(0.01)
    except (ProcessLookupError, PermissionError):
        pass


def leave_nothing(folders):
    for tries_left in range(49, -1, -1):
        try:
            for folder in folders:
                empty(folder)
            return
        except OSError:
            if not tries_left:
                raise Stop(NO_KEY, "a folder could not be emptied: remove both") from None
            time.sleep(0.1)


def work_apart(work, line, said):
    """The worker. Never returns."""
    try:
        os.setpgid(0, 0)
        for number in SIGNALS:
            signal.signal(number, signal.SIG_DFL)
        os.write(line, b"%d\n" % os.getpid())
        os.close(line)  # from here the line ends when the keeper does
        try:
            answer = {"out": work()}
        except Stop as e:
            answer = {"reason": e.reason, "text": str(e)}
        except Exception as e:  # noqa: BLE001 - its own text could repeat a key
            answer = {"reason": NO_KEY, "text": f"unexpected {type(e).__name__}"}
        os.write(said, json.dumps(answer).encode())
    finally:
        os._exit(0)


def watch(line, folders):
    """The watcher. Never returns."""
    try:
        for number in SIGNALS:
            signal.signal(number, signal.SIG_IGN)
        os.setsid()
        with open(line, "rb") as file:
            heard = file.read()
        if not heard.endswith(DONE):
            if heard:
                end_group(int(heard))
            leave_nothing(folders)
    finally:
        os._exit(0)


def run(work, folders, tell):
    """Does the work, and tells what it returned. Raises Stop or Cancelled, with the folders empty."""
    signals = []
    for number in SIGNALS:
        signal.signal(number, lambda n, _: signals.append(n))
    above = ancestors()

    def check():
        if signals or ancestors() != above:
            raise Cancelled(*signals[:1])

    line_out, line = os.pipe()
    watcher = os.fork()
    if watcher == 0:
        os.close(line)
        watch(line_out, folders)
    os.close(line_out)
    said_out, said = os.pipe()
    worker = os.fork()
    if worker == 0:
        work_apart(work, line, said)
    os.close(said)
    try:
        try:
            while not os.waitid(os.P_PID, worker, os.WEXITED | os.WNOWAIT | os.WNOHANG):
                check()
                time.sleep(0.05)
        finally:
            # Not reaped before this, so its number still means this group and no other.
            try:
                os.setpgid(worker, worker)
            except OSError:
                pass  # it has done so itself, or has ended
            end_group(worker)
        with open(said_out, "rb") as file:
            answer = json.loads(file.read() or b'{"reason": "no key", "text": "the work was ended from outside"}')
        if "out" not in answer:
            raise Stop(answer["reason"], answer["text"])
        check()
        tell(answer["out"])
    except BaseException:
        leave_nothing(folders)
        raise
    finally:
        os.write(line, DONE)
        os.close(line)
        os.waitpid(watcher, 0)
