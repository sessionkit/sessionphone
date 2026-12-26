"""viewlock - is the Session View that bound a live feed still running?

The view's follower holds a lock on a file in its own state folder for as long
as it runs, and names that file when it binds its app to the heard feed. The
bot asks whether the file is still locked. The kernel lets go of the lock when
the process ends, however it ends: a clean stop, `kill -9`, a power cut. So a
free lock means a dead view, and a view that is only slow, stopped or on a
sleeping machine still holds its own. No process number is compared, so a
reused one cannot mislead.

Python opens the file close-on-exec, so no tool the follower starts keeps the
lock after it. The file itself stays behind: an unlocked one means nothing.
Standard library only.
"""
from __future__ import annotations

import fcntl
import io
import os
import stat
import time

FILE = "view.lock"      # in the view's state folder
TAKE_S = 2.0            # the bot's look holds the lock for an instant: try again for this long


def take(path, wait=TAKE_S) -> io.FileIO:
    """The follower's side: lock PATH, made if absent. -> the open file, which
    holds the lock until it is closed or the process ends. Raises OSError
    when another still holds it after WAIT seconds."""
    f = io.FileIO(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+")
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return f
        except OSError as e:
            if not isinstance(e, BlockingIOError) or time.monotonic() >= end:
                f.close()
                raise
        time.sleep(0.05)


def held(path) -> bool:
    """The bot's side: does a live process hold PATH's lock? A file that is not
    there, or is no plain file, is held by nobody. Raises OSError when it cannot
    tell (no permission, say): that is not a no."""
    try:
        # NONBLOCK: a pipe put in its place must not hang the bot
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)     # shared: two bots may look at once
        except BlockingIOError:
            return True
        return False
    finally:
        os.close(fd)
