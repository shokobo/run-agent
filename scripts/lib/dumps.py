"""Keeps a program that holds keys out of core dumps, whatever the machine's settings."""
import ctypes
import resource
import sys
from pathlib import Path


class Unsafe(Exception):
    """It cannot be kept out, so it must not hold a key."""


def keep_out():
    """A crash must not put this process's memory, which holds the keys, on disk; nor that of the programs
    they pass through. The first is a property of this process, the second a limit that they inherit.
    1 byte and not 0: with 0 the kernel still hands the memory to a program that asks for it."""
    if sys.platform != "linux":
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        return
    if ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0):  # PR_SET_DUMPABLE
        raise Unsafe("this process cannot be kept out of core dumps")
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (1, 1))
    except (ValueError, OSError):
        if not Path("/proc/sys/kernel/core_pattern").read_text().startswith(("|", "@")):
            return  # the limit is 0, and it holds where the kernel itself writes the file
        raise Unsafe("the limit on core dumps is 0, with which this machine still stores them: "
                     "raise it to 1 (ulimit -c, LimitCORE)") from None
