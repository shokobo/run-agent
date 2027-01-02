"""Holds what a person's run has in memory. In a job GitHub's runner and the action see to that; here nobody
else does.

  hold.py CONTAINER OUTSIDE PROCESS

It keeps the files of OUTSIDE out of the machine's swap space, and when PROCESS ends, however it ends, it
removes both folders. `prepare` starts it before any key is read, so that nothing is fetched which nobody
would remove. It is a program of its own, in a session of its own: no Ctrl-C and no closed terminal ends it.
It reads words on its standard input, one a line, and answers each with a `+`: `lock`, when the files are
there, and `stay`, when they are the caller's. Without a `stay` it ends with `prepare` and removes nothing,
because then `prepare` does. It also ends when both folders are empty or gone.
"""
import contextlib
import ctypes
import mmap
import os
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import dumps  # noqa: E402
from common import NO_KEY, Stop  # noqa: E402

PATIENCE = 120  # seconds for what still writes there to end, as long as run-container may take
ANSWER = 30  # seconds
written = []  # for as long as this process lives


def check(folders):
    """Stops unless they are in memory: on a disk a key can be found long after it was deleted."""
    for folder in folders:
        kind = subprocess.run(["stat", "--file-system", "--format=%T", "--", str(folder)], capture_output=True, text=True)
        if kind.stdout.strip() not in ("tmpfs", "ramfs"):
            raise Stop(NO_KEY, f"{folder} is not in memory, so no key is put there. Name two folders below /dev/shm")


def locked(file, size=None):
    """The file as a piece of memory that the machine never writes to its swap space, while this is kept."""
    with open(file, "r+b") as opened:
        if size is not None:
            opened.truncate(size)
        held = mmap.mmap(opened.fileno(), 0)
    libc = ctypes.CDLL(None, use_errno=True)
    at = ctypes.addressof(ctypes.c_char.from_buffer(held))
    if libc.mlock(ctypes.c_void_p(at), ctypes.c_size_t(len(held))):
        raise OSError(ctypes.get_errno(), "mlock")
    return held


def write(file, data):
    """Writes a new file that is locked before anything is in it."""
    try:
        os.close(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        held = locked(file, len(data))
    except (OSError, ValueError):
        raise Stop(NO_KEY, "a key cannot be kept out of this machine's swap space, so none is put in memory. Raise the limit on locked memory (ulimit -l)") from None
    held[:] = data
    written.append(held)


class Holder:
    """That program, as `prepare` sees it."""

    def __init__(self, folders, caller):
        self.it = subprocess.Popen([sys.executable, "-I", __file__, *map(str, folders), str(caller)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, bufsize=0, cwd="/", env={"PATH": os.environ.get("PATH", os.defpath)}, start_new_session=True)
        self.answered()

    def answered(self):
        if not select.select([self.it.stdout], [], [], ANSWER)[0] or self.it.stdout.read(1) != b"+":
            raise Stop(NO_KEY, "what removes the keys at the end of the run is not at work, so none is left here")

    def ask(self, word):
        with contextlib.suppress(OSError):  # then there is no answer either
            self.it.stdin.write(word + b"\n")
        self.answered()

    def dismiss(self):
        """When `prepare` itself has emptied the folders."""
        self.it.kill()
        self.it.wait()


def nothing_in(folders):
    for folder in folders:
        with contextlib.suppress(FileNotFoundError):
            if os.listdir(folder):
                return False
    return True


def main(container, outside, process):
    for number in (signal.SIGINT, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(number, signal.SIG_IGN)
    dumps.keep_out()
    folders, caller = (container, outside), select.poll()
    caller.register(os.pidfd_open(int(process)), select.POLLIN)  # stands for this process, and for no later one of its number
    os.write(1, b"+")
    held, told = [], []  # `held` is only kept, which is what locks the files
    while word := sys.stdin.buffer.readline().strip():
        if word == b"lock":
            held = [locked(file) for file in Path(outside).iterdir()]
        if word == b"stay":
            signal.signal(signal.SIGTERM, lambda *_: told.append(True))  # whoever ends this ends the run's keys
        os.write(1, b"+")
        if word == b"stay":
            break
    else:
        return
    null = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1):
        os.dup2(null, stream)
    while not told and not caller.poll(200):
        if nothing_in(folders):
            return
    until = time.monotonic() + PATIENCE
    while any(map(os.path.lexists, folders)) and time.monotonic() < until:
        for folder in folders:
            shutil.rmtree(folder, ignore_errors=True)
        time.sleep(0.02)


if __name__ == "__main__":
    main(*sys.argv[1:])
