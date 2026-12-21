"""Exclusive local ownership of one outcomes observer for an exact (profile, session)."""

import errno
import hashlib
import os
from contextlib import contextmanager
from pathlib import Path

# Errors that mean another owner holds the lock. Anything else is a real failure.
_BUSY = {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.EDEADLK}


def _try_lock(handle):
    """Take a nonblocking OS advisory lock. Return False only if someone else holds it."""
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            # flock belongs to the open file description, so it also excludes
            # a second open in the same process and is dropped by the kernel on crash.
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in _BUSY:
            return False
        raise
    return True


def _unlock(handle):
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def owner(folder: Path, session_hash: str):
    """Yield True while this process exclusively owns the session, False otherwise.

    The lock file is a separate empty file that is never read, truncated or deleted,
    so database readers are unaffected and no two owners can race on its removal.
    """
    name = hashlib.sha256(session_hash.encode()).hexdigest()
    with open(Path(folder) / f"outcomes-{name}.lock", "ab") as handle:
        held = _try_lock(handle)
        try:
            yield held
        finally:
            if held:
                _unlock(handle)
