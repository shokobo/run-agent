"""The programs that a command starts. Each ends within a set time and size. In a command that has called
`watch`, none of them runs on when the command has ended, whatever ended it."""
import contextlib
import os
import selectors
import signal
import subprocess
import time

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)
MOST = 20_000_000  # bytes that a program may print
GONE = 2  # seconds for what was killed to be gone
line = watcher = None  # to the process that watches, and its number
stopped = False  # by a signal


def stop(*_):
    """What a signal does. It is also kept: Python drops what is raised while it clears an object away."""
    global stopped
    stopped = True
    raise KeyboardInterrupt


def go_on():
    """Before a program is started, and in each wait."""
    if stopped:
        raise KeyboardInterrupt


def pause(seconds):
    """Waits. A signal that comes just before a wait is heard only after it, so no wait in here is long."""
    until = time.monotonic() + seconds
    while (left := until - time.monotonic()) > 0:
        go_on()
        time.sleep(min(left, 0.2))
    go_on()


def watch():
    """Starts a process that ends the program at work if this one is gone, also when it was killed. It is
    a copy of this one, so it has to be called before any key is read."""
    global line, watcher
    held = signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)  # a stop must not find it half made
    try:
        reading, line = os.pipe()
        watcher = os.fork()
        if watcher:
            os.close(reading)
            return
    finally:
        if watcher != 0:
            signal.pthread_sigmask(signal.SIG_SETMASK, held)
    try:  # it never returns, and no signal reaches it
        os.setsid()
        os.close(line)
        null = os.open(os.devnull, os.O_RDWR)
        for stream in (0, 1, 2):
            os.dup2(null, stream)
        at_work = b""
        with open(reading, "rb") as file:
            for row in file:
                at_work = row.strip()
        if at_work:
            kill(int(at_work))
    finally:
        os._exit(0)


def close():
    """At the end of the command: from here on nothing that it started runs."""
    if line is not None:
        os.close(line)
        with contextlib.suppress(ChildProcessError):
            while os.wait()[0] != watcher:
                pass  # a program that a stop left to the watcher, which waits until it is gone


def kill(number):
    """Ends a program, or with a negative number its group, and waits until it is gone. Whether it is."""
    until = time.monotonic() + GONE
    with contextlib.suppress(PermissionError):
        while time.monotonic() < until:
            try:
                os.kill(number, signal.SIGKILL)
            except ProcessLookupError:
                return True
            time.sleep(0.005)
    return False


def run(command, limit, stdin=subprocess.DEVNULL, env=None, most=MOST, terminal=False):
    """Like subprocess.run with its output kept. With `terminal` the program has the person's instead.
    OSError: it could not be started, or not be watched. TimeoutExpired: it was ended here, because it took
    more than `limit` seconds or printed more than `most` bytes.

    A stop can come at any instant in here, also inside Popen, when the program runs and nothing here knows
    its number, and again while it is being ended. So the watcher is told that nothing is at work only where
    that is sure. Everywhere else the program stays the watcher's, which ends it when the command ends."""
    pipe, watched = None if terminal else subprocess.PIPE, line is not None

    def known():
        """In the new process, before it is the program: so at no moment is there one that nobody knows of."""
        if not terminal:
            os.setsid()  # all that it starts is ended with it
        os.write(line, b"%d\n" % (os.getpid() if terminal else -os.getpid()))

    def nothing_at_work():
        if watched:
            with contextlib.suppress(OSError):
                os.write(line, b"\n")
    go_on()
    try:
        child = subprocess.Popen(command, stdin=None if terminal else stdin, stdout=pipe, stderr=pipe, env=env, preexec_fn=known if watched else None)
    except (OSError, subprocess.SubprocessError) as e:  # it never was the program, and Popen has waited for its end
        nothing_at_work()
        if isinstance(e, OSError):
            raise
        raise OSError("the process that watches over what this command starts has ended") from None
    try:
        until = time.monotonic() + limit
        said = {} if terminal else read(child, until, most)
        while child.poll() is None:
            go_on()
            if time.monotonic() > until:
                raise subprocess.TimeoutExpired(command[0], limit)
            time.sleep(0.005)
        return subprocess.CompletedProcess(command, child.returncode, said.get(child.stdout), said.get(child.stderr))
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        if terminal or watched and kill(-child.pid):
            nothing_at_work()
        for end in (child.stdout, child.stderr):
            if end:
                end.close()


def read(child, until, most):
    said, left = {child.stdout: b"", child.stderr: b""}, most
    with selectors.DefaultSelector() as ready:
        for end in said:
            ready.register(end, selectors.EVENT_READ)
        while ready.get_map():
            go_on()
            for key, _ in ready.select(0.2):  # a signal that comes just before a wait is heard only after it
                data = os.read(key.fd, 65536)
                said[key.fileobj] += data
                left -= len(data)
                if not data:
                    ready.unregister(key.fileobj)
            if left < 0 or time.monotonic() > until:
                raise subprocess.TimeoutExpired(child.args[0], until)
    return said
